<!-- i18n: source=docs/guide/reference.md source-sha256=0a216283f1e1 -->
# Referencia de la API

Todos los nombres públicos, con la página que explica cada uno. Todo lo demás, y cada módulo o atributo que empieza
con un guion bajo, es interno y puede cambiar sin previo aviso.

## `asyncopation`

| Nombre | Qué hace |
|---|---|
| `aq(queryset_or_manager)` | un [`AsyncQuerySet`](reading-ES.md) alrededor de un QuerySet, un manager o un manager relacionado |
| `AsyncObjects()` | [`aobjects = AsyncObjects()`](reading-ES.md#aobjects-el-nivel-del-manager) en un modelo; `AsyncObjects.attach(Model)` para uno que no puedes editar; crea una subclase para tus propios métodos asíncronos de manager. `manage.py check` advierte de las [clases que cambian las filas al leerlas](reading-ES.md#clases-que-cambian-las-filas-al-leerlas) (`asyncopation.W004`) |
| `AsyncQuerySet` | el tipo que devuelve `aq()`; nunca se crea a mano |
| `declare(queryset)` | una [consulta que se compila una sola vez](reading-ES.md#consultas-que-se-ejecutan-a-menudo-declare) y se evalúa con otros valores |
| `Param(name)` | el lugar de un valor en ella |
| `DeclaredQuery` | lo que devuelve `declare()`: `await q.alist(**values)`, `q.aget(**values)`, `q.afirst(**values)` |
| `AsyncRawQuerySet` | el tipo que devuelve [`raw()`](reading-ES.md#sql-directo-raw), y `aq()` para un `RawQuerySet` |
| `await afetch(instance, name, *, mode=AFETCH_PEERS)` | carga una [relación o un campo diferido](relations-ES.md) y lo devuelve |
| `await aprefetch_related_objects(instances, *lookups)` | [`prefetch_related()`](reading-ES.md#prefetch_related) para objetos que ya están cargados |
| `AFETCH_PEERS`, `AFETCH_ONE` | cargar para todos los objetos de la misma consulta, o solo para este |
| `AsyncFetch()` | `afetch = AsyncFetch()` en un modelo permite `await obj.afetch(name)`; `AsyncFetch.attach(Model)` |
| `await asave(obj, *, force_insert, force_update, using, update_fields)` | [`obj.save()`](writing-ES.md) |
| `await asave_base(obj, ..., behind=None)` | lo que el `asave()` propio de un modelo llama en lugar de `super().save()` |
| `await adelete_base(obj, ..., behind=None)` | lo que el `adelete()` propio de un modelo llama en lugar de `super().delete()` |
| `aq_base(queryset_or_manager, *, behind=None)` | lo que la versión asíncrona de un [método de QuerySet o de manager](writing-ES.md#clases-queryset-y-manager-con-métodos-propios) usa en lugar de `super()` |
| `@async_version_of(function)` | declara la versión asíncrona de una [función de `SET()`, un valor por defecto o un handler `on_delete`](writing-ES.md#tu-propio-código-en-una-eliminación) |
| `@async_override` | marca un `async def a<name>()` de una clase de modelo, QuerySet o manager como la versión asíncrona de su `<name>()`; para `save()`, [`manage.py check`](writing-ES.md#modelos-que-sobrescriben-save) informa, con el identificador `asyncopation.W001`, de un modelo al que le falta una |
| `await arefresh_from_db(obj, *, using=None, fields=None, from_queryset=None)` | [`obj.refresh_from_db()`](writing-ES.md#recargar-una-instancia) |
| `AsyncModel` | un mixin, `class Book(AsyncModel, models.Model)`: [`obj.asave()`, `obj.adelete()` y `obj.arefresh_from_db()`](writing-ES.md#asyncmodel-los-nombres-de-django) en la conexión de Asyncopation; `manage.py check` informa, con los identificadores `asyncopation.W001` y `asyncopation.W002`, de las sobrescrituras sin una versión `async def` |
| `await adelete(obj, *, using=None, keep_parents=False)` | [`obj.delete()`](writing-ES.md#eliminar) |
| `async_atomic(using=None, savepoint=True, durable=False)` | [`transaction.atomic`](transactions-ES.md): `async with`, o un decorador para funciones de corrutina |
| `await on_commit(func, using=None, robust=False)` | ejecuta `func` después de que se confirma el bloque más externo |
| `await aprime_content_types(*models, using=None, for_concrete_models=True)` | llena la caché de ContentType de Django para las [relaciones genéricas](reading-ES.md#managers-relacionados-y-relaciones-genéricas) |
| `await setup(aliases=None)` | abre los pools del event loop en ejecución ([puesta en marcha](setup-ES.md)) |
| `await close(timeout=None)` | los cierra; 10 segundos por defecto |
| `configure()` | vuelve a leer `DATABASES`; `AppConfig.ready()` lo hace al iniciar |
| `observe(fn, *, params=False)` | `with observe(fn):` informa de [cada consulta](observing-ES.md) a una función |
| `intercept(fn)` | `with intercept(fn):` envuelve cada sentencia en una función asíncrona |
| `allow_django_connection()` | `with allow_django_connection():` permite que [la conexión propia de Django](transactions-ES.md#salir-del-bloque-a-propósito) escriba dentro de un bloque abierto |
| `ConcurrentQueryError` | otra tarea usó una conexión que pertenece a una tarea, o se usó mientras estaba ocupada |
| `SyncEvaluationError` | una evaluación síncrona (`list()`, `len()`, `get()`) de un QuerySet de `aq()`, o un QuerySet que se pasó a `aprefetch_related_objects()` |
| `TransactionEscapeError` | la conexión propia de Django estaba a punto de [escribir dentro de un bloque abierto](transactions-ES.md#los-métodos-propios-de-django-no-forman-parte-del-bloque) o, en una prueba que se revierte, de [cargar o eliminar una sesión guardada](sessions-ES.md#en-las-pruebas) |
| `TransactionEscapeWarning` | leyó ahí; es una `RuntimeWarning` |

## `AsyncQuerySet` y `AsyncObjects`

| | Métodos |
|---|---|
| Lectura | `alist()`, `aget()`, `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`, `acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()`, `aiterator()` |
| SQL directo | [`raw()`](reading-ES.md#sql-directo-raw), un `AsyncRawQuerySet` con `alist()`, `async for`, `prefetch_related()`, `using()` |
| Escritura | `acreate()`, `abulk_create()`, `aget_or_create()`, `aupdate_or_create()`, `aupdate()`, `abulk_update()` |
| Solo managers relacionados | [`aadd()`, `aremove()`, `aclear()`, `aset()`](writing-ES.md#agregar-a-una-relación) en `aq(book.tags)` |
| Solo `AsyncQuerySet` | `adelete()`, `async for`, slices, `\|`, `&`, `^`, `.queryset` (el QuerySet de Django que contiene) |

Excepto `alist()`, que devuelve las filas como una lista, cada uno tiene los argumentos y el resultado del
método de Django con el mismo nombre. Todo lo demás (`filter()`, `order_by()`, tus propios métodos de QuerySet y de
manager) es de Django, y un QuerySet que devuelva se envuelve de nuevo.

## `asyncopation.connection`

| Nombre | Qué hace |
|---|---|
| `asyncopation.asgi.get_asgi_application()` | la de Django, con un handler que inicia un hilo solo para una solicitud que lo necesita ([puesta en marcha](setup-ES.md)) |
| `asyncopation.connection.asgi.LifespanApp(app)` | abre los pools cuando el servidor inicia y los cierra cuando se apaga |
| `add_observer(fn, *, params=False)`, `remove_observer(fn)` | observadores para todo el proceso |
| `add_interceptor(fn)`, `remove_interceptor(fn)` | interceptores para todo el proceso |
| `QueueObserver(maxsize=1000)` | entrega los eventos a un consumidor asíncrono |
| `QueryEvent` | lo que recibe un observador |
| `pool_stats(alias="default")` | conexiones en uso, libres y esperadas en el pool de este event loop, como un `PoolStats` ([observar](observing-ES.md#números-del-pool)) |

`setup`, `close`, `configure`, `observe` e `intercept` también están aquí.

## `asyncopation.testing`

| Nombre | Qué hace |
|---|---|
| `capture_queries(using="default", *, params=False)` | las consultas de un bloque ([pruebas](testing-ES.md)); devuelve un `QueryCapture` de `CapturedQuery` |
| `assert_num_queries(n, *, using="default")` | falla cuando un bloque ejecuta otro número de consultas |
| `rolled_back(*aliases, timeout=5.0)` | un context manager asíncrono: revierte lo que escribe la prueba ([pruebas](testing-ES.md#pruebas-que-se-revierten)) |
| `AsyncClient()` | el `AsyncClient` de Django, para pruebas que se revierten: guarda la [sesión](sessions-ES.md#en-las-pruebas) de una solicitud, y un [inicio de sesión](authentication-ES.md#en-las-pruebas), en la transacción de la prueba. `RollbackTestCase.async_client` es uno |
| `RollbackTestCase` | un `TestCase` de Django cuyas pruebas asíncronas se revierten, con `asyncSetUp()`, `asyncTearDown()` y el atributo `rollback_timeout` (5.0) |
| `RecordingDriver(capabilities=None)` | un driver sin base de datos: entran resultados en cola y sale un registro de objetos `Statement`; sus conexiones son objetos `RecordingConnection` |
| `ExecResult`, `Capabilities` | el resultado de una sentencia, y lo que puede hacer un driver |
| `NoQueuedResult` | se ejecutó una sentencia y no había ningún resultado en cola para ella |

## `asyncopation.auth`

| Nombre | Qué hace |
|---|---|
| `await alogin(request, user, backend=None)` | [`django.contrib.auth.alogin()`](authentication-ES.md) que escribe `last_login` en la conexión de Asyncopation |
| `backends.ModelBackend` | el `ModelBackend` de Django con métodos asíncronos en las conexiones de Asyncopation, para `AUTHENTICATION_BACKENDS`; [crea una subclase](authentication-ES.md#un-modelo-de-usuario-o-un-backend-propio) para cambiar quién puede iniciar sesión |

## Configuración

| Opción | Base de datos | |
|---|---|---|
| `DATABASES[alias]["OPTIONS"]["pool"]` | PostgreSQL | opciones de `psycopg_pool.AsyncConnectionPool` ([puesta en marcha](setup-ES.md)) |
| `DATABASES[alias]["OPTIONS"]["connect_timeout"]` | MySQL, MariaDB | segundos para cada inicio de sesión de `setup()` / apertura diferida, 10 por defecto; cubre `init_command` y la consulta de sondeo ([MySQL](mysql-ES.md#driver-y-opciones)) |
| `DATABASES[alias]["ASYNCOPATION"]["pool"]` | MySQL, MariaDB, Oracle | `min_size`, `max_size`, `timeout`, `max_waiting`, `max_idle` ([MySQL](mysql-ES.md), [Oracle](oracle-ES.md)) |
| `DATABASES[alias]["ASYNCOPATION"]["kill_on_cancel"]` | MySQL, MariaDB | detiene en el servidor la sentencia de una tarea cancelada |
| `DATABASES[alias]["ASYNCOPATION"]["password"]` | todas | función asíncrona llamada para cada conexión; devuelve un `str` ([puesta en marcha](setup-ES.md#contraseñas-desde-una-función)) |
| `DATABASES[alias]["ASYNCOPATION"]["engine"]` | todas | motor canónico junto a un backend del proyecto en `ENGINE` ([puesta en marcha](setup-ES.md#un-backend-de-tu-proyecto)) |
| `DATABASES[alias]["CONN_HEALTH_CHECKS"]` | todas | comprueba una conexión en cada préstamo, un viaje de ida y vuelta más ([puesta en marcha](setup-ES.md#pools-de-conexiones)) |
| `DATABASES[alias]["DISABLE_SERVER_SIDE_CURSORS"]` | todas | como en Django; necesario [detrás de algunos poolers](proxies-ES.md) |
| `SESSION_ENGINE = "asyncopation.sessions.db"` | todas | [sesiones en base de datos](sessions-ES.md) en las conexiones de Asyncopation |
| `AUTHENTICATION_BACKENDS = ["asyncopation.auth.backends.ModelBackend", ...]` | todas | [usuarios y permisos](authentication-ES.md) en las conexiones de Asyncopation |
