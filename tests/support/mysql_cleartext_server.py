"""A local server that asks every login for its password as clear text (`mysql_clear_password`, as AWS
RDS does for IAM authentication, or `dialog`). It speaks TLS with a certificate of its own CA, and answers every
command with OK. The docker test servers have no such plugin.
"""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import socket
import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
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
# The requests to switch to a method: its name, and for `dialog` a last prompt without echo.
CLEAR_PASSWORD = b"\xfemysql_clear_password\x00"
DIALOG = b"\xfedialog\x00\x05Password: "
_CLIENT_SSL = 0x800
# LONG_PASSWORD, FOUND_ROWS, CONNECT_WITH_DB, PROTOCOL_41, SSL, TRANSACTIONS, SECURE_CONNECTION,
# MULTI_STATEMENTS, MULTI_RESULTS, PLUGIN_AUTH
_CAPABILITIES = (
    0x1 | 0x2 | 0x8 | 0x200 | _CLIENT_SSL | 0x2000 | 0x8000 | 0x10000 | 0x20000 | 0x80000
)
_OK = b"\x00\x00\x00\x02\x00\x00\x00"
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


async def _receive(sock: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = await asyncio.get_running_loop().sock_recv(sock, size - len(data))
        if not chunk:
            raise ConnectionError("the client closed the connection")
        data += chunk
    return data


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


async def _greet(sock: socket.socket, context: ssl.SSLContext) -> tuple[int, Any, Any]:
    """The handshake up to the client's login, with TLS if the client wants it: the number of its last
    packet and the streams. Nothing past the TLS request is read before TLS takes over the socket
    (`StreamWriter.start_tls` loses such bytes before Python 3.13.12 and 3.14.4)."""
    loop = asyncio.get_running_loop()
    greeting = _handshake()
    await loop.sock_sendall(sock, len(greeting).to_bytes(3, "little") + b"\x00" + greeting)
    header = await _receive(sock, 4)
    payload = await _receive(sock, int.from_bytes(header[:3], "little"))
    tls = context if int.from_bytes(payload[:4], "little") & _CLIENT_SSL else None
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    transport, _ = await loop.connect_accepted_socket(lambda: protocol, sock, ssl=tls)
    writer = asyncio.StreamWriter(transport, protocol, reader, loop)
    sequence = (await _read(reader))[0] if tls else header[3]
    return sequence, reader, writer


async def _serve_one(
    listener: socket.socket, context: ssl.SSLContext, method: bytes, state: CleartextServer
) -> None:
    sock, _ = await asyncio.get_running_loop().sock_accept(listener)
    with sock:
        try:
            sequence, reader, writer = await _greet(sock, context)
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            return  # the client refused the certificate
        with suppress(asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            _write(writer, sequence + 1, method)
            sequence, password = await _read(reader)  # ends here if the client refuses the method
            state.passwords.append(password)
            _write(writer, sequence + 1, _OK)
            while (await _read(reader))[1] != _COM_QUIT:
                _write(writer, 1, _OK)
        writer.close()
        with suppress(ConnectionError, ssl.SSLError):
            await writer.wait_closed()


@asynccontextmanager
async def cleartext_server(
    folder: Path, method: bytes = CLEAR_PASSWORD
) -> AsyncGenerator[CleartextServer]:
    """A server for one login. Leaving the block waits for its end and raises its errors."""
    ca, context = _certificates(folder)
    with socket.create_server((HOST, 0)) as listener:
        listener.setblocking(False)
        state = CleartextServer(listener.getsockname()[1], ca)
        serving = asyncio.create_task(_serve_one(listener, context, method, state))
        try:
            yield state
            await asyncio.wait_for(serving, 5)
        finally:
            serving.cancel()


def context_for(ca: str | None, *, check_hostname: bool = True) -> ssl.SSLContext:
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
