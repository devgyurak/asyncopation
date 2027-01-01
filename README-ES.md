<!-- i18n: source=README.md source-sha256=17e50d36a17a -->
<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-on-dark.svg">
    <img alt="Asyncopation" src="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-color.svg" width="440">
  </picture>
</p>

**Ejecución verdaderamente asíncrona para el ORM de Django**

[Sitio web](https://asyncopation.devgyurak.com/es/) · [Inicio rápido](#inicio-rápido) · [Guía](#guía) · [Migrar desde el ORM asíncrono de Django](docs/guide/migration-ES.md) · [Referencia de la API](docs/guide/reference-ES.md) · [English](README.md) · [Coreano](README-KO.md) · [Portugués](README-PT.md)

[![CI](https://github.com/devgyurak/asyncopation/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/devgyurak/asyncopation/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-4A515B)](pyproject.toml)
[![Django 6.1](https://img.shields.io/badge/django-6.1-4A515B)](docs/guide/migration-ES.md#limitaciones-conocidas)
[![Licencia: BSD-3-Clause](https://img.shields.io/badge/license-BSD--3--Clause-4A515B)](LICENSE)

<br>

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/docs/images/gather-dark.svg">
    <img alt="Tres consultas en un asyncio.gather(): el ORM asíncrono de Django las ejecuta una tras otra en un solo hilo; Asyncopation las ejecuta al mismo tiempo, cada una en su propia conexión" src="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/docs/images/gather-light.svg" width="760">
  </picture>
</p>

<sub>Tres consultas en un <code>asyncio.gather()</code>. Es un esquema, no una medición.</sub>

<br>

</div>

Django sigue construyendo el SQL. Asyncopation lo ejecuta en drivers asíncronos nativos (psycopg 3 para PostgreSQL, asyncmy para MySQL
y MariaDB, python-oracledb para Oracle) en lugar de hacerlo en un hilo con `sync_to_async`.

```python
books = await Book.aobjects.filter(published=True).alist()  # E/S asíncrona nativa
await books[0].afetch("author")  # carga los autores de todos estos libros en una sola consulta
```

> [!WARNING]
> **Estado: alfa.** La lectura, las relaciones, la escritura, la eliminación y las transacciones funcionan y se prueban contra los
> resultados del propio Django en PostgreSQL, MySQL, MariaDB y Oracle. La API todavía puede cambiar. Consulta las [limitaciones conocidas](docs/guide/migration-ES.md#limitaciones-conocidas)
> y el [plan](docs/design/plan.md).

## Aspectos destacados

- **Consultas que de verdad se ejecutan al mismo tiempo.** Fuera de una transacción, cada consulta de un `asyncio.gather()`
  obtiene su propia conexión del pool.
- **El ORM que ya conoces.** Los modelos, las migraciones, los managers y los QuerySets se mantienen, y los resultados se comparan con los del ORM síncrono en
  PostgreSQL, MySQL, MariaDB y Oracle.
- **Sin consultas ocultas.** Una relación que no cargaste lanza una excepción. `afetch()` la carga para todos los objetos del resultado en una sola consulta.
- **Transacciones asíncronas.** `async_atomic` tiene savepoints y `on_commit`, y una escritura propia de Django que se saldría del
  bloque lanza una excepción.
- **Una vista a la vez.** Funciona junto al ORM síncrono, y `aq()` envuelve cualquier QuerySet, también los de modelos que no puedes editar.

## Inicio rápido

**1. Instálalo.** Necesitas Python 3.12+, Django 6.1 (6.1.4 o posterior), asgiref 3.13+ y un servidor ASGI.
El extra de PostgreSQL necesita `psycopg-pool>=3.3`.

```bash
pip install "django-asyncopation[postgresql]"  # o [mysql], para MySQL y MariaDB, o [oracle]
```

**2. Agrega la app y envuelve la aplicación ASGI.**

```python
# settings.py: DATABASES queda como está
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py: abre los pools de conexiones al iniciar y los cierra al apagar
from asyncopation.asgi import get_asgi_application
from asyncopation.connection.asgi import LifespanApp

application = LifespanApp(get_asgi_application())
```

Ejecútala con un servidor ASGI, también en desarrollo (`uvicorn mysite.asgi:application --reload`): `manage.py runserver` es WSGI y
abre un pool nuevo en cada solicitud ([puesta en marcha](docs/guide/setup-ES.md)).

**3. Dales a tus modelos los managers asíncronos.**

```python
# models.py
from asyncopation import AsyncFetch, AsyncObjects
from django.db import models


class Book(models.Model):
    title = models.CharField(max_length=200)
    author = models.ForeignKey("Author", on_delete=models.CASCADE)

    objects = models.Manager()  # el ORM síncrono se mantiene
    aobjects = AsyncObjects()
    afetch = AsyncFetch()
```

**4. Consulta.**

```python
# views.py
import asyncio

from asyncopation import aq, asave, async_atomic


async def dashboard(request):
    books, total = await asyncio.gather(  # dos consultas al mismo tiempo, en dos conexiones
        Book.aobjects.select_related("author").order_by("-id")[:20].alist(),
        Book.aobjects.acount(),
    )
    ...


async def rename(request, pk):
    async with async_atomic():
        book = await aq(Book.objects.select_for_update()).aget(pk=pk)
        book.title = request.POST["title"]
        await asave(book)
    ...
```

Un modelo que no puedes editar funciona con `aq(User.objects.filter(...))`. Lo que no se cargó lanza una excepción en lugar de consultar
a tus espaldas: `book.author` necesita `select_related("author")` o `await book.afetch("author")`.

> [!IMPORTANT]
> **Escribe `await asave(book)`, no `await book.asave()`.** El segundo es de Django: guarda en otra conexión, así que dentro de
> `async_atomic` lanza `TransactionEscapeError`. Lo mismo ocurre con `book.adelete()`, `Book.objects.acreate()` y `book.tags.aadd()`
> ([transacciones](docs/guide/transactions-ES.md#los-métodos-propios-de-django-no-forman-parte-del-bloque)). Para conservar los nombres de Django en los métodos de
> instancia, declara el modelo como `class Book(AsyncModel, models.Model)` ([escritura](docs/guide/writing-ES.md#asyncmodel-los-nombres-de-django)). Por la misma razón, el `TestCase` de Django no funciona con
> Asyncopation: usa `RollbackTestCase` ([pruebas](docs/guide/testing-ES.md)).

## Guía

La guía también está en **[asyncopation.devgyurak.com](https://asyncopation.devgyurak.com/es/)**, con buscador.

| Página | |
|---|---|
| [Puesta en marcha](docs/guide/setup-ES.md) | instalación, ASGI, pools de conexiones |
| [Migrar desde el ORM asíncrono del núcleo de Django](docs/guide/migration-ES.md) | qué cambiar, qué se comporta de otra manera, limitaciones conocidas |
| [Leer datos](docs/guide/reading-ES.md) | `aq()`, `aobjects`, streaming, prefetch, managers relacionados |
| [Cargar relaciones](docs/guide/relations-ES.md) | `afetch()` |
| [Escribir y eliminar](docs/guide/writing-ES.md) | `asave()`, `acreate()`, escrituras masivas, señales, `adelete()` |
| [Transacciones](docs/guide/transactions-ES.md) | `async_atomic`, `on_commit`, concurrencia |
| [Sesiones](docs/guide/sessions-ES.md) | sesiones en base de datos sin un hilo |
| [Autenticación](docs/guide/authentication-ES.md) | usuarios, permisos e inicios de sesión en las conexiones de Asyncopation |
| [Frameworks de API](docs/guide/api-frameworks-ES.md) | django-modern-rest, django-ninja, django-bolt y adrf, con adaptadores para su paginación y sus vistas genéricas |
| [MySQL y MariaDB](docs/guide/mysql-ES.md) | mysqlclient, opciones, sentencias canceladas |
| [Oracle](docs/guide/oracle-ES.md) | Thin mode, opciones, sentencias canceladas, qué es diferente |
| [Proxies de conexiones](docs/guide/proxies-ES.md) | PgBouncer, ProxySQL |
| [Observar consultas](docs/guide/observing-ES.md) | logging, métricas, interceptores |
| [Pruebas](docs/guide/testing-ES.md) | pruebas que se revierten, contar consultas, pruebas sin base de datos |
| [Referencia de la API](docs/guide/reference-ES.md) | todos los nombres públicos y todas las opciones de configuración |

## Benchmarks

Solicitudes por segundo y latencia p95 de un mismo sitio Django, 50 clientes concurrentes, mediana de cinco ejecuciones en una sola máquina:

| PostgreSQL | WSGI, ORM síncrono | ASGI, Django asíncrono | ASGI, Django asíncrono + su pool | ASGI, Asyncopation |
|---|---|---|---|---|
| Una fila por clave primaria | 3,923 / 26 ms | 1,014 / 77 ms | 3,080 / 23 ms | 7,906 / 11 ms |
| Tres consultas independientes (solo Asyncopation las ejecuta al mismo tiempo) | 2,583 / 32 ms | 875 / 98 ms | 2,039 / 40 ms | 3,894 / 24 ms |
| 20 filas y una relación | 2,469 / 42 ms | 1,006 / 79 ms | 1,787 / 41 ms | 3,297 / 24 ms |
| Inserción en una transacción | 2,434 / 47 ms | 1,006 / 76 ms | 1,994 / 39 ms | 4,270 / 22 ms |
| Conexiones a la base de datos (pico) | 39-40 | 44-49 | 40 | 36-40 |
| Memoria, MB | 272-275 | 333-342 | 337-342 | 330-332 |

| MySQL | WSGI, ORM síncrono | ASGI, Django asíncrono | ASGI, Asyncopation |
|---|---|---|---|
| Una fila por clave primaria | 4,158 / 25 ms | 711 / 107 ms | 7,703 / 12 ms |
| Tres consultas independientes (solo Asyncopation las ejecuta al mismo tiempo) | 2,933 / 31 ms | 683 / 115 ms | 3,653 / 41 ms |
| 20 filas y una relación | 2,680 / 33 ms | 778 / 97 ms | 2,998 / 44 ms |
| Inserción en una transacción | 3,116 / 27 ms | 661 / 104 ms | 3,065 / 39 ms |
| Conexiones a la base de datos (pico) | 40 | 43-49 | 35-40 |
| Memoria, MB | 317-321 | 393-476 | 288-328 |

- En PostgreSQL, Asyncopation alcanza 1.8-2.6 veces el rendimiento (solicitudes por segundo) del ORM asíncrono de Django con el pool de Django. El ORM aporta 1.2-1.4 veces; el resto lo aporta nuestro handler
  ASGI, y solo sin middlewares síncronos: este sitio no tiene ninguno. "Django asíncrono" sin el pool abre una conexión por solicitud.
- Django no tiene pool para MySQL y MariaDB, así que ahí la diferencia incluye el costo de esas conexiones. La tabla de MySQL es anterior a un cambio
  que redujo el p95 de Asyncopation cuando las solicitudes esperan una conexión.
- Aquí casi siempre tiene más rendimiento que WSGI (en MySQL no en la inserción, y en MySQL su p95 suele ser más alto), pero esa no es razón para pasarse a ASGI: hace falta un sitio sin middlewares síncronos, y en una máquina con 4 CPU, antes de que
  tuviéramos el handler, WSGI era más rápido. Asyncopation es para aplicaciones que necesitan ASGI.
- En Oracle, medido en máquinas con 4 CPU, alcanza 1.9-2.6 veces el rendimiento del ORM asíncrono de Django con el pool de Django, y aproximadamente el de WSGI.
- La base de datos se ejecutó en la misma máquina, en memoria y sin esperar al disco, así que las escrituras son más rápidas que en un servidor real.
- La máquina estaba ocupada y las ejecuciones individuales varían mucho. Los rangos, MariaDB, Oracle y el método están en [docs/benchmarks.md](docs/benchmarks.md).

## Desarrollo

Requisitos: [uv](https://docs.astral.sh/uv/), Docker y las dependencias de compilación de `mysqlclient`
(`brew install mysql-client pkg-config` o `apt install libmysqlclient-dev`).

```bash
uv sync --group mysql-sync   # grupos dev + e2e + mysqlclient (un simple `uv sync` lo elimina)
make db-up                  # PostgreSQL, MySQL, MariaDB con docker compose (tmpfs)
make check                  # ruff + ty + import-linter + guards + sincronización de la configuración de agentes + pruebas unitarias
make test-int               # pruebas de integración (ASYNCOPATION_DB=postgresql|mysql|mariadb)
make proxy-up && make test-proxy  # PgBouncer en modo sesión/transacción: mediciones + parte de la suite
make proxysql-up && make test-proxysql  # lo mismo con ProxySQL delante de MySQL y MariaDB
make oracle-up && make test-oracle  # Oracle Database Free (7 GB de disco), unos 40 minutos
make test-e2e               # inicia uvicorn con el sitio del harness y los ejemplos de frameworks de API (ASYNCOPATION_DB como arriba)
make bench-micro            # micro-benchmarks dentro del proceso
make bench                  # prueba de carga con k6: WSGI vs. ASGI con Django asíncrono vs. Asyncopation
make bench-external-wait    # conexiones mientras las solicitudes esperan a otro servicio (PostgreSQL)
make website                # el sitio web a partir de la guía, con sus enlaces comprobados (necesita node)
make help                   # todo lo demás
```

<details>
<summary>Más sobre la preparación del entorno: mysqlclient, variables de entorno, herramientas</summary>
<br>

mysqlclient es para las pruebas diferenciales de MySQL. Si lo tienes instalado, ejecuta también
`ASYNCOPATION_REQUIRE_MYSQLDB=1 uv run pytest tests/unit/django_drift tests/unit/compile`: la
suite que detecta desviaciones del wrapper de MySQL y las comprobaciones de que "no se carga `MySQLdb`" solo tienen sentido ahí (CI las
ejecuta en los jobs de integración y de Django main).

`harness/settings.py` lee `ASYNCOPATION_DB`, `ASYNCOPATION_DB_HOST`, `ASYNCOPATION_DB_NAME`, `ASYNCOPATION_TEST_DB_NAME`,
`ASYNCOPATION_DB_USER`, `ASYNCOPATION_CONN_MAX_AGE`, `ASYNCOPATION_DB_POOL` y `ASYNCOPATION_LOG_LEVEL`. En MySQL/MariaDB,
el servidor de las pruebas e2e de lifespan y el driver de las pruebas de `kill_on_cancel` se conectan con un usuario propio, creado mediante la cuenta root
del contenedor (`ASYNCOPATION_DB_ROOT_PASSWORD`, por defecto `asyncopation`; consulta la skill `test-db`).

Herramientas: uv, pytest (+ pytest-asyncio, pytest-django, pytest-timeout, pytest-xdist, Hypothesis), ruff (formato + lint),
ty (tipos), import-linter (capas), los guards del proyecto en `tools/guards`, k6 (carga).

</details>

El repositorio está preparado para trabajar con Claude Code, Codex y Pi como herramientas de primera clase. Empieza por
[docs/workflow.md](docs/workflow.md); los agentes leen [AGENTS.md](AGENTS.md) (Claude Code, a través de
[CLAUDE.md](CLAUDE.md)).

## Documentos del proyecto

- [docs/design/plan.md](docs/design/plan.md) - contexto, diseño, hoja de ruta
- [docs/architecture.md](docs/architecture.md) - capas e invariantes
- [docs/adr/](docs/adr/) - registros de decisiones de arquitectura
- [docs/proxy-measurements.md](docs/proxy-measurements.md) - comportamiento medido detrás de proxies de conexiones (PgBouncer, ProxySQL; issue #89)
- [docs/benchmarks.md](docs/benchmarks.md) - benchmarks de carga: números y método
- [docs/free-threading.md](docs/free-threading.md) - hilos frente a procesos en Python sin el GIL, con mediciones
- [docs/workflow.md](docs/workflow.md) - el flujo de trabajo de desarrollo con agentes
- [branding/](branding/README.md) - el logo: archivos, colores y cómo usarlos
- El idioma de origen es el inglés; los documentos traducidos llevan el sufijo `-<LANG>` (`README-KO.md`),
  consulta [docs/i18n.toml](docs/i18n.toml).

## El nombre

*Syncopation* es la síncopa, el ritmo que acentúa a contratiempo; con *async* delante, el nombre es también un guiño al guitarrista Django Reinhardt, de quien Django tomó su nombre.

## Licencia

[BSD-3-Clause](LICENSE). El código adaptado de otros proyectos se enumera en [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
