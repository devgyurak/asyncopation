# API frameworks

Asyncopation needs no adapter for [django-ninja](https://django-ninja.dev), [django-modern-rest](https://django-modern-rest.readthedocs.io)
or [adrf](https://github.com/em1208/adrf) (async Django REST framework): their async views await your code on the event loop, so `aobjects`
and `aq()` work in them as in any async view. This page builds the same small API with each: list books, read one, and add one
with an API key.

The code is the project in [`examples/api_frameworks`](../../examples/api_frameworks/README.md). It is tested with django-ninja 1.8,
django-modern-rest 0.17 and adrf 0.1.14 on PostgreSQL, MySQL and MariaDB.

| | Async view and authentication | A successful request of this page goes to a thread |
|---|---|---|
| django-ninja | on the event loop | never |
| django-modern-rest | on the event loop | never |
| adrf | the view on the event loop; authentication, permissions and throttles start in a thread, async ones come back to the loop | 3 times: the start of the view, the rendering, closing the response |

No request opens a connection of Django's. The numbers are for the ASGI handler of the [setup](setup.md#configure) and asgiref 3.13.

## What they share

`settings.py` and `asgi.py` are those of the [setup](setup.md#configure), with `"rest_framework"` (for adrf) and `"dmr"` (django-modern-rest) in `INSTALLED_APPS`. The models have `aobjects`:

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
  raises `FieldFetchBlocked` instead of querying once per book.
- **Return rows, not a QuerySet.** End with `await ....alist()`. The frameworks iterate what they get synchronously, which an `aq()` QuerySet refuses.
- **`aget_object_or_404(Book.aobjects, pk=...)`**, not `aget_object_or_404(Book, pk=...)`: the second one queries through Django's ORM, in a thread.
- **Helpers of a framework that query on their own use Django's ORM**: in a thread and on Django's connection, so outside `async_atomic`. Each section names
  the usual ones.

## django-ninja

```python
from django.shortcuts import aget_object_or_404
from ninja import Field, NinjaAPI, Schema, Status
from ninja.security import HttpBearer

from library.models import Book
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


@api.get("/books/{book_id}", response=BookOut)
async def get_book(request, book_id: int):
    return await aget_object_or_404(Book.aobjects.select_related("author"), pk=book_id)


@api.post("/books", response={201: BookOut}, auth=ApiKeyAuth())
async def create_book(request, data: BookIn):
    return Status(201, await add_book(data.title, data.author, request.auth))
```

- Authentication must be an `async def`; ninja runs a synchronous one in a thread. It runs throttles on the event loop, also those that ask the cache.
- `@paginate` works with Django's QuerySets only, and raises `SyncEvaluationError` for ours. Take `limit` and `offset` as parameters and
  slice: `await books[offset : offset + limit].alist()`, with `await books.acount()` for the total.

## django-modern-rest

```python
from http import HTTPStatus

import pydantic
from django.urls import path
from dmr import APIError, Body, Controller, Path, ResponseSpec, modify
from dmr.openapi.objects import SecurityScheme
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
        path("books/<int:book_id>", BookController.as_view()),
    ],
)
```

- Its JWT and token authentication read the user with Django's ORM. In a subclass of the async JWT authentication, override `get_user()`, and `check_auth()` when you use
  the blocklist.

## adrf

```python
from adrf.views import APIView
from django.shortcuts import aget_object_or_404
from django.urls import path
from rest_framework import exceptions, serializers
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.permissions import IsAuthenticatedOrReadOnly
from rest_framework.response import Response

from library.models import Book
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


urlpatterns = [
    path("books", BooksView.as_view()),
    path("books/<int:book_id>", BookView.as_view()),
]
```

- **Use REST framework's own serializers.** The rows are loaded, so `.data` queries nothing. `adata` of adrf's serializers gives the same
  result, but goes to a thread twice for every field of every row.
- `asave()` of adrf's `ModelSerializer` and its generic views and viewsets use Django's ORM. Write the view as above, or override
  the methods that query.
- A `UniqueValidator`, which a `ModelSerializer` adds for every unique field, queries in `is_valid()` and raises `SynchronousOnlyOperation` in an async view.
  Remove it (`extra_kwargs = {"name": {"validators": []}}`) and handle the `IntegrityError` of the insert, which you need for concurrent requests anyway.
