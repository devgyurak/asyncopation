"""A local server that asks every login for its password as clear text (`mysql_clear_password`), as AWS
RDS does for IAM authentication. It speaks TLS with a certificate of its own CA, and answers every
command with OK. The docker test servers have no such plugin.
"""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import asyncmy
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tests.support.mysql_driver_drift import my_config

HOST = "127.0.0.1"
PASSWORD = "clear-secret"
_CLIENT_SSL = 0x800
# LONG_PASSWORD, FOUND_ROWS, CONNECT_WITH_DB, PROTOCOL_41, SSL, TRANSACTIONS, SECURE_CONNECTION,
# MULTI_STATEMENTS, MULTI_RESULTS, PLUGIN_AUTH
_CAPABILITIES = (
    0x1 | 0x2 | 0x8 | 0x200 | _CLIENT_SSL | 0x2000 | 0x8000 | 0x10000 | 0x20000 | 0x80000
)
_OK = b"\x00\x00\x00\x02\x00\x00\x00"
_AUTH_SWITCH = b"\xfemysql_clear_password\x00"
_COM_QUIT = b"\x01"


@dataclass
class CleartextServer:
    port: int
    ca: str
    passwords: list[bytes] = field(default_factory=list)  # what clients sent as clear text


def _handshake() -> bytes:
    low, high = _CAPABILITIES & 0xFFFF, _CAPABILITIES >> 16
    return (
        b"\x0a8.4.0\x00"
        + (1).to_bytes(4, "little")
        + b"12345678\x00"
        + low.to_bytes(2, "little")
        + b"\xff"
        + (2).to_bytes(2, "little")
        + high.to_bytes(2, "little")
        + bytes([21])
        + b"\x00" * 10
        + b"123456789012\x00"
        + b"mysql_native_password\x00"
    )


async def _read(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    header = await reader.readexactly(4)
    return header[3], await reader.readexactly(int.from_bytes(header[:3], "little"))


def _write(writer: asyncio.StreamWriter, sequence: int, payload: bytes) -> None:
    writer.write(len(payload).to_bytes(3, "little") + bytes([sequence]) + payload)


def _certificates(folder: Path) -> tuple[str, ssl.SSLContext]:
    """The path of a new CA's certificate, and a server context with a certificate it signed."""
    now = datetime.datetime.now(datetime.UTC)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "asyncopation test CA")])
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "asyncopation test server")])

    def builder(subject: x509.Name, public_key: Any) -> x509.CertificateBuilder:
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_name)
            .public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), False)
        )

    usage = x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=True,
        crl_sign=True,
        encipher_only=False,
        decipher_only=False,
    )
    ca = (
        builder(ca_name, ca_key.public_key())
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(usage, True)
        .sign(ca_key, hashes.SHA256())
    )
    server = (
        builder(name, key.public_key())
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(HOST))]), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    (folder / "ca.pem").write_bytes(ca.public_bytes(pem))
    (folder / "server.pem").write_bytes(
        server.public_bytes(pem)
        + key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(folder / "server.pem")
    return str(folder / "ca.pem"), context


@asynccontextmanager
async def cleartext_server(folder: Path) -> AsyncGenerator[CleartextServer]:
    ca, context = _certificates(folder)
    state = CleartextServer(0, ca)

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            _write(writer, 0, _handshake())
            sequence, payload = await _read(reader)
            if int.from_bytes(payload[:4], "little") & _CLIENT_SSL:
                await writer.start_tls(context)
                sequence, _ = await _read(reader)
            _write(writer, sequence + 1, _AUTH_SWITCH)
            sequence, password = await _read(reader)
            state.passwords.append(password)
            _write(writer, sequence + 1, _OK)
            while (command := (await _read(reader))[1]) != _COM_QUIT:
                assert command
                _write(writer, 1, _OK)
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            pass  # the client refused the login and closed the connection
        finally:
            writer.close()

    server = await asyncio.start_server(serve, HOST, 0)
    state.port = server.sockets[0].getsockname()[1]
    try:
        yield state
    finally:
        server.close()


def context_for(ca: str, *, check_hostname: bool = True) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=ca)
    context.check_hostname = check_hostname
    return context


async def login(server: CleartextServer, options: dict[str, Any]) -> int | None:
    """Log in with the arguments that the driver builds for `options`; the error number, or None."""
    config = my_config(options, HOST=HOST, PORT=server.port, PASSWORD=PASSWORD)
    try:
        connection = await asyncmy.connect(**config.conn_kwargs)
    except asyncmy.errors.OperationalError as exc:
        return exc.args[0]
    connection.close()
    return None
