<!-- i18n: source=docs/guide/oracle.md source-sha256=34b5b0a8ad24 -->
# Oracle

> **Un driver, dos conjuntos de conexiones.** Django y Asyncopation usan ambos python-oracledb, a partir de la misma entrada de `DATABASES`. Asyncopation
> usa sus conexiones asyncio, que funcionan solo en **Thin mode**: un proceso que llama a `oracledb.init_oracle_client()` no puede usar Asyncopation
> en Oracle.

## Instalación y versiones

```bash
pip install "django-asyncopation[oracle]"
```

- **python-oracledb 26.2.** Otra versión menor se rechaza, porque lo que deja tras de sí una sentencia cancelada varía entre versiones.
- **Oracle 19c o posterior**, como para Django 6.1. Las pruebas se ejecutan en la 23 con cada cambio y en la 21 cada noche. La 19c no se prueba.
- **Sin Thick mode.** Si tu configuración llama a `init_oracle_client()`, o tienes la versión incorrecta de python-oracledb, `setup()` omite la base de datos
  Oracle con una advertencia y una consulta en ella lanza `ImproperlyConfigured`. Llama a esa función en la configuración y
  en ningún lugar posterior: en `asgi.py` después de `get_asgi_application()`, o en un `AppConfig.ready()` que se ejecuta después del de Asyncopation, `setup()` falla, y con él el arranque para todas las bases de datos. Después de que Asyncopation se
  ha conectado, python-oracledb rechaza el Thick mode.
- **Cifrado:** el Thin mode no tiene cifrado de red nativo. Usa TLS.

Para dejar una base de datos Oracle solo en manos de Django, pasa a `setup()` solo los alias que Asyncopation debe abrir, en [tu propio handler de lifespan](setup-ES.md#configuración): `await asyncopation.setup(["default"])`.
Deja fuera la base de datos Oracle y cualquier otra que solo use Django, como SQLite: `setup()` lanza un error por una que no puede abrir. Una base de datos Oracle que se nombra ahí tiene que poder usarse: la versión, el modo y las opciones son entonces errores, no un motivo para omitirla.

## Opciones

`ENGINE` sigue siendo `django.db.backends.oracle`, o un backend del proyecto que es una subclase de él con
`ASYNCOPATION["engine"]` que nombra el motor canónico ([un backend de tu proyecto](setup-ES.md#un-backend-de-tu-proyecto)).
Las `OPTIONS` se comparten con Django. Una opción que python-oracledb no conoce se rechaza,
y también las opciones que obtienen un token con código propio, `params`, `pool_alias`, `conn_class`, los callbacks (`on_connect_callback` y otros)
y `"use_returning_into": False`. Una opción rechazada funciona como el Thick mode: una advertencia, `setup()` omite la base de datos y una consulta en ella lanza `ImproperlyConfigured`.

El pool tiene su propia opción, porque `OPTIONS["pool"]` es para las conexiones de Django:

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.oracle",
        "NAME": "db.example.com:1521/service",
        # USER, PASSWORD ... como antes
        "ASYNCOPATION": {
            "pool": {
                "min_size": 1,
                "max_size": 10,
                "timeout": 30.0,
                "max_waiting": 0,
                "max_idle": 3600,
            },
        },
    }
}
```

Estos son los valores por defecto. Las opciones significan lo mismo que [en MySQL](mysql-ES.md#driver-y-opciones), y también `CONN_HEALTH_CHECKS`: un ping por cada
consulta fuera de una transacción.

`ASYNCOPATION["password"]` recibe una [función de contraseña asíncrona](setup-ES.md#contraseñas-desde-una-función) que se llama para cada conexión que abre el driver,
incluida la primera conexión de `open()`. Gana sobre `PASSWORD` y sobre `OPTIONS["password"]`; `OPTIONS["access_token"]` se rechaza junto a ella, y también se rechaza una cadena de conexión `NAME` que
contiene credenciales como `user/password@host:1521/service`. Con `USER` vacío, python-oracledb también leería como credenciales un nombre con una barra (`user/password`, `host:1521/service`), así que define `USER` y pon la dirección en `NAME` (`host/service`, `host:1521/service` y `//host/service` funcionan con `USER` definido; se aceptan una URL con `tcp://`, `tcps://` o `//` inicial cuyo valor de consulta contiene `@`, como `tcps://h/s?ssl_server_cert_dn="CN=a@b"`, y un descriptor de conexión válido; junto a la función se rechaza una URL de otro esquema, como `config-file://` o `ldap://`). Los tokens de
acceso OAuth u OCI no se admiten en su lugar.

**Nombres de host:** python-oracledb resuelve el nombre del host con una llamada bloqueante cada vez que abre una conexión, y el event loop se detiene durante
ese tiempo. Una dirección IP o un resolver en la misma máquina lo evitan. Con TLS, el certificado tiene que coincidir con lo que escribes. Si `NAME` es un
alias de `tnsnames.ora`, ese archivo también se consulta cada vez, igualmente con una llamada bloqueante.

## Sentencias canceladas

Una tarea se cancela por un timeout, por un `TaskGroup` que falla o por el handler ASGI de Django cuando el cliente se desconecta. El driver pide al servidor que
detenga la sentencia y espera la respuesta 0.5 s como máximo.

- **Una consulta que está calculando** se detiene en milisegundos, y la conexión se conserva.
- **La espera de un bloqueo de fila o un sleep** no se detiene. La conexión se cierra después de los 0.5 s y el **servidor continúa** hasta que termina la
  espera. Fuera de una transacción, una escritura cancelada que esperaba un bloqueo **se escribe de todos modos** en ese momento.
- **Dentro de una transacción** la conexión siempre se cierra. El servidor revierte la transacción, a más tardar cuando termina la espera, y mantiene sus
  bloqueos hasta entonces. Si lo que se canceló fue el propio COMMIT, puede haberse confirmado.
- El servidor puede tener más sesiones que `max_size` por un tiempo. Deja margen en `SESSIONS_PER_USER` y `processes`. Después de muchas
  cancelaciones en poco tiempo, el listener puede rechazar conexiones nuevas durante un máximo de un minuto (`ORA-12516`, `DPY-6000` o `DPY-6005`).
- Por encima de unos 0.15 s por viaje de ida y vuelta al servidor, cada cancelación cuesta la conexión.
- En casos poco frecuentes, asyncio registra un error de `data_received()` de python-oracledb al cancelar. Esa conexión se cierra y no se vuelve a usar.

## Qué es diferente en Oracle

Los resultados son los de Django, con las reglas propias de Oracle. La mayor parte de esta lista también se cumple en Django; la última parte no.

**Una cadena vacía es NULL.** Cuando Oracle es la base de datos `default`, `filter(name="")` encuentra las filas donde `name` es NULL, y una
[consulta declarada](reading-ES.md#consultas-que-se-ejecutan-a-menudo-declare) con el filtro `name=""` hace lo mismo. Donde no se pueden garantizar las filas correctas, la consulta declarada lanza `ValueError` en su lugar, por ejemplo con:

- un filtro negado en una consulta con anotaciones;
- un filtro sobre una relación que puede faltar, en una consulta con anotaciones, expresiones, un XOR, `select_for_update()` y similares.

**No disponible**, tampoco en Django: `ignore_conflicts` y `update_conflicts`, `explain()`, `select_for_update()` con un slice, y `contains` de un
`JSONField`. `abulk_create()` deja sin asignar las claves primarias de los objetos.

**Las claves foráneas se comprueban en el COMMIT.** Una incorrecta no lanza un error dentro del bloque, sino al final de este.

**Textos largos.** Un texto de más de 32,767 bytes falla con `ORA-01461` en `abulk_create()` y `abulk_update()`, y en `asave()` y `acreate()` de un modelo
con una clave primaria propia, como un `UUIDField`. Con una clave automática, y en `aupdate()`, se guarda.

**Más de 1000 filas con una clave compuesta** necesitan `batch_size=1000` en `abulk_update()`, a partir de Oracle 23.4.

**Una conexión perdida** normalmente lanza `DatabaseError`; las demás bases de datos dan `OperationalError`. Una sentencia posterior en esa conexión puede lanzar
`InterfaceError`.

### Diferencias con Django

- **Cuando falla un COMMIT**, Django puede dejar salir un error de python-oracledb, que `except django.db.DatabaseError` no captura. Asyncopation siempre
  lanza un error de `django.db`, que `except django.db.Error` captura; el original es su `__cause__`. Django también conserva los hooks de `on_commit()` del bloque fallido, y su siguiente
  COMMIT en esa conexión los ejecuta, a menos que antes haya un rollback o un cierre. Asyncopation los descarta junto con el bloque.
- **Los valores LOB** llegan con su fila. Donde Django da un `oracledb.LOB` que hay que leer, como en una columna de `raw()` que no pertenece a ningún campo, obtienes `str` o
  `bytes`. Un LOB vacío que no es NULL es `None` en una columna así y en un `JSONField`. En Oracle 21, una consulta con `JSONObject()`
  da sus valores, mientras que Django 6.1 puede fallar con `ORA-24826`.
- **`prefetch_related()` de una clave foránea** funciona con más de 1000 claves distintas. Django 6.1 falla ahí a partir de Oracle 23.4.

[ADR-0024](../adr/0024-oracle-driver.md) tiene las razones y las mediciones.
