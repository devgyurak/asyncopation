<!-- i18n: source=docs/guide/testing.md source-sha256=087f42ba261c -->
# Pruebas

## Pruebas que se revierten

Asyncopation tiene sus propias conexiones, así que el `TestCase` de Django no funciona con él: las filas que una prueba crea en la conexión de Django no
están confirmadas, y Asyncopation no las ve; las filas que escribe Asyncopation se confirman y permanecen. Usa `RollbackTestCase`:

```python
from asyncopation.testing import RollbackTestCase


class RenameTests(RollbackTestCase):
    async def asyncSetUp(self):
        self.book = await Book.aobjects.acreate(title="old")

    async def test_the_new_title_is_saved(self):
        await rename(self.book.pk, "new")
        self.assertEqual((await Book.aobjects.aget()).title, "new")
```

`asyncSetUp()`, la prueba y `asyncTearDown()` se ejecutan en una sola transacción, que se revierte al final. Funciona con el test runner de Django, también
con `--parallel`, y con pytest-django.

> [!IMPORTANT]
> **Crea los datos de prueba con Asyncopation, en `asyncSetUp()`.** La conexión de Django es otra sesión, así que una factory basada en el ORM de Django (factory_boy),
> `setUpTestData()`, `fixtures` y `Book.objects.create()` lanzan `TransactionEscapeError`: la prueba no vería sus filas. Las pruebas que los necesitan
> se quedan con [`TransactionTestCase`](#con-transactiontestcase). Una consulta de Asyncopation en `setUp()` o `tearDown()`, a través de `async_to_sync()`,
> lanza `RuntimeError`: la transacción solo está abierta desde `asyncSetUp()` hasta `asyncTearDown()`.

El código que se prueba se comporta como en producción: `async_atomic(durable=True)` funciona, los hooks de `on_commit()` se ejecutan cuando termina el bloque más externo (sin
`captureOnCommitCallbacks()`), y una solicitud a través de `AsyncClient` ve las filas de la prueba. Para las [sesiones](sessions-ES.md#en-las-pruebas) usa `self.async_client` o
`asyncopation.testing.AsyncClient`. Algunas cosas son diferentes:

- **Todas las tareas comparten una sola conexión.** Las consultas de un `gather()` se ejecutan una tras otra, así que una prueba no muestra ninguna condición de carrera ni deadlock entre dos conexiones. Una tarea
  que dentro de un bloque espera a otra tarea que necesita la conexión recibe un `RuntimeError` después de 5 segundos (`rollback_timeout` de la clase, o `rolled_back(timeout=...)`).
- **Una sentencia cancelada termina la prueba** con un error, porque se pierde su conexión. Esto afecta, por ejemplo, a un `asyncio.timeout()` alrededor de una consulta.
- **Lo que confirma por sí mismo también la termina:** `CREATE TABLE`, `TRUNCATE` y similares en MySQL, MariaDB y Oracle, y un `COMMIT` en SQL directo.
  Cuando pueden haber quedado filas en la base de datos, el error lo indica.
- **Un stream se lee completo cuando se abre.**
- **Las tareas en segundo plano terminan con la prueba.** `RollbackTestCase` cancela las que siguen en ejecución. Con `rolled_back()`, una tarea que todavía ejecuta una consulta cuando
  termina la prueba es un error: haz `await` de ella o cancélala en la prueba.
- Todos los métodos de prueba son `async`. Pon el código síncrono en un `TestCase` de Django.
- Una prueba usa las bases de datos de `databases`, por defecto solo `"default"`. Una consulta en otra lanza una excepción.

[ADR-0025](../adr/0025-test-rollback.md) tiene los detalles.

### Con fixtures de pytest

`rolled_back()` hace lo mismo como context manager. Se puede entrar y salir de él en tareas distintas, así que un fixture puede mantenerlo:

```python
# conftest.py
import asyncopation
import pytest
import pytest_asyncio
from asyncopation.testing import rolled_back


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup):  # cuando pytest-django ya creó las bases de prueba
    asyncopation.configure()


@pytest_asyncio.fixture
async def rollback(db):
    async with rolled_back():
        yield


@pytest_asyncio.fixture
async def book(rollback):
    return await Book.aobjects.acreate(title="old")
```

Con anyio, usa `@pytest.fixture` en lugar de `@pytest_asyncio.fixture`, marca las pruebas con `@pytest.mark.anyio` y selecciona asyncio, el único backend en el que
se ejecuta Asyncopation:

```python
@pytest.fixture
def anyio_backend():
    return "asyncio"
```

Con más de una base de datos, nómbralas dos veces: `rolled_back("default", "reports")` en el fixture, y `@pytest.mark.django_db(databases=["default", "reports"])` en
las pruebas. El fixture `db` por sí solo crea únicamente la base de datos de prueba de `default`, y las demás serían las reales.

## Bases de datos de prueba

- **El test runner cambia el nombre de la base de datos** después de que `AppConfig.ready()` ha leído `DATABASES`. `RollbackTestCase` se encarga de ello. En los demás casos, llama a
  `asyncopation.configure()` cuando ya existan las bases de datos de prueba, por ejemplo en un fixture de sesión como el de arriba. Hasta entonces, abrir
  un driver falla con `ImproperlyConfigured` en lugar de conectarse a tu base de datos real.
- **Un pool pertenece al event loop que lo abrió.** Cuando cada prueba tiene su propio event loop, cierra los pools al final de la
  prueba con `await asyncopation.close()`; la siguiente consulta los abre de nuevo. `RollbackTestCase` también hace esto.

### Con `TransactionTestCase`

Para pruebas con factories basadas en el ORM de Django, o con dos sesiones reales (bloqueos de fila, deadlocks). Django vacía las tablas después de cada prueba, lo que es más lento.

```python
import contextlib

import asyncopation
from django.test import TransactionTestCase


@contextlib.asynccontextmanager
async def pools():
    await asyncopation.setup()
    try:
        yield
    finally:
        await asyncopation.close()  # cada prueba asíncrona tiene su propio event loop


class RenameTests(TransactionTestCase):
    def setUp(self):  # aquí no hay setUpTestData()
        asyncopation.configure()  # la base de datos de prueba ya tiene su nombre
        self.book = Book.objects.create(title="old")

    async def test_the_new_title_is_saved(self):
        async with pools():
            await rename(self.book.pk, "new")
            self.assertEqual((await Book.aobjects.aget()).title, "new")
```

Con pytest-django, lo mismo es un fixture:

```python
# conftest.py
import asyncopation
import pytest_asyncio


@pytest_asyncio.fixture
async def pools(transactional_db):  # las tablas se vacían después de la prueba
    await asyncopation.setup()
    yield
    await asyncopation.close()
```

## Contar consultas

`asyncopation.testing.capture_queries()` y `assert_num_queries(n)` son los equivalentes asíncronos de
`CaptureQueriesContext` y `assertNumQueries` de Django, construidos sobre los observadores. Ambos funcionan con
`with` y con `async with`. Cuentan lo que cuenta Django 6.1: cada sentencia y cada stream, cada
SAVEPOINT / RELEASE SAVEPOINT / ROLLBACK TO SAVEPOINT y cada BEGIN / COMMIT / ROLLBACK,
incluida una consulta fallida y una que respondió un interceptor. `assert_num_queries` lanza
`AssertionError` con el texto que lanza el `assertNumQueries` de Django (`"2 != 1 : 2 queries executed,
1 expected\nCaptured queries were:\n1. ..."`), a menos que el bloque haya lanzado una excepción, en cuyo caso se propaga
esa excepción. En una corrutina que comparte su contexto con otras (un receptor de señal asíncrono), una tarea
iniciada justo después de que una de ellas volvió a escribir su contexto solo se cuenta una vez que la propia corrutina del bloque ha
ejecutado una consulta.

```python
from asyncopation.testing import assert_num_queries, capture_queries


async def test_book_list_runs_one_query():
    async with assert_num_queries(1):
        books = await Book.aobjects.filter(published=True).alist()

    with capture_queries(params=True) as captured:  # using="default"
        await Book.aobjects.aget(pk=books[0].pk)
    assert len(captured) == 1
    assert captured[0].params is not None
```

Cada entrada es un `CapturedQuery` inmutable (`sql`, `params`, `many`, `rowcount`, `error`, `time`).
Diferencias con Django:

- El alcance es el árbol de tareas del bloque, no una conexión: las consultas de las hijas de `gather` se
  capturan, y una captura dentro de una hija solo ve esa hija. En un contexto que comparten varias corrutinas
  (los receptores asíncronos de una misma señal), una captura también ve las consultas de las demás.
- Solo se capturan las consultas que ejecuta asyncopation. Las del ORM síncrono y las del ORM asíncrono del núcleo de Django (`aget()` sobre un
  QuerySet normal ejecuta el ORM síncrono en un hilo) no se capturan.
- `sql` es la sentencia con sus marcadores de posición, y el control de transacciones tiene un texto descriptivo
  (`SAVEPOINT s1`). Compara con Django los conteos, no el texto SQL.
- `params` es `None`, a menos que pases `params=True` (o que `settings.DEBUG` sea verdadero).
- Una sentencia (o una llamada de stream o de savepoint) que `async_atomic` rechaza porque la transacción necesita
  un rollback (por ejemplo, el `TransactionManagementError` tras un error en un bloque anidado
  sin savepoint) no se cuenta: se rechaza antes de ejecutarse. Django registra una sentencia
  así, de modo que `assertNumQueries` la cuenta.
- Cuando una sentencia, un stream o una llamada de savepoint dentro de `async_atomic` pierde la conexión o se
  cancela mientras se ejecuta, la transacción queda rota y el servidor la revierte por sí mismo: no sigue
  ni se cuenta ningún COMMIT, ROLLBACK ni llamada de savepoint, y una llamada posterior en el bloque se rechaza
  y no se cuenta. Cuando el COMMIT o el ROLLBACK más externo es la primera llamada que encuentra la conexión
  perdida, esa llamada se cuenta una vez (falló). Django cuenta el ROLLBACK que todavía intenta después de
  perder la conexión, o el COMMIT y luego el ROLLBACK cuando el bloque termina sin una excepción y
  no está marcado para rollback (y, en MySQL / MariaDB, las llamadas posteriores en el bloque y la sentencia de
  preparación de la reconexión que hace al terminar el bloque). Para un bloque que ejecutó una consulta antes de
  que se perdiera la conexión: 4 consultas en Django en PostgreSQL (5 en MySQL / MariaDB) y 3 aquí cuando
  una sentencia o un stream detecta la pérdida, 5 (6) y 3 cuando el bloque capturó su error, 5 (7) y 4
  cuando la detecta el RELEASE SAVEPOINT de un bloque anidado, 4 (5) y 3 cuando la detecta el COMMIT, 3 (4) y 3
  cuando la detecta el ROLLBACK.
- En MySQL / MariaDB, un ROLLBACK que termina la transacción cerrando la conexión (un stream
  seguía abierto, consulta [MySQL / MariaDB](mysql-ES.md)) se cuenta igualmente una vez, como el de Django.
- Dentro del `TestCase` de Django, el `atomic()` síncrono es un savepoint de la transacción de la prueba, mientras que
  `async_atomic` ejecuta su propia transacción en su propia conexión, fuera de la transacción de la prueba: un
  bloque que se revierte cuenta 4 consultas en Django (SAVEPOINT, la consulta, ROLLBACK TO SAVEPOINT,
  RELEASE SAVEPOINT) y 3 aquí (BEGIN, la consulta, ROLLBACK). Un bloque que se confirma cuenta lo mismo.
- La captura se congela cuando termina el bloque, también cuando lanzó una excepción. Un stream que sigue abierto a la salida
  cuenta una vez, con `time` y `rowcount` en `None`.
- Una captura es de un solo uso (volver a entrar en ella lanza `RuntimeError`). Un alias que falta en
  `DATABASES` lanza `ConnectionDoesNotExist`. `using` es solo por palabra clave en `assert_num_queries`,
  y la forma con callable `assertNumQueries(n, func)` no se ofrece.

## Probar las capas superiores sin una base de datos

`asyncopation.testing.RecordingDriver` implementa el protocolo `AsyncDriver` en memoria: pon en cola los
resultados que necesita una prueba, ejecuta el código que quieres probar y después inspecciona el registro de sentencias. `Capabilities` y
`ExecResult` se reexportan desde `asyncopation.testing`. `Capabilities.rollback_discards_open_streams`
(por defecto `False`) le indica al ejecutor de la conexión fijada que el `rollback()` del driver termina una transacción con
streams todavía abiertos sin leerlos.

```python
import asyncio

from asyncopation.testing import ExecResult, RecordingDriver


async def main() -> None:
    driver = RecordingDriver()
    await driver.open()
    driver.queue([(1, "a"), (2, "b")], ExecResult(rowcount=1))  # FIFO, uno por sentencia
    async with driver.connection() as conn:
        rows = await conn.fetch_all("SELECT id, name FROM t WHERE id > %s", [0])
        await conn.execute("DELETE FROM t WHERE id = %s", [1])
    assert rows == [(1, "a"), (2, "b")]
    assert [s.kind for s in driver.statements] == ["fetch_all", "execute"]
    await driver.close()


asyncio.run(main())
```

La respuesta de una consulta `raw()` necesita los nombres de sus columnas: `ExecResult(rowcount=1, rows=[(1, "a")], columns=("id", "name"))`.
