<!-- i18n: source=docs/guide/relations.md source-sha256=44b1a394eb56 -->
# Cargar relaciones: `afetch()`

Leer una relación o un campo diferido que `aq()` / `aobjects` no cargó lanza
`FieldFetchBlocked`. Cárgalo con `afetch()`; después funciona el acceso normal al atributo
([ADR-0010](../adr/0010-async-fetch-modes-afetch.md)):

```python
from asyncopation import AFETCH_ONE, AsyncFetch, AsyncObjects, afetch


class Book(models.Model):
    aobjects = AsyncObjects()
    afetch = AsyncFetch()  # opcional: `await book.afetch("author")`
    author = models.ForeignKey(Author, on_delete=models.CASCADE)


books = await Book.aobjects.filter(published=True).alist()
author = await afetch(books[0], "author")  # autores de todos los libros de `books`: una consulta
books[1].author  # ya está cargado: sin consulta ni error
profile = await afetch(author, "profile", mode=AFETCH_ONE)  # solo este autor
AsyncFetch.attach(User)  # `await user.afetch(...)` en un modelo que no puedes editar

books = await Book.aobjects.only("id").alist()
title = await afetch(books[0], "title")  # el título de todos los libros: una consulta
author = await afetch(books[0], "author")  # carga primero el `author_id` diferido: dos consultas
```

## Una sola consulta para todas

`await afetch(instance, name)` devuelve, o lanza, lo mismo que `instance.<name>` en los modos de carga (fetch modes) de Django:

| `mode` | El de Django | |
|---|---|---|
| `AFETCH_PEERS` (por defecto) | `FETCH_PEERS` | carga la relación de todos los *pares* a los que les falta, en una sola consulta |
| `AFETCH_ONE` | `FETCH_ONE` | la carga solo para esta instancia |

Los **pares** (peers) son las instancias que cargó una misma consulta y que siguen vivas: las de un `alist()`, las de un nivel de
`select_related`, las de un `afetch()` anterior, o las que el ORM síncrono cargó en `FETCH_PEERS`. Una
instancia sin pares (el resultado de un `aget()`, una deserializada con pickle, un padre MTI construido a partir de su hijo) carga la suya.

Lo que carga `afetch()` también lanza una excepción ante el acceso diferido, y a su vez forma un grupo de pares, así que el siguiente `afetch()` sobre esos objetos también
hace una sola consulta.

## Qué carga

| `name` | Consultas |
|---|---|
| una clave foránea o una relación uno a uno, esta última en ambos sentidos | una |
| un `GenericForeignKey` | una por cada content type presente entre los pares, y una por cada fila de `ContentType` que no esté en la caché de Django |
| un campo diferido, por name o attname (`"title"`, `"author_id"`) | una |
| una relación cuya columna de clave está diferida | dos: la clave y después la relación |
| cualquier cosa ya cargada o asignada | ninguna |

Las claves foráneas inversas, las relaciones muchos a muchos y `GenericRelation` lanzan `TypeError`: evalúa `aq(instance.<name>)` en su lugar.

## Cuando la fila ya no existe

Como en Django:

- **Una clave foránea:** si la instancia no tiene pares, `DoesNotExist`. Con pares, la relación se guarda en caché como None: esa
  lectura y las siguientes lanzan `RelatedObjectDoesNotExist`, o dan None si la clave foránea admite nulos.
- **Una clave foránea genérica:** None, nunca `DoesNotExist`. Si falta la fila de `ContentType`, se lanza `ContentType.DoesNotExist`; no
  se crea.
- **Un campo diferido:** `DoesNotExist`. Un par cuya fila ya no existe sigue diferido.
- **Una instancia sin guardar** lanza el `AttributeError` de Django para un campo diferido.

## Detalles

- **Recargar solo una clave** descarta una relación en caché que le pertenece, como hace `refresh_from_db(fields=[...])`
  de Django: el autor en caché de un libro cuyo `author_id` se recarga.
- **`ContentType.objects.clear_cache()`** hace que la siguiente lectura de una clave foránea genérica ya cargada consulte de nuevo, lo que
  lanza `SynchronousOnlyOperation` en una corrutina: llama otra vez a `afetch()`.
- **Otras tareas.** Una relación que otra tarea guarda en caché, o un valor de campo que escribe, mientras se ejecuta la consulta se conserva y se devuelve.
  Si mientras tanto cambia la clave de la instancia, `afetch()` se ejecuta de nuevo para la clave nueva. (Un campo recargado para una sola
  instancia actualiza las cachés de relaciones que dependen de él, como en Django; las reglas exactas están en ADR-0010,
  decisión 2).
- **Un `afetch()` cancelado** deja las relaciones y los campos como estaban. Una columna de clave que ya había cargado sigue cargada.
- **Tu propio código en el modelo.** No se llama a una sobrescritura de `refresh_from_db()`. Una sobrescritura de `from_db()` que lee otro
  campo diferido después de `super().from_db()` recibe `FieldFetchBlocked`; `__init__` o un handler de `post_init` que
  lo haga recibe `SynchronousOnlyOperation`, como con [`aq()`](reading-ES.md).

## Qué no se admite

Estos casos lanzan `NotImplementedError`:

- un modelo relacionado cuyo manager base selecciona las filas para actualizarlas (select for update), cuando una consulta tendría que cargarlo, y un campo diferido de un modelo así;
- una subclase de los descriptores de relación de Django que sobrescribe `get_object`, `fetch_one`, `fetch_many` o
  `get_prefetch_querysets`. Cualquier otra subclase funciona como su clase base, sin su propio `__get__`;
- una subclase de `DeferredAttribute` que sobrescribe `fetch_one`, `fetch_many` o `_check_parent_chain`. Una que sobrescribe
  `__get__` o `__set__`, como hace `FileDescriptor`, se usa tal cual;
- una clave diferida que se lee a través de una clase de descriptor propia;
- un `ImageField` diferido con `width_field` / `height_field`: su handler lee las dimensiones de forma síncrona.
