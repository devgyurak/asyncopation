<!-- i18n: source=docs/guide/api-frameworks.md source-sha256=edcb1c6671ad -->
# Frameworks de API

As views assíncronas de [django-modern-rest](https://django-modern-rest.readthedocs.io), [django-ninja](https://django-ninja.dev),
[django-bolt](https://bolt.farhana.li) e [adrf](https://github.com/em1208/adrf) (Django REST framework assíncrono) executam o seu código no event loop, com `await`, então `aobjects` e `aq()` funcionam nelas como em qualquer
view assíncrona. O que os frameworks fazem por conta própria (paginação, views genéricas, salvar um serializer) usa o ORM do Django, em uma thread, ou falha com um
QuerySet de `aq()`; para isso, esta página tem pequenos adaptadores para copiar.

Ela constrói a mesma API pequena com cada um: listar livros, ler um e adicionar um com uma chave de API. O código é o projeto em
[`examples/api_frameworks`](../../examples/api_frameworks/README.md), testado com django-modern-rest 0.17, django-ninja 1.8, django-bolt 0.14.1 e adrf 0.1.14 (Django
REST framework 3.18) no PostgreSQL, MySQL, MariaDB e Oracle.

| | `await ....alist()` na sua view | Seus recursos automáticos | Uma requisição desta página vai para uma thread |
|---|---|---|---|
| django-modern-rest | funciona | a paginação por cursor funciona com `aobjects` como está | nunca |
| django-ninja | funciona | `@paginate` com o adaptador abaixo | nunca |
| django-bolt | funciona | `@paginate` com o adaptador abaixo | nunca; o bolt tem um servidor próprio |
| adrf | funciona | views genéricas e viewsets com o adaptador abaixo | 3 vezes: o início da view com autenticação, permissões e throttles (os assíncronos voltam ao loop), a renderização, o fechamento da resposta; até 2 a mais em um viewset |

Nenhuma requisição desta página abre uma conexão do Django; os testes verificam isso. Os números são para requisições bem-sucedidas com o handler ASGI da
[instalação e configuração](setup-PT.md#configuração) e asgiref 3.13 ou 3.14. Com uma resposta 4xx é uma vez a mais, porque o Django a registra no log em uma thread.

## O que eles têm em comum

`settings.py` e `asgi.py` são os da [instalação e configuração](setup-PT.md#configuração), com `"dmr"` (django-modern-rest) e `"rest_framework"` (para o adrf) em `INSTALLED_APPS`; o [django-bolt](#django-bolt) não tem `asgi.py`. Os
modelos têm `aobjects`:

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
    digest = models.CharField(max_length=64, unique=True)  # SHA-256 da chave, nunca a chave
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)

    objects = models.Manager()
    aobjects = AsyncObjects()
```

O código que precisa de uma transação, ou que todos os frameworks chamam, são funções assíncronas comuns (`services.py`):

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
    async with async_atomic():  # as duas linhas ou nenhuma
        author, _ = await Author.aobjects.aget_or_create(name=author)
        return await Book.aobjects.acreate(title=title, author=author, added_by=user)
```

Quatro regras valem para todos eles:

- **Carregue o que a resposta lê.** Um schema ou serializer lê atributos como `book.author.name`. Sem `select_related("author")`, isso
  lança `FieldFetchBlocked` em vez de fazer uma consulta por livro (o [django-bolt](#django-bolt) tem exceções). O mesmo vale para o que uma permissão lê do objeto. O django-ninja o mostra dentro de um `ValidationError` do pydantic: procure
  `FieldFetchBlocked` no texto dele.
- **Retorne linhas, não um QuerySet**, a menos que um adaptador o aceite: termine com `await ....alist()`.
- **`aget_object_or_404(Book.aobjects, pk=...)`**, não `aget_object_or_404(Book, pk=...)`: o segundo consulta pelo ORM do Django, em uma thread.
- **Os recursos de um framework que fazem consultas por conta própria usam o ORM do Django**, na conexão do Django. Nada na resposta mostra isso; dentro de
  `async_atomic`, uma escrita desse tipo lança `TransactionEscapeError`. Cada seção menciona os mais comuns.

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

- O código dele para o pydantic precisa do extra: `django-modern-rest[pydantic]`.
- `CursorPaginator` não precisa de adaptador: passe a ele um QuerySet de `aobjects` ou `aq()`. Com um de `Book.objects`, ele consulta em uma thread.
- As autenticações por JWT e por token dele leem o usuário com o ORM do Django. Em uma subclasse da autenticação JWT assíncrona, sobrescreva `get_user()`, e também `check_auth()` quando você usa
  a blocklist.

## django-ninja

O adaptador (`ninja_adapter.py`) substitui a paginação padrão, que falha com um QuerySet de `aq()` e consulta os do Django em uma thread:

```python
from ninja.pagination import LimitOffsetPagination

from asyncopation import aq


class NativePagination(LimitOffsetPagination):
    """`@paginate(NativePagination)`: for `aobjects`, `aq()` and Django's own QuerySets."""

    async def apaginate_queryset(self, queryset, pagination, request, **params):
        queryset, start = aq(queryset), pagination.offset
        end = start + min(pagination.limit, self.max_limit)
        # Uma após a outra, não com gather(): uma transação tem uma só conexão.
        count = await queryset.acount()
        rows = await queryset[start:end].alist() if start < count else []
        return {self.items_attribute: rows, "count": count}
```

A API:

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
        return await user_of(token)  # vira request.auth; None responde 401


class BookIn(Schema):
    title: str
    author: str


class BookOut(Schema):
    id: int
    title: str
    author: str = Field(alias="author.name")  # carregado por select_related()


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

- A autenticação precisa ser um `async def`; o ninja executa uma síncrona em uma thread. Ele executa os throttles no event loop, inclusive os que consultam o cache.

## django-bolt

O Bolt serve sua API com um servidor próprio em Rust (`python -m django runbolt`), não por meio de ASGI. Suas configurações (`bolt_settings.py`) são as de cima, com `"django_bolt"` em
`INSTALLED_APPS` e `BOLT_API = ["library.bolt_api:api"]`; ficam em um módulo próprio, porque o app também muda quais threads `sync_to_async()` usa fora de uma requisição, inclusive no servidor ASGI. O adaptador (`bolt_adapter.py`) é para a paginação, que falha com um QuerySet de `aq()` e consulta os do Django em uma thread:

```python
from django_bolt.pagination import LimitOffsetPagination

from asyncopation import aq


class NativePagination(LimitOffsetPagination):
    """`@paginate(NativePagination)`: for QuerySets of `aobjects`, `aq()` and Django."""

    page_size = 20
    max_page_size = 100

    async def paginate_queryset(self, queryset, request, **params):
        return await super().paginate_queryset(aq(queryset).all(), request, **params)

    # Os dois seguintes são métodos privados do django-bolt 0.14.1.
    async def _get_queryset_count(self, queryset):
        return await queryset.acount()

    async def _evaluate_queryset_slice(self, queryset):
        prepare = getattr(self.serializer_class, "_prepare_queryset", None)
        if prepare is not None:  # Serializer do bolt: carregue o que ele lê, senão será por linha
            queryset = prepare(queryset)
        return await queryset.alist()
```

A API:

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


class BookRow(msgspec.Struct):  # lido dos atributos do modelo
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
async def create_book(user=Depends(current_user), *, data: BookIn) -> BookOut:  # a chave primeiro
    return BookOut.of(await add_book(data.title, data.author, user))
```

- **Cada thread worker tem um event loop e, portanto, um pool próprio**: conte `max_size` × `--workers` × `--processes` conexões. O pool é aberto com a primeira
  consulta do worker, o que o Asyncopation registra no log como um aviso. `asyncopation.setup()` no `lifespan` do bolt não ajuda: ele roda em outro event loop. O bolt também não tem um hook para fechar
  os pools; no fim do processo, depois das últimas requisições, as conexões deles terminam junto com ele.
- **Use `--processes` para aproveitar mais CPUs.** Com o GIL, mais `--workers` não calculam ao mesmo tempo. O Python free-threaded consegue, e nele o bolt
  inicia por padrão um worker por CPU. Isso ajuda as views que calculam muito em Python. Mas um QuerySet que uma view constrói faz com que todos os workers esperem uns pelos outros: use somente [consultas declaradas](reading-PT.md#consultas-executadas-com-frequência-declare), ou
  `--workers 1` e mais processos ([medições](../free-threading.md)).
- **Construa você mesmo a resposta, como faz `BookOut.of()`, ou carregue todas as relações.** Quando um tipo de resposta é um `Serializer` do bolt ou um `Struct` com outro aninhado, o bolt carrega
  uma relação que falta com o ORM do Django em uma thread; para um `Serializer`, uma vez por linha. A resposta não mostra isso. O adaptador de paginação carrega o que um `Serializer`
  lê (como no próprio bolt, não em conjunto com `only()`, `defer()` ou `union()`); para um `Struct` aninhado, ele lança `FieldFetchBlocked`.
- `APIKeyAuthentication` aceita um conjunto fixo de chaves, por isso o exemplo tem uma dependência que consulta o banco de dados. `JWTAuthentication` verifica o token sem fazer consultas, mas
  `request.user` e `await request.auser()` leem o usuário com o ORM do Django; para `auser()`, sobrescreva `get_user()` em uma subclasse. Ele não consulta o [backend de autenticação](authentication-PT.md).

## adrf

O adaptador (`adrf_adapter.py`) tem um mixin para views genéricas e viewsets, a paginação deles e um `ModelSerializer` que salva com o Asyncopation:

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

    pagination_class = NativePagination  # ou None

    async def afilter_queryset(self, queryset):  # os filter backends ainda usam QuerySets do Django
        # all(): a view pode ter um QuerySet de aobjects, que manteria suas primeiras linhas.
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
                raise NotImplementedError(f"{name}: many related objects")  # antes de escrever algo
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
            return await super().ato_representation(instance)  # campos assíncronos do adrf
        return self.to_representation(instance)  # a linha está carregada: nenhuma thread por campo
```

A API, com views escritas à mão para os livros e um viewset para os autores:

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


class BookSerializer(serializers.Serializer):  # do próprio REST framework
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
        extra_kwargs = {"name": {"validators": []}}  # sua verificação consultaria em uma thread

    async def asave(self, **kwargs):  # com many=True, o adrf chama acreate() em vez disso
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

- **Em uma view sua, use os serializers do REST framework.** As linhas estão carregadas, então `.data` não faz nenhuma consulta. O `adata` dos serializers do adrf dá
  o mesmo resultado, mas vai a uma thread duas vezes para cada campo de cada linha.
- **`NativeModelSerializer` recusa campos com muitos objetos relacionados** (campos muitos-para-muitos, listas aninhadas) com um `NotImplementedError`, antes que qualquer coisa seja
  escrita. Escreva essa view você mesmo: salve com `acreate()` e `aset()`, e carregue a relação de novo antes que o serializer a leia.
- **As verificações que fazem consultas não são cobertas pelo adaptador.** Um `UniqueValidator`, que um `ModelSerializer` adiciona para cada campo único, e um campo para um objeto
  relacionado fazem consultas em `is_valid()`: na conexão do Django em uma view genérica, e com um `SynchronousOnlyOperation` em uma view sua. Remova o validador e trate o
  `IntegrityError` da inserção, como faz `AuthorSerializer`; você precisa disso para requisições concorrentes de qualquer forma.
- As classes de autenticação padrão do REST framework, session e basic, leem o usuário com código síncrono e o ORM do Django, seja qual for o [backend de autenticação](authentication-PT.md). O exemplo as desativa em
  `REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]`.
