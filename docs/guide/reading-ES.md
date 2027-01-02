<!-- i18n: source=docs/guide/reading.md source-sha256=590cfdb5a048 -->
<!-- i18n: source=docs/guide/reading.md source-sha256=3cb4f6789f24 -->
# Leer datos

`aq()` envuelve cualquier QuerySet o manager. Encadénalo como siempre y haz `await` de la evaluación: Django construye el SQL y un
driver asíncrono nativo lo ejecuta.

```python
from asyncopation import aq

books = await aq(Book.objects.filter(published=True).order_by("title")).alist()
book = await Book.aobjects.aget(pk=1)  # con `aobjects = AsyncObjects()` en el modelo
how_many = await Book.aobjects.filter(published=True).acount()
titles = await aq(Book.objects.values_list("title", flat=True)).alist()
```

Los métodos son `alist()`, `aget()`, `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`,
`acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()`, `aiterator()` y `async for`, con
`select_related()` y `prefetch_related()`. Los [managers relacionados](#managers-relacionados-y-relaciones-genéricas) también funcionan.

## Qué lanza una excepción en lugar de consultar

- **Una relación o un campo que no se cargó** lanza `FieldFetchBlocked` cuando lo lees, con el mensaje de Django y una
  nota que menciona `afetch()`. Cárgalo con la consulta (`select_related()`, `prefetch_related()`) o
  después con [`afetch()`](relations-ES.md).
- **Una evaluación síncrona** (`list(aq(qs))`, `aq(qs).get()`, `len(...)`, `aq(qs).iterator()`, un slice con paso, como
  `aq(qs)[::2]`) lanza `asyncopation.SyncEvaluationError`.
- **Un método `a*` que una versión posterior de Django agregue** lanza `NotImplementedError` hasta que Asyncopation lo tenga.

## Cómo trata `aq()` tu QuerySet

- Envuelve un **clon**, así que `alist()` nunca llena la caché del QuerySet que pasas: uno guardado en un atributo de
  clase no devuelve filas obsoletas a solicitudes posteriores. Las combinaciones siguen la misma regla
  (`aq(Book.objects.none()) | qs`, `.union(qs)`, donde Django devuelve el propio `qs`). El QuerySet nuevo que crea un manager se usa directamente; `Manager.get_queryset()`
  y tus propios métodos encadenables deben devolver un QuerySet nuevo, como hacen los de Django.
- Un QuerySet cuya caché de resultados **ya está llena** (un manager relacionado con prefetch, uno evaluado de forma síncrona) solo se
  lee. Sus instancias conservan el modo de carga con el que se cargaron, que puede cargar de forma diferida y síncrona.
- Mantén el wrapper **a la izquierda** de `|`, `&` y `^`. `QuerySet | aq(...)` ejecuta el operador de Django y devuelve un
  QuerySet normal sin el modo que lanza excepciones.
- Un wrapper **dentro de un argumento** (`Prefetch(queryset=aq(...))`, una lista, un `Q`) no se admite: pasa su `.queryset`.
- Un QuerySet que no puede tener coincidencias (`.none()`, `pk__in=[]`) no ejecuta ninguna sentencia, pero abre el pool de la base de datos la primera
  vez.

## El modo de carga de las instancias

`aq()` y `aobjects` usan el modo de carga (fetch mode) `FETCH_RAISE` de Django, ampliado para recordar qué instancias cargó una misma consulta
([ADR-0010](../adr/0010-async-fetch-modes-afetch.md)). Así es como `afetch()` carga una relación para todas ellas en una sola
consulta. Un QuerySet que pasas en el `FETCH_RAISE` de Django también recibe este modo.

- Una instancia tiene el modo **solo una vez que está construida**. El código en `__init__`, en un handler de `pre_init` / `post_init` o en una
  sobrescritura de `from_db()` antes de que `super().from_db()` retorne ve el valor por defecto de Django, así que un acceso diferido ahí lanza
  `SynchronousOnlyOperation` en el event loop, donde el ORM síncrono haría una consulta.
- Una **sobrescritura de `from_db()`** que acepta `fetch_mode` debe pasarlo a `super().from_db()`; de lo contrario, sus instancias
  conservan `FETCH_ONE`, como en Django. Una que no lo acepta obtiene aquí de todos modos instancias en el modo que lanza excepciones (el ORM síncrono las deja en
  `FETCH_ONE`), y ese modo reemplaza al que la propia sobrescritura asigne.
- Las instancias serializadas con **pickle** hacen referencia al modo por su ruta de importación, así que deserializarlas requiere que Asyncopation esté instalado.

## Leer muchas filas: `aiterator()`

`async for` sobre un QuerySet de `aq()` carga primero todas las filas y las conserva, como hace Django. `aiterator()`
lee del servidor `chunk_size` filas a la vez y no conserva ninguna:

```python
import contextlib

async with contextlib.aclosing(aq(Book.objects.all()).aiterator(chunk_size=500)) as books:
    async for book in books:
        ...
```

- Retiene una conexión hasta que termina la iteración. `aclosing` la libera de inmediato cuando sales
  del bucle antes de tiempo; sin él, el event loop cierra el generador algún tiempo después.
- Una consulta dentro del bucle toma una segunda conexión del pool. Un pool en el que todas las conexiones están retenidas por
  bucles de este tipo hace que esas consultas esperen hasta el timeout del pool: mantén `max_size` por encima del número de
  bucles que se ejecutan a la vez.
- Dentro de `async_atomic` solo existe la conexión de la transacción, así que una consulta en el bucle lanza
  `ConcurrentQueryError`. Con `prefetch_related()`, en cambio, `aiterator()` obtiene ahí todas las filas
  antes del primer lote y las conserva hasta el final (sus instancias se siguen construyendo lote por
  lote), y se pueden ejecutar otras consultas en el bucle. Un bloque anidado que termina cierra un stream iniciado en
  él; las filas obtenidas para `prefetch_related()` todavía se pueden leer en el bloque externo.
- `prefetch_related()` y `afetch()` cargan las relaciones de un lote a la vez.

## Páginas: el `AsyncPaginator` de Django

`django.core.paginator.AsyncPaginator` acepta tal cual un QuerySet de `aobjects` o de `aq()`:

```python
from django.core.paginator import AsyncPaginator
from django.http import JsonResponse


async def book_list(request):
    paginator = AsyncPaginator(Book.aobjects.order_by("title", "pk"), per_page=25)
    page = await paginator.aget_page(request.GET.get("page"))
    books = await page.aget_object_list()
    return JsonResponse(
        {
            "books": [book.title for book in books],
            "page": page.number,
            "pages": await paginator.anum_pages(),
        }
    )
```

Son dos consultas, el recuento y las filas, más las de `prefetch_related()` si lo hay. Si no hay filas, como mucho el recuento. Una página del mismo paginador que leas después no vuelve a contar. Funcionan todos los métodos del paginador y de sus páginas, y también `async for` sobre ambos; `len(page)` y `page[0]` necesitan antes `aget_object_list()`.

- Pásale un QuerySet, no el manager: `AsyncPaginator(Book.aobjects, 25)` lanza `TypeError` al leer una página, porque un manager no admite slices.
  `Book.aobjects.order_by("pk")` es un QuerySet. Sin un orden, de `order_by()` o del `Meta.ordering` del modelo, Django advierte (`UnorderedObjectListWarning`), porque entonces pueden faltar filas o aparecer dos veces.
- Una plantilla no puede usar `await`, así que lee en la vista lo que necesita y pásaselo. Después de `aget_object_list()`, una plantilla puede recorrer la propia página, pero allí no existen `page.has_next` y similares: con la configuración predeterminada de Django no muestran nada, sin dar error.
- El `Paginator` de Django es síncrono y lanza `SyncEvaluationError` con estos QuerySets. Con un QuerySet de `Book.objects`, `AsyncPaginator` consulta en un hilo, en la conexión de Django.
- Los frameworks de API tienen sus propios paginadores: consulta [frameworks de API](api-frameworks-ES.md).

## Consultas que se ejecutan a menudo: `declare()`

Django vuelve a construir y compilar una consulta en cada evaluación. Si todas las solicitudes ejecutan una misma consulta, declárala una sola vez, con
un `Param` para cada valor que cambia:

```python
from asyncopation import Param, declare

book_by_pk = declare(Book.objects.select_related("author").filter(pk=Param("pk")))
recent = declare(
    Book.objects.filter(author=Param("author"), pages__gte=Param("pages")).order_by("-pk")[:20]
)

book = await book_by_pk.aget(pk=1)
books = await recent.alist(author=1, pages=100)
```

`alist()`, `aget()` y `afirst()` dan lo mismo que dan para el QuerySet con esos valores, con el SQL de Django, y consumen
aproximadamente la mitad del tiempo de CPU en esta biblioteca. `prefetch_related()`, `values()`, `only()` y los slices funcionan como siempre.

- Un `Param` se puede comparar con una columna mediante `=`, `__gt`, `__gte`, `__lt` y `__lte`. En una lista (`__in`), un patrón, un campo booleano o
  JSON, una transformación (`__year`), una expresión, una unión o un `Prefetch` lanza `NotImplementedError`.
- `None` lanza `ValueError`: `filter(field__isnull=True)` es otra consulta. Para una relación, pasa la clave y no el objeto.
- Todo, salvo los `Param`, queda fijo cuando se ejecuta `declare()`. Un manager que filtra por el tenant actual o un
  `timezone.now()` en el QuerySet se evalúa una sola vez, al importar: conviértelo en un `Param`.
- Con una función de zona horaria (`TruncDate`, `__date`), una subconsulta, una unión, un filtro sobre una función de ventana, una clase propia de expresión, de relación o
  de consulta, o una clase de campo propia en una constante o una expresión, el resultado es correcto, pero la consulta se
  compila cada vez. Un campo de ese tipo que solo se selecciona, se usa para ordenar o se compara con un `Param` no influye, a menos que tenga un `select_format()`.

## `ain_bulk()`

`ain_bulk(field_name=...)` selecciona junto con las filas un `field_name` que `defer()` / `only()` dejaron
fuera, mientras que Django lo carga con una consulta por objeto. Una relación como clave (`author`)
no se carga por ti (`FieldFetchBlocked`): agrega `select_related("author")` o usa su columna (`author_id`).

## `prefetch_related()`

`prefetch_related()` acepta lo mismo que el de Django: nombres, lookups anidados, objetos `Prefetch` con un
QuerySet (también con slices) y `to_attr`, `GenericPrefetch`, y todas las relaciones (claves foráneas y
uno a uno en ambos sentidos, muchos a muchos, claves foráneas genéricas y relaciones genéricas), y ejecuta las
sentencias de Django:

```python
authors = await Author.aobjects.prefetch_related(
    "books__tags",
    Prefetch("books", Book.objects.filter(published=True), to_attr="published"),
).alist()
[book.title for book in authors[0].published]  # sin consulta
```

Qué difiere del ORM síncrono: las claves diferidas con `only()` / `defer()` se cargan con una consulta para
todas las filas en lugar de una por fila; los objetos cargados lanzan una excepción ante el acceso diferido, como cualquier otro objeto
que carga Asyncopation (`await obj.afetch(...)`), sea cual sea el `fetch_mode()` que pida el QuerySet del
`Prefetch`; y cuando el prefetch falla o se cancela, el siguiente `alist()` ejecuta de nuevo todo el QuerySet. Un
prefetcher propio (un atributo con un método `get_prefetch_querysets`) y una subclase de
los descriptores de relación de Django que sobrescribe lo que construye su manager lanzan `NotImplementedError`.

Para objetos que ya tienes, `aprefetch_related_objects()` acepta los mismos lookups. Es el `prefetch_related_objects()` de Django:

```python
from asyncopation import aprefetch_related_objects

await aprefetch_related_objects(authors, "books__tags")
```

Los objetos pueden venir de `aq()` o del ORM del propio Django, y deben ser de un solo modelo. Lo que ya está cargado no se
vuelve a cargar, y lo que carga lanza una excepción ante el acceso diferido. Hay dos diferencias con Django:

- Pasa objetos cargados, como la lista que devolvió `alist()`. Un QuerySet lanza `SyncEvaluationError`, a menos que sea uno de
  Django que ya tenga sus filas.
- Tus propios objetos conservan su modo de carga. Lo que se lee de ellos al recorrer un lookup lanza una excepción cuando no está cargado, mientras que
  Django ejecuta una consulta: una relación que lee una propiedad tuya, o una clave foránea genérica cuyo objeto está cargado pero cuya clave
  cambió desde entonces.

## Clases QuerySet con su propio `count()` o `get()`

`acount()` de Django llama en un hilo al `count()` de tu clase QuerySet. `aq(qs).acount()` no puede hacerlo, así que lanza `NotImplementedError` hasta que la clase indique cuál es la versión asíncrona:

```python
from asyncopation import aq_base, async_override


class BookQuerySet(models.QuerySet):
    def count(self):
        return cache.get("books") or super().count()

    @async_override
    async def acount(self):
        return await cache.aget("books") or await aq_base(self).acount()
```

- `aq_base(self).acount()` equivale a `super().count()`; `super().acount()` ejecutaría el de Django, en un hilo. Las demás reglas son las de [las escrituras](writing-ES.md#clases-queryset-y-manager-con-métodos-propios).
- Se aplica a `get`, `first`, `last`, `earliest`, `latest`, `count`, `exists`, `contains`, `aggregate`, `in_bulk` y `explain`, y donde Django llama internamente a uno de ellos: `acontains()` ejecuta tu `aexists()`;
  `aearliest()`, `alatest()`, `aget_or_create()` y `aupdate_or_create()` ejecutan tu `aget()`. `afetch()` hace lo mismo con el manager base del modelo que carga, y `arefresh_from_db()` con el del modelo del objeto o con el QuerySet de `from_queryset=`.
- Un prefetch, una eliminación o una escritura que tiene que cargar una clave que diferiste (`only()`, `defer()`) lo hace con una consulta para todos los objetos. Un manager base con un `get()` propio o un `aget()` marcado propio se rechaza ahí: selecciona la clave, o cárgala antes con `afetch(obj, "author_id")`.
- Un `count()` que solo sobrescribe una clase **manager** no se llama, igual que con el `acount()` de Django. Un `acount()` marcado de una clase manager sí se llama.
- Una [consulta declarada](#consultas-que-se-ejecutan-a-menudo-declare) rechaza `aget()` y `afirst()` cuando la clase tiene los suyos: usa `aq(qs)` ahí.

## Clases que cambian las filas al leerlas

Algunas clases QuerySet sobrescriben `_fetch_all()`, `_prefetch_related_objects()`, `__iter__()`, `aiterator()` o `__aiter__()` para cambiar las filas que Django leyó.
Asyncopation no llama a estos métodos para las filas de una consulta, y no lanza ningún error, porque algunos no cambian nada o solo lo hacen en ciertos casos. Las filas pueden ser entonces distintas de las de Django.
`manage.py check` advierte de ellos (`asyncopation.W004`), y también de una clase de manager con un `aiterator()` propio, con el nombre del modelo, de la clase y del método:

- Mira qué hace el método. Lo que puede hacer el SQL va en `get_queryset()` o `annotate()`, que sí se aplican. Si no, hazlo después de `alist()`, o lee con el QuerySet de Django.
- Si la sobrescritura no afecta a lo que lees, silencia la advertencia en los settings. Django la silencia para todos los modelos:

```python
SILENCED_SYSTEM_CHECKS = ["asyncopation.W004"]
```

- La comprobación mira los managers de los modelos con `aobjects` y de los `AsyncModel`, y llama al `get_queryset()` que sobrescriben. Si este consulta la base de datos, también lo hace aquí.
  Un error en él se pasa por alto. Si más tarde devuelve otra clase, por ejemplo en una petición, la comprobación no la ha visto.
- No ve el código que solo usa `aq()` con otros modelos, un modelo relacionado sin `aobjects` que lee un prefetch, un manager que un descriptor crea al leerlo (`history` de django-simple-history),
  un método asignado a una instancia de QuerySet ni un paquete que modifica la propia clase `QuerySet` de Django.

## SQL directo: `raw()`

```python
books = await aq(Book.objects).raw("SELECT * FROM catalog_book WHERE pages > %s", [300]).alist()

async for book in Book.aobjects.raw("SELECT id, title, pages * 2 AS twice FROM catalog_book"):
    print(book.title, book.twice)
```

Acepta los argumentos del `raw()` de Django y devuelve los mismos objetos ([ADR-0022](../adr/0022-raw-queries.md)). Una columna que no es un campo se convierte en un atributo. Un campo que la
sentencia omite lanza una excepción cuando lo lees, hasta que `afetch()` lo carga. `prefetch_related()` y `using()` funcionan, y `aq()` también acepta un
`RawQuerySet` que ya tengas. Como en Django, pasa los valores como parámetros, nunca en el texto SQL.

- Todas las filas se cargan de una vez, también con `async for`. Para un resultado grande, usa [`aiterator()`](#leer-muchas-filas-aiterator) de una consulta normal.
- En un lookup, pasa las filas: `filter(author__in=await authors.alist())`. La propia consulta raw lanza `SyncEvaluationError` ahí.
- Una sentencia que no devuelve filas se ejecuta y después lanza `TypeError`.
- Una sentencia que escribe y devuelve filas (`UPDATE ... RETURNING`) se ejecuta dos veces cuando dos llamadas a `alist()` se ejecutan al mismo tiempo. Una segunda llamada después de que la primera tiene sus
  filas, también tras un `prefetch_related()` fallido, no vuelve a escribir.
- Una subclase de `RawQuerySet` lanza `NotImplementedError`.

## `aobjects`: el nivel del manager

Un modelo que declara `aobjects = AsyncObjects()` (uno de terceros lo obtiene con
`AsyncObjects.attach(Model)`) tiene un objeto a nivel de manager junto a `objects` (ADR-0009). No es un
`Manager` de Django y nunca reemplaza a `objects`. Está vinculado al manager por defecto del modelo y
se comporta como él:

- Los métodos de QuerySet devuelven un `AsyncQuerySet` (`Book.aobjects.filter(...)`, los métodos de un QuerySet
  personalizado), y también los métodos definidos solo en el manager (`Book.aobjects.published()`).
  `Book.aobjects.all()` respeta la sobrescritura de `all()` del manager, como hace `Book.objects.all()`.
- Los métodos de evaluación están disponibles: `await Book.aobjects.aget(pk=1)`, `alist()`, `afirst()`, `acount()`,
  `aexists()`. Cada llamada ejecuta su propia consulta, como en un manager.
- Lo que un manager no puede hacer necesita antes `.all()`: los slices (`Book.aobjects.all()[:20]`), `|` / `&` /
  `^`, `.queryset` y `async for`.
- `Book.aobjects.db_manager("replica")` conserva tu subclase, y `aq(Book.aobjects)` es un
  `AsyncQuerySet` nuevo.
- Las corrutinas y los generadores asíncronos que define un manager de Django (`UserManager.acreate_user`,
  `aget_by_natural_key`) lanzan `NotImplementedError`, porque se ejecutan con `sync_to_async` (un
  hilo). Lo mismo hace un método de manager que devuelve una corrutina o un generador asíncrono.
- Los métodos de manager o de QuerySet que consultan de forma síncrona (`create_user`, `get_by_natural_key`,
  `return self.first().title`) siguen lanzando `SynchronousOnlyOperation`.

Escribe la lógica asíncrona del manager en una subclase. Esta accede a la API de QuerySet a través de `self` y hace su
E/S con los métodos de evaluación, así que no hay ningún salto a un hilo:

```python
from asyncopation import AsyncObjects


class BookAsyncObjects(AsyncObjects):
    async def apublished_by(self, author):
        return await self.filter(author=author, published=True).alist()

    async def aget(self, *args, **kwargs):  # los métodos de evaluación se pueden sobrescribir
        return await super().aget(*args, **kwargs)


class Book(models.Model):
    aobjects = BookAsyncObjects()  # modelo de terceros: BookAsyncObjects.attach(Book)
```

Qué debes saber sobre las subclases:

- `self.model` es la clase desde la que se leyó el objeto (un modelo hijo o proxy vincula el suyo), y
  `model` y `name` no se pueden redefinir (`TypeError`).
- Los nombres que empiezan con `_asyncopation_` están reservados para el mecanismo de vinculación. Esto no se
  comprueba, así que no definas nombres así en una subclase.
- `super()` solo llega a lo que define `AsyncObjects` (los métodos de evaluación). No llega a los nombres que se
  delegan. Llama al método propio del manager con `super().__getattr__("published")(...)`, o a un método de
  QuerySet con `aq(self).filter(...)`.
- La sobrescritura de un método de evaluación se aplica solo a la llamada a nivel de manager. `Book.aobjects.filter(...).aget()`
  y `aq(Book.aobjects).aget()` van al `AsyncQuerySet` y no pasan por ella, igual que sobrescribir
  `Manager.get` no cambia `Book.objects.filter().get()`. Una sobrescritura que se usa para el control de acceso
  debe cubrir también los métodos encadenables.

Un `create_user` asíncrono es un método de la subclase como
`return await self.acreate(username=username, password=make_password(password))`. `make_password`
calcula el hash en el event loop y lo bloquea durante el tiempo de CPU del hash.

`aobjects` no rechaza un modelo que fue sustituido (swapped); adjúntalo al modelo que está en uso.

## Managers relacionados y relaciones genéricas

`aq()` acepta un manager relacionado igual que un QuerySet: claves foráneas inversas, muchos a muchos en ambos
sentidos, claves foráneas inversas con clave primaria compuesta y relaciones genéricas, con todos los métodos de evaluación y cualquier
encadenamiento. Un manager con prefetch se lee de su caché de prefetch, sin ninguna sentencia, como lo lee el
manager síncrono.

```python
books = await aq(author.books.filter(published=True)).alist()
tags = await aq(book.tags).acount()
has_editions = await aq(book.editions).aexists()  # FK inversa con clave primaria compuesta
```

Una relación genérica (`GenericRelation`, como `author.comments`) necesita su ContentType antes de que
se ejecute `aq()`: el descriptor de Django lo busca cuando se lee `author.comments`, y con la caché de
ContentType vacía esa búsqueda es una consulta síncrona, así que en una corrutina lanza
`SynchronousOnlyOperation`. Llena antes la caché de Django con `aprime_content_types()`, que ejecuta la
búsqueda en el driver de Asyncopation (ADR-0012):

```python
import asyncopation

# una vez, al iniciar (p. ej., tras `await asyncopation.setup()` en tu handler de lifespan):
# todas las filas de ContentType de la base de datos por defecto, una consulta
await asyncopation.aprime_content_types()

# o por modelo; un modelo que ya está en caché no cuesta ninguna consulta
await asyncopation.aprime_content_types(Author, Book)

# por base de datos: la caché es por alias, y el descriptor lee el alias del que vino la instancia
await asyncopation.aprime_content_types(Author, using="replica")
comments = await aq(author.comments).alist()  # author se leyó de "replica"
```

- Sin argumentos (también con una lista vacía desempaquetada, `aprime_content_types(*[])`) carga las filas del
  alias, pero **no puede informar de una fila que falta**: un modelo sin una fila de
  ContentType sigue haciendo una consulta (y lanza `SynchronousOnlyOperation`) cuando se lee su relación
  genérica. Pasa los modelos para que se informe de ello: un modelo sin fila lanza
  `ContentType.DoesNotExist` después de guardar en caché las filas encontradas. El helper nunca crea filas
  (la búsqueda del propio Django sí lo haría); ejecuta `migrate`.
- Pasar una instancia no prepara el alias del que vino: pasa `using=instance._state.db`.
- `using=None` prepara el alias que el router elige para ContentType, que es también el alias que lee un join
  a través de una relación genérica (`Book.objects.filter(comments__body=...)`) mientras Django construye
  el SQL; con la caché vacía, ese join lanza `CompileOnlyConnectionError`.
- La caché es global al proceso y Django la vacía en `ContentType.objects.clear_cache()`
  (`flush`, `TransactionTestCase`, `remove_stale_contenttypes`): vuelve a prepararla después.
- Necesita `django.contrib.contenttypes` en `INSTALLED_APPS` (`ImproperlyConfigured` en caso contrario);
  `import asyncopation` nunca lo importa.

## Advertencias de obsolescencia de Django

Algunas señalan un archivo de Asyncopation en lugar de tu línea: `select_related()` sin argumentos, un `%` en un
alias de columna, `exact=None` en un JSONField y una sobrescritura de `from_db()` sin `fetch_mode`. (En las dos primeras, si la llamada
obsoleta la hace un método propio de QuerySet o de manager, se informa correctamente). Con las advertencias activadas
(`-W default`, `python -X dev`), una advertencia así se muestra por tanto una vez por proceso, o una vez por modelo en el caso de `from_db()`, y una
regla `filterwarnings` para tu módulo no coincide con ella. Filtra por mensaje o categoría, y ejecuta con `-W error`
para obtener un traceback que incluya tu línea. Es una limitación conocida
([ADR-0006](../adr/0006-public-api-attachment.md), decisión 2, #84).
