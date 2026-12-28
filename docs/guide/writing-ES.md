<!-- i18n: source=docs/guide/writing.md source-sha256=6e800ed0e4ad -->
# Escribir y eliminar datos

## Crear y guardar

```python
from asyncopation import aq, asave

book = await Book.aobjects.acreate(title="Dune", author=author)
book.title = "Dune Messiah"
await asave(book)  # book.save()
await asave(book, update_fields=["title"])
await Book.aobjects.abulk_create([Book(title="a", author=author), Book(title="b", author=author)])
await aq(author.books).acreate(title="c")  # agrega author=author, como author.books.create()

tag, created = await Tag.aobjects.aget_or_create(name="scifi")
book, created = await Book.aobjects.aupdate_or_create({"pages": 412}, title="Dune", author=author)
await Book.aobjects.filter(author=author).aupdate(price=F("price") * 2)  # el número de filas
await Book.aobjects.abulk_update(books, ["price"])
```

Son `save()`, `create()`, `bulk_create()`, `get_or_create()`, `update_or_create()`,
`update()` y `bulk_update()` de Django, con los mismos argumentos, resultados, sentencias, errores y señales `pre_save` / `post_save` ([ADR-0014](../adr/0014-async-writes.md)). `asave` es una función
porque Django ya define `obj.asave()`, que guarda en un hilo en la conexión propia de Django ([`AsyncModel`](#asyncmodel-los-nombres-de-django) lo reemplaza). Lo mismo ocurre con
`QuerySet.acreate()`, `aget_or_create()` y los demás: usa `aq(...)` o `aobjects`.

> **Advertencia.** Dentro de `async_atomic`, `obj.asave()`, `obj.adelete()`, `objects.acreate()` y `book.tags.aadd()` lanzan
> `TransactionEscapeError`: escribirían fuera de la transacción
> ([transacciones](transactions-ES.md#los-métodos-propios-de-django-no-forman-parte-del-bloque)).

## `AsyncModel`: los nombres de Django

```python
from asyncopation import AsyncModel


class Book(AsyncModel, models.Model):  # AsyncModel va primero
    title = models.CharField(max_length=200)


await book.asave()
await book.arefresh_from_db(fields=["title"])
await book.adelete()
```

El mixin reemplaza estos tres métodos por los de Asyncopation, con los argumentos de Django, de modo que usan su conexión y participan en
tu bloque `async_atomic`. No agrega ningún campo ni necesita una migración. Los managers quedan como están: usa `aobjects` o `aq()`
([ADR-0019](../adr/0019-async-model.md)).

- **Un modelo que sobrescribe `save()`, `delete()` o `refresh_from_db()`** necesita también la versión `async def`, en la misma clase o en
  una que derive de ella. Termínala con `super()`, no con `asave(self)`, que la llamaría de nuevo; no hace falta ningún decorador. Cada clase que sobrescribe uno necesita su propia
  versión, también las clases base. De lo contrario, y para un método que está desactivado
  (`delete = None`), el método lanza `NotImplementedError`, y `manage.py check` nombra el modelo
  (`asyncopation.W001`, `asyncopation.W002`).
- **Una clase base que no puedes cambiar** y que solo sobrescribe `save()`: haz su trabajo en tu `asave()` y decóralo con
  `@async_override`. Lo mismo funciona con `delete()` y `adelete()`.
- **Otro código que llama a `obj.asave()`** también cambia de conexión. Dentro del `transaction.atomic()` de Django, y por tanto en un `TestCase`, una escritura
  así no forma parte de esa transacción ([pruebas](testing-ES.md)).
- **La migración de un modelo nuevo** nombra `asyncopation.AsyncModel` como clase base. Edítala cuando elimines el paquete.

```python
class Article(AsyncModel, models.Model):
    def save(self, *args, **kwargs):
        self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    async def asave(self, *args, **kwargs):
        self.slug = slugify(self.title)
        await super().asave(*args, **kwargs)
```

## Recargar una instancia

```python
from asyncopation import arefresh_from_db

await arefresh_from_db(book)  # book.refresh_from_db()
await arefresh_from_db(book, fields=["price"])
await arefresh_from_db(book, from_queryset=Book.objects.select_for_update())  # en async_atomic
```

Como en Django, recarga todos los campos que no están diferidos y descarta las relaciones en caché. Un modelo que sobrescribe
`refresh_from_db()` o `arefresh_from_db()` se rechaza: llama a su propio método.

## Modelos que sobrescriben `save()`

Un modelo que sobrescribe `save()` se rechaza con `NotImplementedError`: ese método es síncrono,
y saltárselo haría perder lo que hace. Dale al modelo su equivalente asíncrono, y `asave(obj)`, `acreate()`,
`aget_or_create()` y `aupdate_or_create()` lo llamarán:

```python
from asyncopation import asave_base, async_override


class Article(models.Model):
    def save(self, *args, **kwargs):
        self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    @async_override
    async def asave(self, *args, **kwargs):
        self.slug = slugify(self.title)
        await asave_base(self, *args, **kwargs)  # no super().asave(): Django guarda en un hilo
```

`manage.py check` nombra los modelos con `aobjects` o `AsyncModel` que todavía lo necesitan (`asyncopation.W001`). Un `asave()` sin el decorador se rechaza, y también un `save()` definido en una subclase de la clase cuyo
`asave()` hereda. `AbstractBaseUser.save()` se admite tal como está. Una clase que sobrescribe un
paso interno (`save_base()`, `_do_update()`, el `_update()` de un manager base, ...) también se
rechaza. `delete()` funciona de la misma manera: decora un `async def adelete()` que llame a `adelete_base(self)`, y `adelete(obj)` lo llamará. Ambas funciones base equivalen a `super()`: cuando una clase situada detrás de la tuya también tiene un método
decorado, llaman a ese. Como en Django, `aupdate()`, `abulk_create()` y `abulk_update()` no llaman a ningún `save()` ni envían
señales.

## Clases QuerySet y manager con métodos propios

El mismo decorador marca la versión asíncrona de los métodos `create()`, `bulk_create()`, `update()`, `bulk_update()`,
`get_or_create()` o `update_or_create()` propios de un QuerySet o un manager, y la del `delete()` de un QuerySet
([ADR-0023](../adr/0023-declared-async-overrides.md)):

```python
from asyncopation import aq, async_override


class SoftDeleteQuerySet(models.QuerySet):
    def delete(self):
        return self.update(deleted_at=now())

    @async_override
    async def adelete(self):
        return await aq(self).aupdate(deleted_at=now())
```

`aq(qs).adelete()` la llama. También la llaman todas las escrituras que ejecutan el método internamente: `aclear()` de una relación genérica, `aget_or_create()` en el caso de `create()`, una eliminación que asigna
una clave foránea en el caso de `update()`. Como en Django, una cascada no llama al `delete()` de los QuerySets a los que llega.

- **`aq(self)`** es `self`, y **`aq_base(self)`** es `super()`: donde el método síncrono llama a `super().create(...)`, llama a `await aq_base(self).acreate(...)`. Continúa detrás de
  la clase en la que está escrita la llamada, con la siguiente clase que tenga una versión asíncrona, y con el comportamiento de Django cuando no queda ninguna. Una sobrescritura síncrona intermedia que no tiene versión asíncrona se rechaza con `NotImplementedError`, no se omite. `aq(self).adelete()` dentro de `adelete()` se llama a sí mismo sin fin, y `super().adelete()` termina en el de Django, en un hilo.
- En un manager, `aq_base(self)` continúa después con la clase QuerySet del manager, como hace `super().create()`.
- Eso se cumple en un método con cualquier nombre. Fuera de las clases, nombra la clase detrás de la cual hay que continuar: `await aq_base(qs, behind=SoftDeleteQuerySet).adelete()` elimina de verdad las filas, como hace `super(SoftDeleteQuerySet, qs).delete()`.
  Sin ese argumento, la llamada lanza `NotImplementedError`, porque se omitiría una versión. Lo mismo se cumple en un método bajo un decorador que lo oculta (uno sin `functools.wraps`, o `functools.partialmethod`). `asave_base()` y `adelete_base()` también aceptan `behind=`.
- Solo la escritura misma omite tu versión: `aq_base(self).filter(...)` vuelve a ser un `aq()` normal.
- Una sobrescritura sin versión se rechaza con `NotImplementedError` antes de que se escriba nada, y también una versión que está en una clase base de la clase que sobrescribe.
- Todo esto se cumple también para [los métodos que leen](reading-ES.md#clases-queryset-con-su-propio-count-o-get), como `count()` y `acount()`.

## Agregar a una relación

`aq()` de un manager relacionado tiene las formas asíncronas de `add()`, `remove()`, `clear()` y `set()` de Django
([ADR-0021](../adr/0021-related-manager-writes.md)):

```python
tags = aq(book.tags)
await tags.aadd(tag, 7)  # objetos o claves primarias
await tags.aremove(tag)
await tags.aset(Tag.objects.filter(name__startswith="sf"))  # un QuerySet se lee de forma asíncrona
await tags.aclear()
await tags.acreate(name="classic")  # crea la etiqueta y la agrega

# through_defaults: los demás campos del modelo through
await aq(person.clubs).aadd(club, through_defaults={"role": "member"})
await aq(author.books).aadd(book)  # clave foránea inversa: un UPDATE; bulk=False guarda cada libro
```

Ejecutan las sentencias de Django en las transacciones de Django, envían `m2m_changed` y funcionan dentro de `async_atomic`. Qué es diferente:

- `aremove()` y `aclear()` de una clave foránea inversa necesitan una clave que admita nulos, como en Django (`AttributeError`). En una relación genérica eliminan
  los objetos.
- **Los receptores de `m2m_changed` siempre se ejecutan dentro de una transacción**, también cuando no abriste ninguna. Un receptor síncrono que escribe con el ORM de Django lanza
  `TransactionEscapeError`, uno `async def` que hace consultas lanza `ConcurrentQueryError`, y la escritura se revierte.
- **`acreate()`, `aget_or_create()` y `aupdate_or_create()` a través de un manager muchos a muchos son dos transacciones**, como en Django: el objeto y después su relación. Una cancelación entre ambas deja el
  objeto sin su relación. Pon `async_atomic` alrededor de la llamada cuando eso importe.
- Los callables en `through_defaults` se ejecutan en el event loop: no deben hacer consultas.
- Se rechazan con `NotImplementedError`, a menos que tengan [una versión asíncrona](#clases-queryset-y-manager-con-métodos-propios): un modelo `through` cuyo
  manager por defecto sobrescribe `bulk_create()` o `delete()`, un modelo relacionado cuyo manager sobrescribe `update()` o `delete()`, y `bulk=False` para un modelo
  que `asave()` o `adelete()` rechaza.
- Las claves diferidas de los objetos que pasas se cargan en una sola consulta, y al router de escritura se le pregunta una vez por llamada.
- Con `bulk=False`, un receptor de guardado o de eliminación no puede cargar de forma diferida una relación de un objeto que leyó `aremove()` o `aclear()`: usa `afetch()`.

## Qué debes saber sobre las escrituras

- **Señales.** Dentro de tu propio bloque `async_atomic`, ningún receptor de `post_save` puede usar la
  transacción del bloque, así que el receptor habitual de "crear un perfil para un usuario nuevo" no funciona ahí. Uno
  síncrono se ejecuta en un hilo en la conexión propia de Django: una escritura lanza `TransactionEscapeError`, y una lectura no ve
  la fila sin confirmar. `aget_or_create()` y `aupdate_or_create()` abren por sí mismos un bloque así. Uno `async def` se ejecuta en una tarea propia, así que su consulta lanza
  `ConcurrentQueryError`. Haz ese trabajo después de `await asave(...)`, o en el `asave()` del modelo después de
  `asave_base()`. Fuera de un bloque, escribe el receptor como uno `async def` que use Asyncopation.
- **`Field.pre_save()` y `get_db_prep_save()` se ejecutan en el event loop**, mientras se construye la sentencia. Una
  consulta, una transacción o un `on_commit()` en la base de datos en la que se escribe lanza
  `CompileOnlyConnectionError` ahí. `pre_save()` escribe en su
  almacenamiento un archivo recién subido a un `FileField`, lo que bloquea el event loop: guarda antes el archivo en un hilo
  (`await asyncio.to_thread(obj.file.save, name, content, save=False)`).
- **Los validadores de contraseñas** se enteran de la contraseña nueva de un usuario (`password_changed()`) en el event loop, después de que
  se guarda la fila. Uno que consulta la base de datos lanza una excepción ahí.
- **Los campos diferidos** que lee el guardado se cargan con una consulta cada uno, cuando Django los cargaría.
- **Cancelación.** El servidor todavía puede confirmar el guardado cancelado de una fila, mientras que la instancia
  parece no guardada. Usa `async_atomic` cuando eso importe. Un guardado en varias tablas se revierte.
- **`aget_or_create()` es seguro frente a una creación concurrente solo con una restricción de unicidad** sobre lo que
  busca, como en Django: tras el `IntegrityError` de la tarea más lenta se hace una segunda lectura. Dentro de tu
  propio bloque `async_atomic` en una conexión configurada con `REPEATABLE READ` o un nivel más estricto (el valor por defecto de Django es
  `READ COMMITTED`), esa lectura puede no ver la fila de la otra tarea, y se lanza el `IntegrityError`.
- **`aupdate_or_create()`** bloquea la fila que encuentra hasta el final de su transacción, o de tu
  bloque `async_atomic`.
- Los objetos que devuelven estos métodos lanzan una excepción ante el acceso diferido, como los que carga `aq()`.

## Eliminar

```python
from asyncopation import adelete, aq

deleted, per_model = await aq(Book.objects.filter(published=False)).adelete()  # qs.delete()
await Book.aobjects.filter(pages__lt=10).adelete()
await adelete(book)  # book.delete()
await adelete(restaurant, keep_parents=True)  # conserva la fila de su modelo padre, Place
```

Ambos devuelven `(total, {"app.Model": count, ...})`, siguen todas las reglas `on_delete` de los modelos a los que llegan, envían `pre_delete` /
`post_delete` y restablecen las claves primarias, como en Django ([ADR-0013](../adr/0013-async-collector-and-adelete.md)). `QuerySet.adelete()` y
`Model.adelete()` del propio Django se siguen ejecutando en un hilo.

Como en un manager de Django, no hay un `adelete()` en `Book.aobjects` ni en `aq(Book.objects)` directamente: filtra primero, o llama a `.all()`.

**La eliminación es una sola transacción.** Primero se recopilan las filas relacionadas, lo que solo lee; después las filas se eliminan en
`async_atomic(savepoint=False)`, que se une a un bloque tuyo.

- Lo que impide la eliminación (`ProtectedError`, `RestrictedError`, algo que no se admite) se lanza antes de que se escriba nada.
  Si lo capturas, tu propio bloque sigue siendo utilizable.
- Cuando falla la eliminación misma (un error de la base de datos, una excepción en un receptor) y lo capturas dentro de tu propio bloque, el bloque
  lanza `TransactionManagementError` al final ([transacciones](transactions-ES.md#errores-y-cancelación)).

### Receptores de señales de una eliminación

- **Los receptores síncronos** se ejecutan en un hilo en la conexión propia de Django, fuera de la transacción de la eliminación. Una escritura ahí lanza
  `TransactionEscapeError`, y la eliminación falla y se revierte. Cuando el receptor deba escribir por su cuenta,
  [permítelo](transactions-ES.md#salir-del-bloque-a-propósito), en el receptor o alrededor de `adelete()`: lo que escribe
  entonces no se revierte, y puede quedar esperando los bloqueos de fila que retiene la eliminación (configura `lock_timeout` o
  `innodb_lock_wait_timeout`). Ahí, el `transaction.on_commit` de Django se ejecuta de inmediato.
- **Los receptores `async def`** no pueden consultar la base de datos de la eliminación a través de Asyncopation, ni llamar a `on_commit`:
  `ConcurrentQueryError`. En otra base de datos sí pueden, pero todos los receptores de una misma señal comparten un contexto, así que solo uno a la vez puede
  tener ahí un bloque `async_atomic` ([detalles](transactions-ES.md#corrutinas-que-comparten-un-contexto)).
- Las instancias que reciben lanzan una excepción ante el acceso diferido a una relación: usa `afetch()`. La instancia que pasas a `adelete(obj)` conserva su propio
  modo de carga.

### Tu propio código en una eliminación

**`on_delete=SET(function)`**, una función como valor por defecto de un campo `SET_DEFAULT` y tus propios handlers `on_delete` se llaman en el event loop. Uno que no
hace consultas funciona tal como está. Uno que las hace necesita una versión asíncrona, que se declara junto a él:

```python
from asyncopation import async_version_of


def get_sentinel_user():
    return User.objects.get_or_create(username="deleted")[0]


@async_version_of(get_sentinel_user)
async def aget_sentinel_user():
    user, _ = await User.aobjects.aget_or_create(username="deleted")
    return user


class Comment(models.Model):
    author = models.ForeignKey(User, on_delete=models.SET(get_sentinel_user))
```

El modelo y sus migraciones no cambian, y el `delete()` del propio Django sigue usando la función síncrona.
Sin la declaración, la consulta lanza `SynchronousOnlyOperation`, con una nota que nombra la función; en ese caso no se elimina nada.

Un handler recibe los argumentos de Django, y su versión asíncrona recibe los mismos:

```python
def protect_published(collector, field, sub_objs, using):
    handler = models.PROTECT if any(post.published for post in sub_objs) else models.CASCADE
    handler(collector, field, sub_objs, using)
```

- `sub_objs` ya está cargado. Desde tu handler puedes llamar a los del propio Django.
- `collector` solo toma nota: `collect()`, `add_field_update()`, `add_restricted_objects()` y `add_dependency()` se llevan a cabo después de tu handler. Por eso este no puede
  capturar un `ProtectedError` que provoquen, ni leer `collector.data` después de llamar a uno de ellos. Todo lo demás del collector de Django lanza `NotImplementedError`.
- Lo que escribe una versión asíncrona (el usuario centinela) permanece cuando la eliminación falla después, como en Django. Abre `async_atomic` alrededor de la eliminación para deshacer ambas cosas.
- No captures `Exception` alrededor de la consulta de una función síncrona: eso oculta que falta la declaración.

### Qué se rechaza

Se lanza `NotImplementedError`, antes de que se escriba nada, con:

- **un modelo que sobrescribe `delete()`, o una clase QuerySet que sobrescribe `delete()` (un borrado lógico)**, sin
  [una versión asíncrona](#clases-queryset-y-manager-con-métodos-propios). Omitir la sobrescritura eliminaría las filas definitivamente;
- un modelo relacionado cuyo QuerySet del manager base sobrescribe `update()` sin una versión asíncrona, cuando la eliminación asigna su clave foránea;
- una clase QuerySet que sobrescribe `_raw_delete()`, también la de un modelo relacionado cuyas filas se eliminarían sin cargarlas;
- una función de `SET()`, un valor por defecto o un handler que ya es un `async def`: Django nunca le haría `await`. Usa `@async_version_of`;
- una relación genérica de terceros con su propio `bulk_related_objects()`.

### Diferencias con Django

- `prefetch_related()`, `.defer()` y `.only()` en el QuerySet que se elimina se ignoran. Django ejecuta las consultas de prefetch y
  las descarta.
- Los padres de un hijo multitabla que no estaban cargados se leen por lotes desde la base de datos de la eliminación. Django lee
  cada uno desde la que indica el router de lectura.
- Una instancia en el modo `FETCH_RAISE` de Django se puede eliminar; su `obj.delete()` puede lanzar `FieldFetchBlocked`.
- Un modelo relacionado que lee campos mientras se construye una instancia (un receptor de `post_init`, una sobrescritura de `__init__` o de `from_db`) se carga
  completo, y también los objetos de un `ProtectedError` o un `RestrictedError`: leerlos no ejecuta ninguna consulta.
- Si falta una fila de `ContentType`, se lanza `ContentType.DoesNotExist` antes de que se elimine nada. Django la crea.
