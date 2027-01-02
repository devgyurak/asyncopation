<!-- i18n: source=docs/guide/api-frameworks.md source-sha256=edcb1c6671ad -->
# Frameworks de API

Las vistas asíncronas de [django-modern-rest](https://django-modern-rest.readthedocs.io), [django-ninja](https://django-ninja.dev),
[django-bolt](https://bolt.farhana.li) y [adrf](https://github.com/em1208/adrf) (Django REST framework asíncrono) hacen `await` de tu código en el event loop, así que `aobjects` y `aq()` funcionan en ellas como en cualquier
vista asíncrona. Lo que los frameworks hacen por su cuenta (paginación, vistas genéricas, guardar un serializador) usa el ORM de Django, en un hilo, o falla con un
QuerySet de `aq()`; para eso, esta página tiene pequeños adaptadores que puedes copiar.

Aquí se construye la misma API pequeña con cada uno: listar libros, leer uno y agregar uno con una clave de API. El código es el proyecto de
[`examples/api_frameworks`](../../examples/api_frameworks/README.md), probado con django-modern-rest 0.17, django-ninja 1.8, django-bolt 0.14.1 y adrf 0.1.14 (Django
REST framework 3.18) en PostgreSQL, MySQL, MariaDB y Oracle.

| | `await ....alist()` en tu vista | Sus funciones automáticas | Una solicitud de esta página pasa a un hilo |
|---|---|---|---|
| django-modern-rest | funciona | la paginación por cursor funciona con `aobjects` tal como está | nunca |
| django-ninja | funciona | `@paginate` con el adaptador de abajo | nunca |
| django-bolt | funciona | `@paginate` con el adaptador de abajo | nunca; bolt tiene su propio servidor |
| adrf | funciona | las vistas genéricas y los viewsets con el adaptador de abajo | 3 veces: el inicio de la vista con autenticación, permisos y throttles (los asíncronos vuelven al event loop), el renderizado y el cierre de la respuesta; hasta 2 más en un viewset |

Ninguna solicitud de esta página abre una conexión de Django; las pruebas lo comprueban. Los números corresponden a solicitudes exitosas con el handler ASGI de la
[puesta en marcha](setup-ES.md#configuración) y asgiref 3.13 o 3.14. Con una respuesta 4xx es una vez más, porque Django la registra en el log en un hilo.

## Qué comparten

`settings.py` y `asgi.py` son los de la [puesta en marcha](setup-ES.md#configuración), con `"dmr"` (django-modern-rest) y `"rest_framework"` (para adrf) en `INSTALLED_APPS`; [django-bolt](#django-bolt) no tiene `asgi.py`. Los
modelos tienen `aobjects`:

```python
from django.conf import settings
from django.db import models

from asyncopation import AsyncObjects


class Author(models.Model):
    name = models.CharField(max_length=100, unique=True)

    objects = models.Manager()
    aobjects = AsyncObjects()


class Book(models.Model):
    title = models.CharField(max_length=200)
    author = models.ForeignKey(Author, on_delete=models.CASCADE)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)

    objects = models.Manager()
    aobjects = AsyncObjects()


class ApiKey(models.Model):
    digest = models.CharField(max_length=64, unique=True)  # SHA-256 de la clave, nunca la clave
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)

    objects = models.Manager()
    aobjects = AsyncObjects()
```

El código que necesita una transacción, o al que llaman todos los frameworks, son funciones asíncronas normales (`services.py`):

```python
from hashlib import sha256

from asyncopation import async_atomic
from library.models import ApiKey, Author, Book


async def user_of(key):
    """The active user an API key belongs to, or None."""
    keys = ApiKey.aobjects.select_related("user").filter(user__is_active=True)
    found = await keys.filter(digest=sha256(key.encode()).hexdigest()).afirst()
    return found and found.user


async def add_book(title, author, user):
    async with async_atomic():  # ambas filas o ninguna
        author, _ = await Author.aobjects.aget_or_create(name=author)
        return await Book.aobjects.acreate(title=title, author=author, added_by=user)
```

Cuatro reglas se cumplen para todos:

- **Carga lo que lee la respuesta.** Un esquema o un serializador lee atributos como `book.author.name`. Sin `select_related("author")`, eso
  lanza `FieldFetchBlocked` en lugar de hacer una consulta por libro ([django-bolt](#django-bolt) tiene excepciones). Lo mismo vale para lo que un permiso lee del objeto. django-ninja lo muestra dentro de un `ValidationError` de pydantic: busca
  `FieldFetchBlocked` en su texto.
- **Devuelve filas, no un QuerySet**, a menos que un adaptador lo acepte: termina con `await ....alist()`.
- **`aget_object_or_404(Book.aobjects, pk=...)`**, no `aget_object_or_404(Book, pk=...)`: el segundo consulta a través del ORM de Django, en un hilo.
- **Las funciones de un framework que consultan por su cuenta usan el ORM de Django**, en la conexión de Django. Nada en la respuesta lo muestra; dentro de
  `async_atomic`, una escritura de ese tipo lanza `TransactionEscapeError`. Cada sección nombra las habituales.

## django-modern-rest

```python
from http import HTTPStatus

import pydantic
from django.urls import path
from dmr import APIError, Body, Controller, Path, Query, ResponseSpec, modify
from dmr.openapi.objects import SecurityScheme
from dmr.pagination import CursorPaginator
from dmr.pagination.cursor import InvalidCursorError
from dmr.plugins.pydantic import PydanticSerializer
from dmr.routing import Router
from dmr.security import AsyncAuth

from library.models import Book
from library.services import add_book, user_of


class ApiKeyAuth(AsyncAuth):
    www_authenticate_challenge = "Bearer"

    async def __call__(self, endpoint, controller):
        scheme, _, key = controller.request.headers.get("Authorization", "").partition(" ")
        user = await user_of(key) if scheme.lower() == "bearer" else None
        if user is None:
            return None  # responde 401
        controller.request.user = user
        return self

    def security_schemes(self, metadata, controller_cls):
        return {"api_key": SecurityScheme(type="http", scheme="bearer")}

    def security_requirements(self, metadata, controller_cls):
        return [{"api_key": []}]


class BookIn(pydantic.BaseModel):
    title: str
    author: str


class BookOut(pydantic.BaseModel):
    id: int
    title: str
    author: str

    @classmethod
    def of(cls, book):
        return cls(id=book.pk, title=book.title, author=book.author.name)


class BookPath(pydantic.BaseModel):
    book_id: int


class BooksController(Controller[PydanticSerializer]):
    async def get(self) -> list[BookOut]:
        books = Book.aobjects.select_related("author").order_by("-id")[:20]
        return [BookOut.of(book) async for book in books]

    @modify(auth=[ApiKeyAuth()])
    async def post(self, parsed_body: Body[BookIn]) -> BookOut:
        book = await add_book(parsed_body.title, parsed_body.author, self.request.user)
        return BookOut.of(book)


class PageQuery(pydantic.BaseModel):
    cursor: str | None = None


class BookPage(pydantic.BaseModel):
    items: list[BookOut]
    next_cursor: str | None


class BookPageController(Controller[PydanticSerializer]):
    responses = [ResponseSpec(Controller.error_model, status_code=HTTPStatus.BAD_REQUEST)]

    async def get(self, parsed_query: Query[PageQuery]) -> BookPage:
        books = Book.aobjects.select_related("author").order_by("-id")
        try:
            page = await CursorPaginator(books, per_page=20).apage(parsed_query.cursor)
        except (InvalidCursorError, ValueError):
            error = self.format_error("Invalid cursor")
            raise APIError(error, status_code=HTTPStatus.BAD_REQUEST) from None
        items = [BookOut.of(book) for book in page.objects_list]
        return BookPage(items=items, next_cursor=page.next_cursor)


class BookController(Controller[PydanticSerializer]):
    responses = [ResponseSpec(Controller.error_model, status_code=HTTPStatus.NOT_FOUND)]

    async def get(self, parsed_path: Path[BookPath]) -> BookOut:
        books = Book.aobjects.select_related("author")
        book = await books.filter(pk=parsed_path.book_id).afirst()
        if book is None:
            raise APIError(self.format_error("No such book"), status_code=HTTPStatus.NOT_FOUND)
        return BookOut.of(book)


router = Router(
    "modern/",
    [
        path("books", BooksController.as_view()),
        path("books/page", BookPageController.as_view()),
        path("books/<int:book_id>", BookController.as_view()),
    ],
)
```

- Su código para pydantic necesita el extra: `django-modern-rest[pydantic]`.
- `CursorPaginator` no necesita adaptador: pásale un QuerySet de `aobjects` o `aq()`. Con uno de `Book.objects` consulta en un hilo.
- Su autenticación con JWT y con tokens lee el usuario con el ORM de Django. En una subclase de la autenticación JWT asíncrona, sobrescribe `get_user()`, y también `check_auth()` cuando uses
  la lista de bloqueo.

## django-ninja

El adaptador (`ninja_adapter.py`) reemplaza la paginación por defecto, que falla con un QuerySet de `aq()` y consulta los de Django en un hilo:

```python
from ninja.pagination import LimitOffsetPagination

from asyncopation import aq


class NativePagination(LimitOffsetPagination):
    """`@paginate(NativePagination)`: for `aobjects`, `aq()` and Django's own QuerySets."""

    async def apaginate_queryset(self, queryset, pagination, request, **params):
        queryset, start = aq(queryset), pagination.offset
        end = start + min(pagination.limit, self.max_limit)
        # Una tras otra, no con gather(): una transacción tiene una sola conexión.
        count = await queryset.acount()
        rows = await queryset[start:end].alist() if start < count else []
        return {self.items_attribute: rows, "count": count}
```

La API:

```python
from django.shortcuts import aget_object_or_404
from ninja import Field, NinjaAPI, Schema, Status
from ninja.pagination import paginate
from ninja.security import HttpBearer

from library.models import Book
from library.ninja_adapter import NativePagination
from library.services import add_book, user_of

api = NinjaAPI(title="Library")


class ApiKeyAuth(HttpBearer):
    async def authenticate(self, request, token):
        return await user_of(token)  # pasa a ser request.auth; None responde 401


class BookIn(Schema):
    title: str
    author: str


class BookOut(Schema):
    id: int
    title: str
    author: str = Field(alias="author.name")  # lo carga select_related()


@api.get("/books", response=list[BookOut])
async def list_books(request):
    return await Book.aobjects.select_related("author").order_by("-id")[:20].alist()


@api.get("/books/page", response=list[BookOut])
@paginate(NativePagination, max_limit=100)
async def page_of_books(request):  # ?limit=20&offset=40
    return Book.aobjects.select_related("author").order_by("-id")


@api.get("/books/{book_id}", response=BookOut)
async def get_book(request, book_id: int):
    return await aget_object_or_404(Book.aobjects.select_related("author"), pk=book_id)


@api.post("/books", response={201: BookOut}, auth=ApiKeyAuth())
async def create_book(request, data: BookIn):
    return Status(201, await add_book(data.title, data.author, request.auth))
```

- La autenticación debe ser un `async def`; ninja ejecuta una síncrona en un hilo. Los throttles los ejecuta en el event loop, también los que consultan la caché.

## django-bolt

Bolt sirve su API con un servidor propio en Rust (`python -m django runbolt`), no a través de ASGI. Su configuración (`bolt_settings.py`) es la de arriba con `"django_bolt"` en
`INSTALLED_APPS` y `BOLT_API = ["library.bolt_api:api"]`; está en un módulo propio, porque la app también cambia qué hilos usa `sync_to_async()` fuera de una solicitud, incluso en el servidor ASGI. El adaptador (`bolt_adapter.py`) es para la paginación, que falla con un QuerySet de `aq()` y consulta los de Django en un hilo:

```python
from django_bolt.pagination import LimitOffsetPagination

from asyncopation import aq


class NativePagination(LimitOffsetPagination):
    """`@paginate(NativePagination)`: for QuerySets of `aobjects`, `aq()` and Django."""

    page_size = 20
    max_page_size = 100

    async def paginate_queryset(self, queryset, request, **params):
        return await super().paginate_queryset(aq(queryset).all(), request, **params)

    # Los dos siguientes son métodos privados de django-bolt 0.14.1.
    async def _get_queryset_count(self, queryset):
        return await queryset.acount()

    async def _evaluate_queryset_slice(self, queryset):
        prepare = getattr(self.serializer_class, "_prepare_queryset", None)
        if prepare is not None:  # un Serializer de bolt: carga lo que lee, o bolt lo hace por fila
            queryset = prepare(queryset)
        return await queryset.alist()
```

La API:

```python
import msgspec
from django_bolt import BoltAPI, Depends, Request
from django_bolt.exceptions import NotFound, Unauthorized
from django_bolt.pagination import paginate

from library.bolt_adapter import NativePagination
from library.models import Book
from library.services import add_book, user_of

api = BoltAPI(prefix="/bolt")


async def current_user(request: Request):
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    user = await user_of(key) if scheme.lower() == "bearer" else None
    if user is None:
        raise Unauthorized(detail="Unknown API key", headers={"WWW-Authenticate": "Bearer"})
    return user


class BookIn(msgspec.Struct):
    title: str
    author: str


class BookOut(msgspec.Struct):
    id: int
    title: str
    author: str

    @classmethod
    def of(cls, book):
        return cls(id=book.pk, title=book.title, author=book.author.name)


class AuthorRow(msgspec.Struct):
    name: str


class BookRow(msgspec.Struct):  # se lee de los atributos del modelo
    id: int
    title: str
    author: AuthorRow


@api.get("/books")
async def list_books() -> list[BookOut]:
    books = Book.aobjects.select_related("author").order_by("-id")[:20]
    return [BookOut.of(book) async for book in books]


@api.get("/books/page")
@paginate(NativePagination)
async def page_of_books() -> list[BookRow]:  # ?limit=20&offset=40
    return Book.aobjects.select_related("author").order_by("-id")


@api.get("/books/{book_id}")
async def get_book(book_id: int) -> BookOut:
    book = await Book.aobjects.select_related("author").filter(pk=book_id).afirst()
    if book is None:
        raise NotFound(detail="No such book")
    return BookOut.of(book)


@api.post("/books", status_code=201)
async def create_book(user=Depends(current_user), *, data: BookIn) -> BookOut:  # primero la clave
    return BookOut.of(await add_book(data.title, data.author, user))
```

- **Cada hilo worker tiene un event loop y, por tanto, un pool propio**: cuenta `max_size` × `--workers` × `--processes` conexiones. El pool se abre con la primera
  consulta del worker, lo que Asyncopation registra como una advertencia. `asyncopation.setup()` en el `lifespan` de bolt no ayuda: se ejecuta en otro event loop. Bolt tampoco tiene un hook para cerrar
  los pools; al final del proceso, después de sus últimas solicitudes, sus conexiones terminan con él.
- **Usa `--processes` para aprovechar más CPU.** Con el GIL, más `--workers` no calculan al mismo tiempo. Python free-threaded sí puede, y ahí bolt
  inicia por defecto un worker por CPU. Eso ayuda a las vistas que calculan mucho en Python. Pero un QuerySet que construye una vista hace que todos los workers se esperen entre sí: usa solo [consultas declaradas](reading-ES.md#consultas-que-se-ejecutan-a-menudo-declare), o
  `--workers 1` y más procesos ([mediciones](../free-threading.md)).
- **Construye tú mismo la respuesta, como hace `BookOut.of()`, o carga todas las relaciones.** Cuando un tipo de respuesta es un `Serializer` de bolt o un `Struct` con otro anidado, bolt carga
  una relación que falta con el ORM de Django en un hilo, y en el caso de un `Serializer`, una vez por fila. La respuesta no lo muestra. El adaptador de paginación carga lo que lee un `Serializer`
  (como en el propio bolt, no junto con `only()`, `defer()` o `union()`); para un `Struct` anidado lanza `FieldFetchBlocked`.
- `APIKeyAuthentication` acepta un conjunto fijo de claves, así que el ejemplo tiene una dependencia que consulta la base de datos. `JWTAuthentication` comprueba el token sin una consulta, pero
  `request.user` y `await request.auser()` leen el usuario con el ORM de Django; para `auser()`, sobrescribe `get_user()` en una subclase. No consulta el [backend de autenticación](authentication-ES.md).

## adrf

El adaptador (`adrf_adapter.py`) tiene un mixin para las vistas genéricas y los viewsets, su paginación y un `ModelSerializer` que guarda con Asyncopation:

```python
from adrf.serializers import ModelSerializer
from rest_framework import serializers
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.response import Response

from asyncopation import adelete, aq, asave


class NativePagination(LimitOffsetPagination):
    default_limit = 20
    max_limit = 100

    async def paginate_queryset(self, queryset, request, view=None):
        queryset = aq(queryset)
        self.request = request
        self.limit, self.offset = self.get_limit(request), self.get_offset(request)
        self.count = await queryset.acount()
        if self.offset >= self.count:
            return []
        return await queryset[self.offset : self.offset + self.limit].alist()

    async def get_paginated_response(self, data):
        return super().get_paginated_response(data)


class NativeQueries:
    """Goes before a generic view or viewset of adrf: `class Books(NativeQueries, ModelViewSet)`."""

    pagination_class = NativePagination  # o None

    async def afilter_queryset(self, queryset):  # los filter backends aún usan QuerySets de Django
        # all(): la vista puede tener un QuerySet de aobjects, que conservaría sus primeras filas.
        return aq(await super().afilter_queryset(queryset)).all()

    async def apaginate_queryset(self, queryset):
        if self.paginator is None:
            return await queryset.alist()
        return await super().apaginate_queryset(queryset)

    async def get_apaginated_response(self, data):
        if self.paginator is None:
            return Response(data)
        return await super().get_apaginated_response(data)

    async def perform_adestroy(self, instance):
        await adelete(instance)


class NativeModelSerializer(ModelSerializer):
    """Saves with Asyncopation. Fields with many related objects are not supported."""

    def get_fields(self):
        fields = super().get_fields()
        for name, field in fields.items():
            if isinstance(field, (serializers.ManyRelatedField, serializers.ListSerializer)):
                raise NotImplementedError(f"{name}: many related objects")  # antes de escribir nada
        return fields

    async def acreate(self, validated_data):
        return await aq(self.Meta.model._default_manager).acreate(**validated_data)

    async def aupdate(self, instance, validated_data):
        for name, value in validated_data.items():
            setattr(instance, name, value)
        await asave(instance)
        return instance

    async def ato_representation(self, instance):
        if any(hasattr(field, "ato_representation") for field in self._readable_fields):
            return await super().ato_representation(instance)  # campos asíncronos de adrf
        return self.to_representation(instance)  # la fila está cargada: sin un hilo por campo
```

La API, con vistas escritas a mano para los libros y un viewset para los autores:

```python
from adrf.routers import SimpleRouter
from adrf.views import APIView
from adrf.viewsets import ModelViewSet
from django.db import IntegrityError
from django.shortcuts import aget_object_or_404
from django.urls import path
from rest_framework import exceptions, serializers
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.permissions import IsAuthenticatedOrReadOnly
from rest_framework.response import Response

from asyncopation import async_atomic
from library.adrf_adapter import NativeModelSerializer, NativeQueries
from library.models import Author, Book
from library.services import add_book, user_of


class ApiKeyAuthentication(BaseAuthentication):
    async def authenticate(self, request):
        scheme, _, key = get_authorization_header(request).decode("latin-1").partition(" ")
        if scheme.lower() != "bearer":
            return None
        user = await user_of(key)
        if user is None:
            raise exceptions.AuthenticationFailed("Unknown API key")
        return user, None  # request.user, request.auth

    def authenticate_header(self, request):
        return "Bearer"


class BookSerializer(serializers.Serializer):  # el del propio REST framework
    id = serializers.IntegerField(read_only=True)
    title = serializers.CharField(max_length=200)
    author = serializers.CharField(max_length=100, source="author.name")


class BooksView(APIView):
    authentication_classes = [ApiKeyAuthentication]
    permission_classes = [IsAuthenticatedOrReadOnly]

    async def get(self, request):
        books = await Book.aobjects.select_related("author").order_by("-id")[:20].alist()
        return Response(BookSerializer(books, many=True).data)

    async def post(self, request):
        serializer = BookSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        book = await add_book(data["title"], data["author"]["name"], request.user)
        return Response(BookSerializer(book).data, status=201)


class BookView(APIView):
    async def get(self, request, book_id):
        book = await aget_object_or_404(Book.aobjects.select_related("author"), pk=book_id)
        return Response(BookSerializer(book).data)


class AuthorSerializer(NativeModelSerializer):
    class Meta:
        model = Author
        fields = ["id", "name"]
        extra_kwargs = {"name": {"validators": []}}  # su comprobación consultaría en un hilo

    async def asave(self, **kwargs):  # con many=True, adrf llama a acreate() en su lugar
        try:
            async with async_atomic():
                return await super().asave(**kwargs)
        except IntegrityError:
            raise serializers.ValidationError({"name": ["This name is taken."]}) from None


class AuthorViewSet(NativeQueries, ModelViewSet):
    authentication_classes = [ApiKeyAuthentication]
    permission_classes = [IsAuthenticatedOrReadOnly]
    queryset = Author.objects.order_by("name")
    serializer_class = AuthorSerializer


router = SimpleRouter(trailing_slash=False)
router.register("authors", AuthorViewSet)

urlpatterns = [
    *router.urls,
    path("books", BooksView.as_view()),
    path("books/<int:book_id>", BookView.as_view()),
]
```

- **En una vista propia, usa los serializadores de REST framework.** Las filas están cargadas, así que `.data` no hace ninguna consulta. `adata` de los serializadores de adrf da
  el mismo resultado, pero pasa a un hilo dos veces por cada campo de cada fila.
- **`NativeModelSerializer` rechaza los campos con muchos objetos relacionados** (campos muchos a muchos, listas anidadas) con un `NotImplementedError`, antes de que se
  escriba nada. Escribe tú mismo esa vista: guarda con `acreate()` y `aset()`, y vuelve a cargar la relación antes de que el serializador la lea.
- **El adaptador no cubre las comprobaciones que hacen consultas.** Un `UniqueValidator`, que un `ModelSerializer` agrega para cada campo único, y un campo para un objeto
  relacionado consultan en `is_valid()`: en la conexión de Django en una vista genérica, y con un `SynchronousOnlyOperation` en una vista propia. Quita el validador y maneja el
  `IntegrityError` de la inserción, como hace `AuthorSerializer`; de todos modos lo necesitas para las solicitudes concurrentes.
- Las clases de autenticación por defecto de REST framework, session y basic, leen el usuario con código síncrono y el ORM de Django, sea cual sea el [backend de autenticación](authentication-ES.md). El ejemplo las desactiva en
  `REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]`.
