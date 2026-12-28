<!-- i18n: source=docs/guide/observing.md source-sha256=9e6b6c5590d1 -->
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
