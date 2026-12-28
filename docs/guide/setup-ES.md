<!-- i18n: source=docs/guide/setup.md source-sha256=338d0e786745 -->
# Puesta en marcha

## Instalación

```bash
pip install "django-asyncopation[postgresql]"   # psycopg 3 y psycopg_pool
pip install "django-asyncopation[mysql]"        # asyncmy, para MySQL y MariaDB
pip install "django-asyncopation[oracle]"       # python-oracledb 26.2
```

psycopg necesita la biblioteca cliente de PostgreSQL (libpq) en la máquina; `pip install "psycopg[binary]"` trae la suya.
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
las rutas de Django. Quien lee `settings.MIDDLEWARE` obtiene lo que escribiste ahí.

Los scripts y las pruebas llaman por su cuenta a `await asyncopation.setup()` y `await asyncopation.close(timeout=10)`.
Usar una base de datos antes de `setup()` (la ruta de las consultas, p. ej. `alist()`) abre su pool una sola vez, de forma diferida, y registra una
advertencia que recomienda el wrapper de lifespan. `setup()` abre todas las bases de datos cuyo motor se
admite (`django.db.backends.postgresql`, `django.db.backends.mysql`, que cubre MySQL y MariaDB, y `django.db.backends.oracle`) y omite las demás.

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
una opción propia ([MySQL](mysql-ES.md), [Oracle](oracle-ES.md)).

**Cuenta ambos lados.** El código síncrono (el admin, las vistas síncronas, `sync_to_async`, los métodos `a*` del propio Django) usa
las conexiones de Django, además del pool de Asyncopation. Con `OPTIONS["pool"]` definido, Django también agrupa sus conexiones en un pool, con los mismos números
(y exige que `CONN_MAX_AGE` sea 0). El servidor debe aceptar, por proceso worker y base de datos, `max_size` para Asyncopation más lo que abra Django: otra vez `max_size` con
un pool, o una conexión por hilo sin él.

**Elige `max_size`** a partir de las consultas que se ejecutan al mismo tiempo en un proceso: las solicitudes en curso
multiplicadas por las consultas que cada una ejecuta con `gather()`. Una consulta que no encuentra una conexión libre espera `timeout`
segundos y después lanza `OperationalError`. Un bucle de `aiterator()` y un bloque `async_atomic` conservan su
conexión durante toda su duración.

**`CONN_HEALTH_CHECKS`** comprueba una conexión cada vez que el pool la presta, en todas las bases de datos. Eso es un viaje de ida y vuelta más por cada consulta fuera de una
transacción; Django comprueba una vez por solicitud.

Detrás de PgBouncer, ProxySQL u otro pooler, consulta [proxies de conexiones](proxies-ES.md).
