<!-- i18n: source=docs/guide/transactions.md source-sha256=af55ba17fd59 -->
# Concurrencia y transacciones

Fuera de una transacción, cada sentencia toma prestada su propia conexión del pool, así que las sentencias bajo
`asyncio.gather` se ejecutan en paralelo. `async_atomic` es el `transaction.atomic` asíncrono
([ADR-0011](../adr/0011-async-atomic.md)): los bloques anidados usan savepoints, `savepoint=False` y
`durable=True` se comportan como en Django, y una excepción revierte el bloque.

```python
from asyncopation import async_atomic, on_commit


async def transfer(request):
    async with async_atomic():  # BEGIN ... COMMIT, una conexión fijada
        ...  # las lecturas de aq() / aobjects ven las escrituras del propio bloque
        async with async_atomic():  # SAVEPOINT ... RELEASE SAVEPOINT
            ...
        await on_commit(notify)  # callable síncrono o asíncrono; requiere await


@async_atomic  # o @async_atomic(using="other", durable=True)
async def create_order(payload): ...
```

Un bloque agrupa las lecturas de `aq()` / `aobjects`, las escrituras (`asave(obj)`, `acreate()`, `aupdate()`, ...), las
eliminaciones y los hooks de commit. Cada base de datos tiene su propio bloque independiente. `@async_atomic` decora
solo funciones de corrutina (`TypeError` en caso contrario), y cada llamada es un bloque propio.

## Los métodos propios de Django no forman parte del bloque

`obj.asave()`, `obj.adelete()` y los métodos `a*` de `objects` y de los managers relacionados (`book.tags.aadd()`, `aset()`,
`aremove()`, `aclear()`) son de Django (los dos primeros, salvo en un [`AsyncModel`](writing-ES.md#asyncmodel-los-nombres-de-django)). Se ejecutan en un hilo en la conexión propia de Django y confirman por su cuenta. Un rollback
del bloque dejaría intacto lo que escribieron, y esperarían para siempre una fila que el bloque haya bloqueado. Por eso,
dentro de un bloque abierto, Asyncopation vigila la conexión de Django a la misma base de datos
([ADR-0016](../adr/0016-django-connection-guard.md)):

| Dentro del bloque | |
|---|---|
| `await asave(obj)`, `await Tag.aobjects.acreate(...)`, `await adelete(obj)` | forma parte del bloque |
| `await obj.asave()`, `await Tag.objects.acreate(...)`, `await obj.adelete()`, `await book.tags.aadd(tag)` | lanza `TransactionEscapeError`, no se escribe nada |
| `Book.objects.select_for_update()` ejecutado por Django | lanza `TransactionEscapeError` |
| `await Tag.objects.aget(...)`, `await request.auser()` sin el [backend de Asyncopation](authentication-ES.md) | se ejecuta con una `TransactionEscapeWarning`: no ve lo que escribió el bloque |

- **Los helpers `sync_to_async`, los receptores de señales síncronos y el código de terceros** también se comprueban, incluso en las tareas hijas del
  bloque, y dejan de comprobarse cuando el bloque termina.
- **No se comprueban**, así que todavía pueden salir del bloque en silencio: el código que no lleva consigo el contexto (`loop.run_in_executor()`, un
  `threading.Thread` que inicias), `cursor.callproc()` y el cursor propio del driver, una conexión que Django abrió antes de que
  la app de `asyncopation` estuviera lista, y otro alias de la misma base de datos.
- **Algunas llamadas solo escriben a veces.** `request.auser()` renueva una sesión después de un cambio de `SECRET_KEY` (en la conexión del bloque con el
  [motor de sesiones de Asyncopation](sessions-ES.md)), una lectura de la
  caché en base de datos elimina las entradas vencidas, `ContentType.objects.get_for_model()` inserta una fila que falta. Llámalas
  antes del bloque, o permítelas.
- **Las transacciones de los propios métodos de Asyncopation cuentan**: `adelete()`, `aget_or_create()` y `aupdate_or_create()` abren una, así que un
  receptor síncrono que escribe hace que fallen y se reviertan.
- **Las escrituras muchos a muchos** forman parte del bloque a través de `aq()`: `await aq(book.tags).aadd(tag)`
  ([agregar a una relación](writing-ES.md#agregar-a-una-relación)).

### Salir del bloque a propósito

Lo que debe permanecer cuando el bloque se revierte, como una fila de auditoría, lo indica así:

```python
from asyncopation import allow_django_connection, asave, async_atomic


async def pay(order):
    async with async_atomic():
        with allow_django_connection():
            await AuditEntry.objects.acreate(text="payment started")  # se confirma de inmediato
        order.paid = True
        await asave(order)
```

Es un context manager, no un decorador. Cubre el código de su bloque `with`, las tareas creadas ahí y los hilos de
`sync_to_async` y `asyncio.to_thread`, hasta que termina. Para un receptor que
no puedes editar, envuelve la llamada que envía la señal: `with allow_django_connection(): await adelete(obj)`. Solo
desactiva la comprobación y nada más: la llamada sigue sin ver las escrituras del bloque, y sigue esperando para siempre
cuando toca una fila que el bloque ha bloqueado (MySQL y MariaDB desisten después de 50 segundos).

### Encontrarlos antes de que se ejecuten

Una prueba que ejecuta el código encuentra una escritura. Para encontrar también las lecturas, convierte la advertencia en un error en tus pruebas; entonces se
lanza en el `await` que la causó, un punto que la advertencia por sí sola no puede señalar:

```python
import warnings

import asyncopation

warnings.filterwarnings("error", category=asyncopation.TransactionEscapeWarning)
```

`asave(obj)` y `obj.asave()` son fáciles de confundir. En el código que migras a Asyncopation, búscalos:

```bash
grep -rnE "\.a(save|delete|create[a-z_]*|update[a-z_]*|bulk_[a-z]+|get_or_create|add|set|remove|clear)\(" --include="*.py" .
```

Un resultado es de Asyncopation cuando se llama sobre `aq(...)`, sobre `aobjects` o sobre el módulo (`asyncopation.asave(obj)`), o cuando es
un método de una clase de modelo, QuerySet o manager decorado con `@async_override`, o un método de un `AsyncModel`. Cualquier otra llamada sobre un modelo, un manager o un QuerySet es de Django.

## Una tarea a la vez

Un bloque fija una conexión a la tarea que lo abrió. Se lanza `asyncopation.ConcurrentQueryError` cuando

- otra tarea la usa: una hija de `gather` o de un `TaskGroup`, o cualquier tarea creada dentro del bloque;
- la misma tarea la usa mientras una sentencia o un stream todavía está en curso;
- se usa después de que el bloque terminó.

Ejecuta el trabajo concurrente fuera de la transacción. El error es un `RuntimeError`, no un `DatabaseError`, para que los bucles de reintento no
se lo traguen.

## Después del commit: `on_commit`

`await on_commit(fn, using=None, robust=False)` ejecuta `fn` cuando el bloque más externo se ha confirmado, o de inmediato cuando no hay
bloque.

- **Hay que esperarlo con `await`.** Sin `await` no se registra nada; Python solo advierte que nunca se hizo `await` de la
  corrutina.
- Los hooks se ejecutan uno a la vez, en el orden en que se registraron, después de que la conexión volvió al pool. Si el
  resultado es awaitable, se espera con `await`. Los hooks de un savepoint que se revirtió se descartan.
- Un hook que falla propaga su excepción fuera del bloque, cuyos datos ya están confirmados, y los demás no se ejecutan. Con `robust=True`,
  su `Exception` se registra en `django.db.backends.base` y se ejecuta el siguiente hook.
- Un hook se ejecuta como máximo una vez: una cancelación después del COMMIT descarta los que todavía no se han ejecutado.

## Errores y cancelación

- **Un fallo oculto lanza una excepción.** Supón que un `async_atomic(savepoint=False)` interno falla y capturas su excepción, o que se
  cancela una sentencia y continúas. La transacción queda entonces marcada para rollback, y las consultas lanzan
  `TransactionManagementError`, como en Django. Cuando un bloque así termina sin una excepción, se revierte y
  lanza `TransactionManagementError`. **Django revierte en silencio en este caso.** (Después de perder la conexión en un bloque que no está
  marcado, lo que falla es el COMMIT de Django y el bloque termina con su `OperationalError`).
- **Una cancelación** revierte el bloque y devuelve o descarta la conexión. Nunca se silencia.

## Generadores asíncronos que mantienen un bloque

Cierra un generador así en la tarea que lo itera, e itéralo en una sola tarea:

```python
async with contextlib.aclosing(rows_in_a_transaction()) as rows:
    async for row in rows:
        ...
```

- **`break` no cierra un generador.** Uno que queda suspendido dentro de su bloque hace que el bloque que lo contiene se revierta y lance
  `RuntimeError`. Uno que el event loop finaliza en otra tarea sale de su bloque sin confirmar.
- **El bloque del generador es para su propio cuerpo.** Mientras está suspendido, también en el cuerpo del `async for`, tus consultas, bloques
  y llamadas a `on_commit` en esa base de datos lanzan `ConcurrentQueryError` (a diferencia de Django síncrono). Para usar la
  base de datos ahí, envuelve el bucle en su propio bloque `async_atomic()`: el bloque del generador pasa a ser un savepoint de este.
- **Un paso ejecutado por otra tarea** (`create_task(anext(gen))`, un fixture que se desmonta en otra tarea) lanza
  `ConcurrentQueryError`.
- **Un `@asynccontextmanager`** puede mantener un bloque: el cuerpo del `async with` puede usarlo. Solo el código posterior a
  su `yield` debe ejecutarse en la tarea que entró en él.
- **De una instancia compartida** (un `async_atomic()` a nivel de módulo que usan varias solicitudes) no se puede salir desde otra tarea, tampoco
  cerrando el generador de esa tarea: eso lanza `RuntimeError`, y la conexión vuelve cuando termina la tarea que abrió el
  bloque.

## Corrutinas que comparten un contexto

Esto afecta a los receptores asíncronos de una misma señal (`Signal.asend`) y a las tareas que creas con `context=`.

- Cada corrutina conserva su propio bloque. Un segundo bloque en la misma base de datos en ese contexto lanza `ConcurrentQueryError`.
- El código que copia el contexto y lo vuelve a escribir - una señal anidada, `sync_to_async`, `acreate()` o `aget()` del propio Django -
  tiene dos efectos. Una tarea creada entre un `await` de ese tipo y la siguiente consulta no hereda el bloque. Y un bloque
  que ya terminó puede reaparecer: la siguiente consulta en esa base de datos lanza entonces `ConcurrentQueryError`; nunca
  se ejecuta fuera de una transacción.
- `aq(qs).adelete()` y `asave()` limpian después de las señales que envían. Tras un `Signal.asend` que tú esperas con `await`, o tras uno del propio Django, no
  se limpia nada. El handler ASGI hace `await` de `request_started.asend` antes de la solicitud, así que un bloque que uno de sus receptores dejó
  abierto hace que las consultas de esa solicitud lancen una excepción hasta que la propia solicitud abra un bloque.

Por eso, evita `async_atomic` en los receptores de señales que Asyncopation no envía.
