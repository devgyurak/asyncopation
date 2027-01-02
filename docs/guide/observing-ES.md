<!-- i18n: source=docs/guide/observing.md source-sha256=0dc889658c5b -->
# Observar consultas

## Observadores

`asyncopation.observe(fn)` llama a una función síncrona por cada consulta que ejecuta el bloque:

```python
import asyncopation

slow = []


def record_slow(event):
    if event.name == "query_finished" and event.total_time > 0.1:
        slow.append((event.sql, event.total_time, event.error))


with asyncopation.observe(record_slow):
    books = await Book.aobjects.filter(published=True).alist()
```

El bloque cubre la tarea actual y las tareas que inicia, como las hijas de `gather`; una tarea que sobrevive al
bloque deja de informar. Para todo el proceso, usa `asyncopation.connection.add_observer(fn)` y
`remove_observer(fn)`.

Cada sentencia, cada stream y cada BEGIN / COMMIT / ROLLBACK produce dos eventos: `query_started` justo antes de la llamada
al driver, y `query_finished` cuando retornó, falló o se canceló (en un stream: cuando se cerró).

| Campo | |
|---|---|
| `name` | `query_started` o `query_finished` |
| `alias` | la base de datos |
| `kind` | `query`, o `transaction` para el control de transacciones |
| `sql`, `many` | la sentencia con sus marcadores de posición; `many` para un `execute_many` |
| `params` | solo con `observe(fn, params=True)`, o para todos los observadores mientras `settings.DEBUG` es verdadero |
| `rowcount`, `error` | el resultado; un `execute_many` informa la suma |
| `queue_time`, `query_time`, `total_time` | segundos: la espera de una conexión, la consulta, ambas |

- **Un observador no debe bloquear**: se ejecuta en el event loop en cada consulta. Para escribir en un archivo o en la red, registra un
  `asyncopation.connection.QueueObserver(maxsize=1000)`, creado dentro del event loop en ejecución, y léelo en una tarea
  propia con `await queue.get()` o `async for`. Cuando está lleno, los eventos nuevos se descartan y se cuentan en `dropped`.
- Una `Exception` que lanza un observador se registra en el log y nunca hace fallar la consulta. Una `BaseException` (una cancelación,
  `KeyboardInterrupt`, `pytest.fail`) se propaga después de que los demás observadores recibieron el evento.
- Las sentencias que un driver envía para sí mismo no se informan (en MySQL y MariaDB, la actualización de estado `DO 0`, el
  cambio de `SET autocommit` y las partes de un mismo `execute_many`).

[ADR-0005](../adr/0005-instrumentation-hooks.md) tiene las razones.

## Interceptores

`asyncopation.intercept(fn)` envuelve cada sentencia del bloque en una función asíncrona con la forma del
`execute_wrapper` de Django. Llama a `execute` para continuar, o devuelve un resultado sin llamarla para reemplazar la consulta:

```python
import asyncopation
from asyncopation.testing import ExecResult


async def no_writes(execute, sql, params, many, context):
    if context["method"] == "fetch_all" or sql.lstrip().upper().startswith("SELECT"):
        return await execute(sql, params, many, context)
    return ExecResult(rowcount=0)  # simula que ninguna escritura afectó nada


with asyncopation.intercept(no_writes):
    books = await Book.aobjects.filter(published=True).alist()
```

`context` es `{"alias", "method", "pinned"}`. Una consulta reemplazada devuelve una lista de filas para `fetch_all`, y un `ExecResult`
para `execute` y `execute_many`. Una consulta [`raw()`](reading-ES.md#sql-directo-raw) se ejecuta como `execute`; para reemplazar una, asigna `rows` y `columns` del resultado. Para todo el proceso, usa `asyncopation.connection.add_interceptor(fn)` y
`remove_interceptor(fn)`.

- Los streams y el control de transacciones no se interceptan. Los observadores siguen viendo una consulta reemplazada, con el
  SQL original.
- La conexión se toma antes de que se ejecute el interceptor, así que uno que espera con `await` la retiene.
- El error propio de un interceptor llega a quien hizo la llamada. Dentro de una transacción no la invalida, a menos que haya fallado
  la propia llamada al driver.
- Un interceptor que ejecuta una consulta se llama también para esa consulta: protégete contra la recursión. Fuera de una transacción
  toma una segunda conexión mientras retiene la primera.

## Números del pool

`asyncopation.connection.pool_stats(alias="default")` dice cuán ocupado está un pool en este momento. No es una corrutina: lee
contadores, no abre nada y no envía nada a la base de datos.

**Los números son los de un proceso y un event loop**, no los de todo tu despliegue: cada proceso worker tiene su propio
pool. Suma los números de todos los workers donde los recopiles.

| Campo | |
|---|---|
| `in_use` | conexiones prestadas, o que se están abriendo, comprobando o reemplazando |
| `idle` | conexiones abiertas que nadie tiene |
| `waiting` | tareas que pidieron una conexión y todavía no la tienen |

Con tu [propio handler de lifespan](setup-ES.md#configuración), una tarea puede escribirlos en un log o en tus métricas:

```python
import asyncio
import logging
from contextlib import asynccontextmanager

import asyncopation
from asyncopation.connection import pool_stats

logger = logging.getLogger("myproject.pool")


async def log_pool(every=10):
    while True:
        stats = pool_stats()
        logger.info("in_use=%s idle=%s waiting=%s", stats.in_use, stats.idle, stats.waiting)
        await asyncio.sleep(every)


@asynccontextmanager
async def lifespan(app):
    await asyncopation.setup()
    task = asyncio.create_task(log_pool())
    try:
        yield
    finally:
        task.cancel()
        await asyncopation.close()
```

Un `waiting` que se mantiene por encima de 0 mientras `in_use` está en `max_size` significa que hay consultas esperando una conexión: mira cómo
[elegir `max_size`](setup-ES.md#pools-de-conexiones). Un `waiting` breve es normal, por ejemplo mientras el pool abre una conexión.

- Los tres son 0 mientras el pool no está abierto, y en cuanto `close()` lo cierra.
- Llámala en el event loop que ejecuta las consultas. Otro event loop tiene su propio pool y sus propios números, o ceros si no tiene ninguno, y un hilo
  sin event loop recibe un `RuntimeError`. Si tu biblioteca de métricas recopila en un hilo propio, deja que una tarea como la de arriba guarde los números para ella.
- Con `CONN_HEALTH_CHECKS` en PostgreSQL, una tarea no está en `waiting` mientras se comprueba su conexión, ni en la pausa antes del siguiente
  intento cuando las comprobaciones fallan. Por eso, tras un failover, el pool puede parecer libre durante unos segundos mientras hay consultas esperando.
- Una conexión que el servidor cerró sigue en `idle` hasta que una consulta está a punto de recibirla. En MySQL, MariaDB y Oracle, también una que lleva sin usarse más de `max_idle`.
- Un alias que no está en `DATABASES`, o cuya base de datos Asyncopation no puede usar, lanza `ImproperlyConfigured`.
- Dentro de [`rolled_back()`](testing-ES.md) ves el pool real: la prueba retiene una conexión, y una tarea de la prueba que espera su turno en
  esa conexión no cuenta en `waiting`.
- Lee los campos por su nombre. Las versiones posteriores pueden añadir más.
