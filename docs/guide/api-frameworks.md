# API frameworks

The async views of [django-modern-rest](https://django-modern-rest.readthedocs.io), [django-ninja](https://django-ninja.dev),
[django-bolt](https://bolt.farhana.li) and [adrf](https://github.com/em1208/adrf) (async Django REST framework) await your code on the event loop, so `aobjects` and `aq()` work in them as in any
async view. What the frameworks do on their own (pagination, generic views, saving a serializer) uses Django's ORM, in a thread, or fails with an
`aq()` QuerySet; for that this page has small adapters to copy.

It builds the same small API with each: list books, read one, and add one with an API key. The code is the project in
[`examples/api_frameworks`](../../examples/api_frameworks/README.md), tested with django-modern-rest 0.17, django-ninja 1.8, django-bolt 0.14.1 and adrf 0.1.14 (Django
REST framework 3.18) on PostgreSQL, MySQL, MariaDB and Oracle.

| | `await ....alist()` in your view | Its automatic features | A request of this page goes to a thread |
|---|---|---|---|
| django-modern-rest | works | the cursor pagination works with `aobjects` as it is | never |
| django-ninja | works | `@paginate` with the adapter below | never |
| django-bolt | works | `@paginate` with the adapter below | never; bolt has a server of its own |
| adrf | works | generic views and viewsets with the adapter below | 3 times: the start of the view with authentication, permissions and throttles (async ones come back to the loop), the rendering, closing the response; up to 2 more in a viewset |

No request of this page opens a connection of Django's; the tests check that. The numbers are for successful requests with the ASGI handler of the
[setup](setup.md#configure) and asgiref 3.13 or 3.14. For a 4xx response it is one time more, because Django logs it in a thread.

## What they share

`settings.py` and `asgi.py` are those of the [setup](setup.md#configure), with `"dmr"` (django-modern-rest) and `"rest_framework"` (for adrf) in `INSTALLED_APPS`; [django-bolt](#django-bolt) has no `asgi.py`. The
models have `aobjects`:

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
    digest = models.CharField(max_length=64, unique=True)  # SHA-256 of the key, never the key
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)

    objects = models.Manager()
    aobjects = AsyncObjects()
```

The code that needs a transaction, or that every framework calls, is plain async functions (`services.py`):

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
    async with async_atomic():  # both rows or none
        author, _ = await Author.aobjects.aget_or_create(name=author)
        return await Book.aobjects.acreate(title=title, author=author, added_by=user)
```

Four rules hold for all of them:

- **Load what the response reads.** A schema or serializer reads attributes such as `book.author.name`. Without `select_related("author")` that
  raises `FieldFetchBlocked` instead of querying once per book ([django-bolt](#django-bolt) has exceptions). The same goes for what a permission reads from the object. django-ninja shows it inside a pydantic `ValidationError`: look for
  `FieldFetchBlocked` in its text.
- **Return rows, not a QuerySet**, unless an adapter takes it: end with `await ....alist()`.
- **`aget_object_or_404(Book.aobjects, pk=...)`**, not `aget_object_or_404(Book, pk=...)`: the second one queries through Django's ORM, in a thread.
- **Features of a framework that query on their own use Django's ORM**, on Django's connection. Nothing in the response shows it; inside
  `async_atomic` a write of that kind raises `TransactionEscapeError`. Each section names the usual ones.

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
            return None  # answers 401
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

- Its code for pydantic needs the extra: `django-modern-rest[pydantic]`.
- `CursorPaginator` needs no adapter: give it a QuerySet of `aobjects` or `aq()`. With one of `Book.objects` it queries in a thread.
- Its JWT and token authentication read the user with Django's ORM. In a subclass of the async JWT authentication, override `get_user()`, and `check_auth()` when you use
  the blocklist.

## django-ninja

The adapter (`ninja_adapter.py`) replaces the default pagination, which fails with an `aq()` QuerySet and queries Django's in a thread:

```python
from ninja.pagination import LimitOffsetPagination

from asyncopation import aq


class NativePagination(LimitOffsetPagination):
    """`@paginate(NativePagination)`: for `aobjects`, `aq()` and Django's own QuerySets."""

    async def apaginate_queryset(self, queryset, pagination, request, **params):
        queryset, start = aq(queryset), pagination.offset
        end = start + min(pagination.limit, self.max_limit)
        # One after the other, not with gather(): a transaction has one connection.
        count = await queryset.acount()
        rows = await queryset[start:end].alist() if start < count else []
        return {self.items_attribute: rows, "count": count}
```

The API:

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
        return await user_of(token)  # becomes request.auth; None answers 401


class BookIn(Schema):
    title: str
    author: str


class BookOut(Schema):
    id: int
    title: str
    author: str = Field(alias="author.name")  # loaded by select_related()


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

- Authentication must be an `async def`; ninja runs a synchronous one in a thread. It runs throttles on the event loop, also those that ask the cache.

## django-bolt

Bolt serves its API with a Rust server of its own (`python -m django runbolt`), not through ASGI. Its settings (`bolt_settings.py`) are those above with `"django_bolt"` in
`INSTALLED_APPS` and `BOLT_API = ["library.bolt_api:api"]`; a module of their own, because the app also changes which threads `sync_to_async()` uses outside a request, in the ASGI server too. The adapter (`bolt_adapter.py`) is for the pagination, which fails with an `aq()` QuerySet and queries Django's in a thread:

```python
from django_bolt.pagination import LimitOffsetPagination

from asyncopation import aq


class NativePagination(LimitOffsetPagination):
    """`@paginate(NativePagination)`: for QuerySets of `aobjects`, `aq()` and Django."""

    page_size = 20
    max_page_size = 100

    async def paginate_queryset(self, queryset, request, **params):
        return await super().paginate_queryset(aq(queryset).all(), request, **params)

    # The next two are private methods of django-bolt 0.14.1.
    async def _get_queryset_count(self, queryset):
        return await queryset.acount()

    async def _evaluate_queryset_slice(self, queryset):
        prepare = getattr(self.serializer_class, "_prepare_queryset", None)
        if prepare is not None:  # a Serializer of bolt: load what it reads, or bolt does it per row
            queryset = prepare(queryset)
        return await queryset.alist()
```

The API:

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


class BookRow(msgspec.Struct):  # read from the model's attributes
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
async def create_book(user=Depends(current_user), *, data: BookIn) -> BookOut:  # the key first
    return BookOut.of(await add_book(data.title, data.author, user))
```

- **Every worker thread has an event loop and so a pool of its own**: count `max_size` × `--workers` × `--processes` connections. The pool opens with the first
  query of the worker, which Asyncopation logs as a warning. `asyncopation.setup()` in bolt's `lifespan` does not help: that runs in another event loop. Bolt has no hook to close
  the pools either; at the end of the process, after its last requests, their connections end with it.
- **Use `--processes` for more CPUs.** With the GIL, more `--workers` do not compute at the same time. Free-threaded Python can, and bolt
  starts a worker per CPU there by default. That helps views that compute a lot in Python. But a QuerySet that a view builds makes all workers wait for each other: use only [declared queries](reading.md#queries-that-run-often-declare), or
  `--workers 1` and more processes ([measurements](../free-threading.md)).
- **Build the response yourself, as `BookOut.of()` does, or load every relation.** When a response type is a `Serializer` of bolt or a `Struct` with a nested one, bolt loads
  a relation that is missing with Django's ORM in a thread, for a `Serializer` once per row. The response does not show it. The pagination adapter loads what a `Serializer`
  reads (as in bolt itself, not together with `only()`, `defer()` or `union()`); for a nested `Struct` it raises `FieldFetchBlocked`.
- `APIKeyAuthentication` takes a fixed set of keys, so the example has a dependency that asks the database. `JWTAuthentication` checks the token without a query, but
  `request.user` and `await request.auser()` read the user with Django's ORM; for `auser()`, override `get_user()` in a subclass. It does not ask the [authentication backend](authentication.md).

## adrf

The adapter (`adrf_adapter.py`) has a mixin for generic views and viewsets, their pagination, and a `ModelSerializer` that saves with Asyncopation:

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

    pagination_class = NativePagination  # or None

    async def afilter_queryset(self, queryset):  # the filter backends still get Django's QuerySet
        # all(): the view class may hold an aobjects QuerySet, which would keep its first rows.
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
                raise NotImplementedError(f"{name}: many related objects")  # before any write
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
            return await super().ato_representation(instance)  # async fields of adrf
        return self.to_representation(instance)  # the row is loaded: no thread per field
```

The API, with views written by hand for the books and a viewset for the authors:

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


class BookSerializer(serializers.Serializer):  # REST framework's own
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
        extra_kwargs = {"name": {"validators": []}}  # its unique check would query in a thread

    async def asave(self, **kwargs):  # with many=True, adrf calls acreate() instead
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

- **In a view of your own, use REST framework's serializers.** The rows are loaded, so `.data` queries nothing. `adata` of adrf's serializers gives
  the same result, but goes to a thread twice for every field of every row.
- **`NativeModelSerializer` refuses fields with many related objects** (many-to-many fields, nested lists) with a `NotImplementedError`, before anything is
  written. Write that view yourself: save with `acreate()` and `aset()`, and load the relation again before the serializer reads it.
- **Checks that query are not covered by the adapter.** A `UniqueValidator`, which a `ModelSerializer` adds for every unique field, and a field for a related
  object query in `is_valid()`: on Django's connection in a generic view, and with a `SynchronousOnlyOperation` in a view of your own. Remove the validator and handle the
  `IntegrityError` of the insert, as `AuthorSerializer` does; you need that for concurrent requests anyway.
- REST framework's default authentication classes, session and basic, read the user with synchronous code and Django's ORM, whatever the [authentication backend](authentication.md). The example turns them off in
  `REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]`.
