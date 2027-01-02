<!-- i18n: source=docs/guide/setup.md source-sha256=84fa2f37cef1 -->
# Puesta en marcha

## Instalación

```bash
pip install "django-asyncopation[postgresql]"   # psycopg 3 y psycopg_pool 3.3+
pip install "django-asyncopation[mysql]"        # asyncmy, para MySQL y MariaDB
pip install "django-asyncopation[oracle]"       # python-oracledb 26.2
```

psycopg necesita la biblioteca cliente de PostgreSQL (libpq) en la máquina; `pip install "psycopg[binary]"` trae la suya.
El extra de PostgreSQL necesita `psycopg-pool>=3.3`, la primera versión que acepta una función de contraseña asíncrona.
En MySQL y MariaDB, Django necesita `mysqlclient` como antes; consulta [MySQL y MariaDB](mysql-ES.md). [Oracle](oracle-ES.md) también tiene su propia página.

Requisitos: Python 3.12+, Django 6.1 (6.1.4 o posterior), asgiref 3.13+, un servidor ASGI que envíe eventos lifespan (uvicorn,
hypercorn, granian) o [django-bolt](api-frameworks-ES.md#django-bolt). El `ENGINE` en `DATABASES` sigue siendo el de Django.

Usa un servidor de ese tipo también en desarrollo: `uvicorn mysite.asgi:application --reload`. El `manage.py runserver` de Django es WSGI: cada
solicitud se ejecuta en su propio event loop, abre un pool nuevo y lo deja abandonado. Daphne no envía eventos lifespan: los pools
se abren en el primer uso, con una advertencia, y no se cierran al apagar.

## Configuración

Agrega la app, para que `AppConfig.ready()` configure los drivers asíncronos a partir de `DATABASES`, y envuelve
la aplicación ASGI para que los pools se abran al iniciar y se cierren al apagar
(`LifespanApp` consume el scope `lifespan` y no lo pasa a la aplicación; el handler ASGI de Django no puede
manejarlo):

```python
# settings.py
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py
from asyncopation.asgi import get_asgi_application
from asyncopation.connection.asgi import LifespanApp

application = LifespanApp(get_asgi_application())
```

`asyncopation.asgi.get_asgi_application()` ocupa el lugar de `django.core.asgi.get_asgi_application()`, que también funciona. El
handler de Django inicia un hilo en cada solicitud para cerrar las conexiones del ORM síncrono. Este lo hace solo en las solicitudes
que ejecutaron código síncrono ([ADR-0018](../adr/0018-asgi-handler.md)), y ejecuta en el event loop los middlewares del propio Django de seguridad, common, CSRF, X-Frame-Options, CSP, sesión,
autenticación y mensajes. `MIDDLEWARE` queda como está. El hilo vuelve a usarse en una solicitud con

- una vista síncrona, una respuesta de streaming o de archivo, un archivo subido o un cuerpo mayor que `FILE_UPLOAD_MAX_MEMORY_SIZE`;
- una consulta del ORM de Django, una sesión que se guarda (todas, con `SESSION_SAVE_EVERY_REQUEST`) salvo que sea una de [`asyncopation.sessions.db`](sessions-ES.md) sin [partes propias](sessions-ES.md#cuándo-se-guarda-la-sesión-en-un-hilo), un usuario o un permiso que lee el [backend de autenticación](authentication-ES.md) de Django, un inicio de sesión, un hash de contraseña desactualizado, un mensaje o una comprobación CSRF
  (POST, PUT, PATCH, DELETE; todas las solicitudes, con `CSRF_USE_SESSIONS`);
- un backend de caché con un `close()` propio, como Memcached y Redis, una vez que se usó la caché; un motor de sesiones o un almacenamiento
  de mensajes tuyo;
- otro middleware que sea síncrono o un simple `MiddlewareMixin`, o un receptor de `request_started` o `request_finished`
  tuyo o de un paquete.

Con un `asgiref` distinto de 3.13 y 3.14, cada solicitud recibe su hilo, como en Django, hasta que una versión de Asyncopation lo admita.

Un paquete que se engancha a la carga de los middlewares, como uno de trazado, ve `asyncopation._django.middleware.…` en lugar de
las rutas de Django. Quien lee `settings.MIDDLEWARE` obtiene lo que escribiste ahí. Si otros handlers se cargan en el mismo momento diez veces seguidas, los middlewares de Django se ejecutan en un hilo, y un
`RuntimeWarning` lo indica.

Los scripts y las pruebas llaman por su cuenta a `await asyncopation.setup()` y `await asyncopation.close(timeout=10)`.
Usar una base de datos antes de `setup()` (la ruta de las consultas, p. ej. `alist()`) abre su pool una sola vez, de forma diferida, y registra una
advertencia que recomienda el wrapper de lifespan. `setup()` abre todas las bases de datos cuyo motor se
admite (`django.db.backends.postgresql`, `django.db.backends.mysql`, que cubre MySQL y MariaDB, y `django.db.backends.oracle`, o un backend del proyecto cuyo motor canónico se nombra en `ASYNCOPATION["engine"]`) y omite las demás.

Para combinar los pools con otras tareas de inicio y apagado, llama a `setup()` / `close()` desde tu propio
handler de lifespan en lugar de envolver la app:

```python
from contextlib import asynccontextmanager

import asyncopation


@asynccontextmanager
async def lifespan(app):  # p. ej. Starlette(lifespan=lifespan)
    await asyncopation.setup()
    try:
        yield
    finally:
        await asyncopation.close()
```

**En las pruebas**, el test runner crea las bases de datos de prueba después de `ready()` y cambia `NAME`. Llama a
`asyncopation.configure()` cuando ya existan (por ejemplo, en un fixture de sesión justo después de
`setup_databases`); hasta entonces, abrir un driver falla con `ImproperlyConfigured` en lugar de
conectarse a la base de datos original.

## Pools de conexiones

Asyncopation mantiene un pool por base de datos y event loop, es decir, uno por proceso worker (en django-bolt: por hilo worker). Cada sentencia fuera de una
transacción toma prestada una conexión mientras dura; un bloque `async_atomic` retiene una hasta que termina.

En PostgreSQL el pool se configura donde lo tiene Django, en `OPTIONS["pool"]`, con las opciones de
[`psycopg_pool.AsyncConnectionPool`](https://www.psycopg.org/psycopg3/docs/api/pool.html):

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST ... como antes
        "OPTIONS": {"pool": {"min_size": 2, "max_size": 20, "timeout": 10}},
    }
}
```

Sin esa opción, Asyncopation usa `min_size=1` y `max_size=10`. MySQL, MariaDB y Oracle tienen
ajustes de pool propios ([MySQL](mysql-ES.md), [Oracle](oracle-ES.md)). Todas las bases de datos aceptan
además la función de contraseña y la clave de motor que se describen más abajo en `DATABASES[alias]["ASYNCOPATION"]`.

**Cuenta ambos lados.** El código síncrono (el admin, las vistas síncronas, `sync_to_async`, los métodos `a*` del propio Django) usa
las conexiones de Django, además del pool de Asyncopation. Con `OPTIONS["pool"]` definido, Django también agrupa sus conexiones en un pool, con los mismos números
(y exige que `CONN_MAX_AGE` sea 0). El servidor debe aceptar, por proceso worker y base de datos, `max_size` para Asyncopation más lo que abra Django: otra vez `max_size` con
un pool, o una conexión por hilo sin él.

**Elige `max_size`** a partir de las consultas que se ejecutan al mismo tiempo en un proceso: las solicitudes en curso
multiplicadas por las consultas que cada una ejecuta con `gather()`. Una consulta que no encuentra una conexión libre espera `timeout`
segundos y después lanza `OperationalError`. Un bucle de `aiterator()` y un bloque `async_atomic` conservan su
conexión durante toda su duración. [`pool_stats()`](observing-ES.md#números-del-pool) muestra cuántas conexiones están en uso y cuántas consultas esperan una.

**`CONN_HEALTH_CHECKS`** comprueba una conexión cada vez que el pool la presta, en todas las bases de datos. Eso es un viaje de ida y vuelta más por cada consulta fuera de una
transacción; Django comprueba una vez por solicitud.

Detrás de PgBouncer, ProxySQL u otro pooler, consulta [proxies de conexiones](proxies-ES.md).

## Contraseñas desde una función

Cuando la contraseña cambia mientras el proceso está en ejecución, por ejemplo un token de autenticación IAM de AWS para
RDS o Aurora, asigna a `ASYNCOPATION["password"]` una función asíncrona:

```python
# settings.py
from myproject.passwords import password_for

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST ... as before
        "ASYNCOPATION": {
            "password": password_for,
        },
    }
}
```

```python
# myproject/passwords.py
async def password_for(alias: str) -> str: ...
```

Asyncopation espera a `password_for(alias)` para cada conexión que intenta abrir: la primera
conexión de `setup()`, cada conexión que un pool abre al iniciar, cuando crece y después de reemplazar una
conexión, y la conexión de `kill_on_cancel` en MySQL y MariaDB. La función
recibe el alias, así que una función puede servir a varias bases de datos, y devuelve un `str`.

`PASSWORD` en `DATABASES` sigue siendo el de Django: las migraciones, el admin y las vistas síncronas lo usan, o
el backend de tu proyecto descrito en [un backend de tu proyecto](#un-backend-de-tu-proyecto). Para las
conexiones de Asyncopation la función gana sobre `PASSWORD` y sobre una contraseña en `OPTIONS`.

Solo se aceptan funciones asíncronas: un `async def`, o un objeto cuyo `__call__` lo sea, lo que va bien
para una caché de tokens. Una función síncrona bloquearía el event loop, porque la renovación de credenciales de `boto3` puede hacer una petición HTTP; llama a `boto3` con
`await asyncio.to_thread(...)`. Tampoco se acepta una función síncrona marcada solo con `inspect.markcoroutinefunction`, porque su cuerpo sigue ejecutándose en línea. No se acepta una ruta con puntos: importa la función en `settings.py`.
Su módulo no debe importar modelos, y la función no debe consultar la base de datos cuya contraseña
devuelve (esa consulta abriría una conexión y volvería a llamar a la función). Las llamadas pueden solaparse, así que una
caché necesita un `asyncio.Lock`; una tarea trabajadora llama a la función en el pool de PostgreSQL y en la
conexión `kill_on_cancel` de MySQL/MariaDB, así que no debe depender de variables de contexto.

Toda llamada está limitada por el `timeout` del pool (30 segundos por defecto), incluida la primera
conexión. Una llamada que aún se ejecuta cuando vence el timeout termina con un `TimeoutError` que nombra la
función, el alias y el límite. La primera conexión de PostgreSQL, MySQL y MariaDB lanza ese `TimeoutError`
directamente; en los demás casos es la causa del `OperationalError` de timeout (en PostgreSQL, como la causa de
`psycopg_pool.PoolTimeout`, que es la causa de su `OperationalError`). Oracle tiene un solo plazo para abrir
todas sus conexiones iniciales, así que su primera conexión que se cuelga también lanza el `OperationalError`.
`setup()` lanza de inmediato un error que lanza la función para la primera conexión; una conexión inicial
posterior de `min_size` que falla lo hace de inmediato en MySQL, MariaDB y Oracle, y después de la espera de
30 segundos de arranque del pool en PostgreSQL. En MySQL, MariaDB y Oracle el error de la función
llega al llamador cuando ocurre, como el mismo objeto de error: un `OSError`, un `TimeoutError` o
un error de la biblioteca de la base de datos no se traduce y no es una conexión perdida. Un `CancelledError`
que la función lanza mientras la tarea en sí no está cancelada se lanza como un `OperationalError` con el
`CancelledError` como causa (en el arranque o el préstamo de un pool de PostgreSQL, como causa del `PoolTimeout`),
así que no cancela al llamador. Al revés, una función que captura una cancelación y devuelve una contraseña no la
anula: la llamada ha vencido, o su llamador está cancelado, de todos modos. Cerrar un pool cancela las
llamadas en curso. Con `kill_on_cancel`, un intento tiene 5 segundos, incluida la llamada; si falla, solo queda en el log. En MySQL y MariaDB el
límite de inicio de sesión `OPTIONS["connect_timeout"]` de `setup()` y de la primera consulta no cuenta el tiempo de la función
([MySQL](mysql-ES.md#driver-y-opciones)); el `timeout` del pool de arriba sí. El error guardado
para PostgreSQL se borra con el siguiente éxito y con `close()`.

En MySQL y MariaDB la contraseña devuelta debe caber en `latin1`: cualquier otro texto lanza un `ValueError`
que nombra la función y `latin1`, nunca el valor.

La contraseña no está en ningún `repr()` de una configuración, y Asyncopation no registra ni el resultado ni
los argumentos de una conexión. El error de una función de contraseña aparece en un mensaje de log solo por el
nombre de su clase: el propio Asyncopation, un hook `on_commit()` robusto, el almacén de sesiones y los loggers
de solicitudes, de seguridad, de despacho y de tareas de Django muestran solo la clase. También el mensaje de un arranque que falla en `LifespanApp`. Un logger propio del proyecto que registra la excepción en sí no está cubierto. El filtro de estos loggers se instala solo cuando una base de datos tiene una función de contraseña. Para cubrir los loggers
`django.security.<class>` creados después del arranque, envuelve la fábrica de registros `logging`
de todo el proceso y `makeLogRecord`; un proyecto que reemplaza cualquiera de las dos puede llamar a `configure()` de nuevo antes de `setup()`.

Una configuración rechazada lanza `ImproperlyConfigured`: una función síncrona, una ruta con puntos,
`pool` en `ASYNCOPATION` en PostgreSQL (el pool queda en `OPTIONS["pool"]`),
`OPTIONS["password_creator"]` junto a la función en MySQL y MariaDB, `OPTIONS["access_token"]`
junto a ella en Oracle, y en Oracle una cadena de conexión `NAME` que contiene credenciales (`user/password@...`; cuando `USER` está vacío, también `user/password` o `host:1521/service`), o un `USER` vacío, junto a ella: pon el usuario en `USER` y la dirección en `NAME` (con `USER` definido, `host/service`, `host:1521/service` y `//host/service` son direcciones; se acepta una URL con `tcp://`, `tcps://` o `//` inicial cuyo valor de consulta contiene `@`, como `tcps://h/s?ssl_server_cert_dn="CN=a@b"`, además de un descriptor de conexión válido). Un resultado que no es un `str` lanza `TypeError` cuando se llama a la función, con el nombre
de la función y el tipo del resultado en el mensaje, y nunca su valor.

### Una caché de tokens

Los tokens de autenticación IAM de AWS para RDS y Aurora duran 15 minutos. Guarda el token en caché por alias
y renuévalo un minuto antes; el lock mantiene en una sola obtención las llamadas que se solapan:

```python
# myproject/passwords.py
import asyncio
import time

import boto3
from django.conf import settings


class TokenPassword:
    def __init__(self, region: str, lifetime: float = 14 * 60) -> None:
        self.region = region
        self.lifetime = lifetime
        self.lock = asyncio.Lock()
        self.tokens: dict[str, tuple[str, float]] = {}

    async def __call__(self, alias: str) -> str:
        async with self.lock:
            now = time.monotonic()
            token, expires = self.tokens.get(alias, ("", 0.0))
            if not token or now >= expires:
                db = settings.DATABASES[alias]

                def generate() -> str:
                    client = boto3.client("rds", region_name=self.region)
                    return client.generate_db_auth_token(
                        DBHostname=db["HOST"],
                        Port=int(db["PORT"] or 5432),
                        DBUsername=db["USER"],
                        Region=self.region,
                    )

                token = await asyncio.to_thread(generate)
                self.tokens[alias] = (token, now + self.lifetime)
            return token


tokens = TokenPassword("eu-west-1")
```

```python
# settings.py
from myproject.passwords import tokens

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST, PORT ... as before
        "ASYNCOPATION": {"password": tokens},
    }
}
```

El ejemplo usa el puerto predeterminado 5432 de PostgreSQL cuando `PORT` está vacío; usa 3306 para MySQL y
MariaDB. Un `asyncio.Lock` pertenece a un solo event loop: si el proceso ejecuta pools en más de un
event loop, dale a cada loop su propio `TokenPassword`.

En MySQL y MariaDB la autenticación IAM de AWS envía la contraseña en texto plano, así que define
`OPTIONS["ssl"]` con el paquete de certificados de RDS como describe [la página de MySQL](mysql-ES.md#driver-y-opciones);
de lo contrario, el inicio de sesión falla con el error 2059. `boto3` es síncrono, así que tanto crear el
cliente como firmar el token se ejecutan en `asyncio.to_thread()`.

### Un backend de tu proyecto

La conexión propia de Django no llama a la función. Para darle también una contraseña cambiante, crea una subclase
del backend de Django, sobrescribe `get_connection_params()` (o `get_new_connection()` en Oracle para cambiar
su contraseña) y pon la subclase en `ENGINE`. Asigna a `ASYNCOPATION["engine"]` el de los tres motores de Django
que extiende la subclase:

```python
# myproject/db/backend/base.py
from django.db.backends.postgresql.base import DatabaseWrapper


class DatabaseWrapper(DatabaseWrapper):
    def get_connection_params(self):
        params = super().get_connection_params()
        params["password"] = current_password()  # Django's synchronous password source
        return params
```

```python
# settings.py
DATABASES = {
    "default": {
        "ENGINE": "myproject.db.backend",
        "ASYNCOPATION": {
            "engine": "django.db.backends.postgresql",
            "password": password_for,
        },
    }
}
```

`ASYNCOPATION["engine"]` es uno de `django.db.backends.postgresql`, `django.db.backends.mysql`
(MySQL y MariaDB) y `django.db.backends.oracle`. Asyncopation nunca importa el backend del proyecto
ni comprueba que sea una subclase; el valor se acepta tal cual. Junto a un `ENGINE` que es
uno de esos tres nombres debe ser el mismo. Sin la clave, otro `ENGINE` no se admite, como
antes. Los motores de `django.contrib.gis` (`django.contrib.gis.db.backends.postgis`, `.mysql`,
`.oracle` y `.spatialite`) se rechazan con la clave; necesitan su propio wrapper de compilación de GIS.

Con el pool de PostgreSQL de Django (`OPTIONS["pool"]`), el `get_connection_params()` del backend se ejecuta una vez
cuando Django crea el pool, y cada conexión que el pool abre usa ese único resultado: una contraseña o un token que
devuelve no se renueva. Con una contraseña cambiante, deja el pool de Django desactivado para ese alias y deja que
Django llame a `get_connection_params()` para cada conexión nueva.

Lo que el backend cambia en el SQL, en las `OPTIONS` o en la conexión no llega a las conexiones de Asyncopation;
los wrappers solo de compilación siguen siendo los de serie de Django. Una clave en `OPTIONS` que solo conoce el
backend, como `use_iam_auth` de django-iam-dbauth, sigue fallando en nuestro driver: en MySQL y
Oracle al configurar, en PostgreSQL cuando se abre el pool. Un backend de proyecto de unas pocas líneas que
no necesita ninguna clave extra en `OPTIONS` es todo lo necesario.

### Límites

- Un inicio de sesión en RDS con autenticación IAM **no se probó contra AWS**: las pruebas usan un servidor
  de base de datos local cuya contraseña cambia y un sustituto de la fuente de tokens. No hay
  validación contra una instancia real de RDS.
- Un paquete que lee sus propias claves de `OPTIONS`, como django-iam-dbauth, no se puede usar con
  Asyncopation en el mismo alias: nuestros drivers rechazan las claves que no conocen. Usa un backend propio
  como se muestra arriba.
- En PostgreSQL un error de la función aparece cuando vence el préstamo (30 segundos por defecto),
  como hace hoy una contraseña incorrecta; `setup()` da el error de la primera conexión de inmediato, y el de una
  conexión inicial posterior después de los 30 segundos del pool.
- La función no debe consultar la base de datos cuya contraseña da. El `access_token` de Oracle (tokens OAuth
  y OCI) y otros argumentos cambiantes, como un certificado o un nombre de usuario, no son
  compatibles.
- En MySQL y MariaDB, asyncmy llama a la función bajo el lock del pool, así que una función lenta detiene
  cada préstamo del alias, también cuando las conexiones están inactivas; una caché en la función lo evita. En
  todas las bases de datos, `close()` da a un préstamo que espera la función su `timeout` (10 segundos por defecto) y
  después cancela la llamada: el préstamo recibe un `OperationalError` y `close()` lanza `TimeoutError`.
- `close()` también espera a una función que tarda en limpiar después de su cancelación: hasta 5 segundos en PostgreSQL,
  donde la función termina después por su cuenta sin iniciar sesión. La función no debe llamar a `uncancel()` en la
  tarea que la ejecuta, que no es suya.
