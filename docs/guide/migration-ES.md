<!-- i18n: source=docs/guide/migration.md source-sha256=a9b9133f7e35 -->
# Migrar desde el ORM asíncrono del núcleo de Django

`aget()`, `acreate()`, `asave()` y `async for` de Django ejecutan el ORM síncrono en un hilo
(`sync_to_async`), una operación a la vez por solicitud. Asyncopation ejecuta los mismos QuerySets en un driver asíncrono.
Los modelos, las migraciones, los QuerySets y el admin quedan como están, y ambas formas funcionan en paralelo, así que puedes migrar
una vista a la vez.

## Pasos

1. Instala el paquete y envuelve la aplicación ASGI ([puesta en marcha](setup-ES.md)).
2. Declara `aobjects = AsyncObjects()` en los modelos que más consultas, o usa `aq(...)` alrededor de los
   QuerySets que tienes.
3. Cambia las llamadas según la tabla de abajo.
4. Ejecuta la vista. Una relación o un campo que no se cargó lanza `FieldFetchBlocked`, y el mensaje lo nombra:
   agrega `select_related()` / `prefetch_related()`, o cárgalo con [`afetch()`](relations-ES.md).
5. Reemplaza los helpers `sync_to_async` alrededor de `transaction.atomic()` por [`async_atomic`](transactions-ES.md).

## Qué cambiar

| Django | Asyncopation |
|---|---|
| `[b async for b in qs]` | `await aq(qs).alist()` |
| `async for b in qs` | `async for b in aq(qs)` |
| `qs.aiterator()` | `aq(qs).aiterator()`, cerrado con `contextlib.aclosing` |
| `await Book.objects.aget(pk=1)` | `await Book.aobjects.aget(pk=1)` |
| `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`, `acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()` | el mismo nombre en `aq(qs)` o `aobjects` |
| `await sync_to_async(lambda: book.author)()` | `await afetch(book, "author")` |
| `await aprefetch_related_objects(books, "tags")` | lo mismo con `from asyncopation import aprefetch_related_objects`; pasa una lista, no un QuerySet |
| `await Book.objects.acreate(...)` | `await Book.aobjects.acreate(...)` |
| `abulk_create()`, `abulk_update()`, `aupdate()`, `aget_or_create()`, `aupdate_or_create()` | el mismo nombre en `aq(qs)` o `aobjects` |
| `await book.asave()` | `await asave(book)`, o sin cambios en un [`AsyncModel`](writing-ES.md#asyncmodel-los-nombres-de-django) |
| `await qs.adelete()` | `await aq(qs).adelete()` |
| `await book.adelete()` | `await adelete(book)`, o sin cambios en un `AsyncModel` |
| `await book.arefresh_from_db(fields=["price"])` | `await arefresh_from_db(book, fields=["price"])`, o sin cambios en un `AsyncModel` |
| `async for book in Book.objects.raw(sql)` | `async for book in aq(Book.objects).raw(sql)` |
| `await author.books.acreate(...)` | `await aq(author.books).acreate(...)` |
| `await book.tags.aadd(tag)`, `aset()`, `aremove()`, `aclear()` | los mismos nombres en `aq(book.tags)` |
| `sync_to_async` alrededor de `transaction.atomic()` | `async with async_atomic():` |
| `transaction.on_commit(fn)` | `await on_commit(fn)` |
| `CaptureQueriesContext`, `assertNumQueries` | [`capture_queries()`, `assert_num_queries()`](testing-ES.md) |

**Los nombres en `objects` se siguen ejecutando en un hilo.** `await Book.objects.aget(pk=1)` no lanza nada y no
usa Asyncopation; al migrar, busca los métodos `a*` en `objects`, en los managers relacionados (`aadd()`, `aset()`, ...) y en las instancias. Dentro de un
bloque `async_atomic`, sus escrituras lanzan `TransactionEscapeError` y sus lecturas emiten una advertencia
([transacciones](transactions-ES.md#los-métodos-propios-de-django-no-forman-parte-del-bloque) tiene una búsqueda para encontrarlos).

## Qué se comporta de otra manera

- **El acceso diferido lanza una excepción.** En los objetos que cargó Asyncopation, `book.author` lanza `FieldFetchBlocked` en lugar de
  `SynchronousOnlyOperation`, también en código síncrono. Un objeto que pasas a código que depende de la carga
  diferida (una plantilla, un serializador) necesita que sus relaciones se carguen antes.
- **Las consultas pueden ejecutarse de verdad al mismo tiempo.** Un `asyncio.gather()` con diez consultas toma hasta diez conexiones
  del pool, mientras que Django las ejecuta una tras otra en una sola. Dimensiona el pool para ello ([puesta en marcha](setup-ES.md)).
- **La conexión propia de Django es otra sesión.** Lo que `transaction.atomic()` escribió y no confirmó es invisible para
  Asyncopation, y viceversa. No mezcles ambos en una misma unidad de trabajo: los receptores de señales
  síncronos, los helpers `sync_to_async` y el código de terceros dentro de un bloque `async_atomic` trabajan fuera de su
  transacción, así que una escritura ahí lanza `TransactionEscapeError`, a menos que la
  [permitas](transactions-ES.md#salir-del-bloque-a-propósito).
- **Un bloque que oculta un fallo lanza una excepción.** `async_atomic` lanza `TransactionManagementError` donde
  Django revierte en silencio ([transacciones](transactions-ES.md)).
- **Tus propios `save()`, `delete()` y métodos de QuerySet y manager** son síncronos. Una llamada que se saltaría uno de ellos se rechaza hasta que indiques cuál es la
  versión asíncrona (`@async_override`), también en una lectura como `acount()`. `on_delete=SET(function)` con una función que hace consultas necesita `@async_version_of` ([escritura](writing-ES.md)).
- **Pruebas.** El `TestCase` de Django envuelve cada prueba en una transacción en la conexión de Django. Asyncopation no ve
  lo que la prueba creó ahí, y lo que escribe no se revierte. Usa `RollbackTestCase` y crea las filas con `aobjects`
  ([pruebas](testing-ES.md)). Las pruebas con factories basadas en el ORM de Django se quedan con `TransactionTestCase`.

## Qué queda en manos de Django

Las migraciones, el admin, los formularios y las vistas
síncronas siguen usando la conexión de Django, en un hilo cuando se llaman desde código asíncrono. Las sesiones y la autenticación (`request.auser()`, `aauthenticate()`) también, hasta que elijas el
[motor de sesiones](sessions-ES.md) y el [backend de autenticación](authentication-ES.md) de Asyncopation. Eso es seguro junto a Asyncopation. `ATOMIC_REQUESTS` tampoco funciona con vistas asíncronas en Django: usa `@async_atomic` en la vista.

## Limitaciones conocidas

- Bases de datos: PostgreSQL, MySQL, MariaDB y Oracle. SQLite no se admite. Oracle funciona solo en el Thin mode de python-oracledb y tiene
  [diferencias propias](oracle-ES.md#qué-es-diferente-en-oracle).
- Solo Django 6.1: Asyncopation usa partes internas del ORM, así que cada versión menor de Django necesita su propia versión de Asyncopation.
- Solo ASGI (o el servidor de [django-bolt](api-frameworks-ES.md#django-bolt)): un pool pertenece a un event loop, y bajo WSGI cada vista asíncrona se ejecuta en su propio event loop.
- Se rechazan con `NotImplementedError`, porque la versión asíncrona se saltaría tu código: las sobrescrituras de `save()` y `delete()`, y de los métodos de lectura y escritura de una clase QuerySet o
  manager, sin una [versión asíncrona declarada](writing-ES.md#clases-queryset-y-manager-con-métodos-propios); las sobrescrituras de los pasos internos `_insert()`, `_batched_insert()`, `_raw_delete()` y `_earliest()`; y los
  descriptores de relación propios.
- No se llaman, sin que haya un error: un `count()` u otro método de lectura que sobrescribe una clase **manager**, y un `iterator()`; `acount()` y `aiterator()` de Django tampoco
  los llaman. Hay tres más que no se llaman para las filas de una consulta, aunque **Django sí los llama**: una sobrescritura de `_fetch_all()`, `_prefetch_related_objects()`, `__iter__()`, `aiterator()` o `__aiter__()` ([`manage.py check` señala muchas de ellas](reading-ES.md#clases-que-cambian-las-filas-al-leerlas)), un método asignado a una instancia de QuerySet y uno que un paquete aplica como parche a la propia clase `QuerySet` de Django. Revisa si los paquetes que usas los tienen. `get_queryset()` y tus propios métodos encadenables sí se aplican.
- Un handler `on_delete` propio recibe un collector que solo registra las llamadas y tiene [una parte de los métodos del de Django](writing-ES.md#tu-propio-código-en-una-eliminación).
- Una sentencia cancelada en MySQL y MariaDB se sigue ejecutando en el servidor, a menos que actives
  `kill_on_cancel` ([MySQL](mysql-ES.md)). En Oracle, una sentencia que espera un bloqueo también continúa ([Oracle](oracle-ES.md#sentencias-canceladas)).
- **Tiempos límite de inicio de sesión en MySQL y MariaDB.** `OPTIONS["connect_timeout"]` también limita `init_command` y la consulta
  de sondeo de `setup()` (y de la primera consulta); un `init_command` más lento que él falla con `OperationalError` 2013
  donde el `connect_timeout` de Django no lo cubre ([MySQL](mysql-ES.md#driver-y-opciones)).
- Las advertencias de obsolescencia de Django pueden señalar un archivo de Asyncopation en lugar del tuyo
  ([lectura](reading-ES.md)).
- Contraseñas cambiantes: `DATABASES[alias]["ASYNCOPATION"]["password"]` recibe una función asíncrona para
  las conexiones de Asyncopation; las conexiones propias de Django necesitan una subclase de backend en `ENGINE` y
  `ASYNCOPATION["engine"]`. Los paquetes que leen sus propias claves de `OPTIONS`, como
  django-iam-dbauth, no se pueden usar en el mismo alias, y el ejemplo de IAM no se probó contra una
  instancia real de RDS ([puesta en marcha](setup-ES.md#contraseñas-desde-una-función)).
