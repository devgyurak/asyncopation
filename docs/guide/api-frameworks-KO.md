<!-- i18n: source=docs/guide/api-frameworks.md source-sha256=edcb1c6671ad -->
# API 프레임워크

[django-modern-rest](https://django-modern-rest.readthedocs.io), [django-ninja](https://django-ninja.dev),
[django-bolt](https://bolt.farhana.li), [adrf](https://github.com/em1208/adrf)(비동기 Django REST framework)의 async 뷰는 코드를 이벤트 루프에서 await한다. 그래서 `aobjects`와 `aq()`가 보통의
async 뷰에서처럼 동작한다. 프레임워크가 스스로 하는 일(페이지네이션, 제네릭 뷰, 시리얼라이저 저장)은 스레드에서 Django ORM을 쓰거나 `aq()` QuerySet을 받으면
실패한다. 이 페이지에는 그럴 때 복사해 쓸 작은 어댑터가 있다.

같은 작은 API를 넷으로 각각 만든다: 책 목록, 책 하나 읽기, API 키로 책 추가하기. 코드는
[`examples/api_frameworks`](../../examples/api_frameworks/README.md) 프로젝트에 있고 django-modern-rest 0.17, django-ninja 1.8, django-bolt 0.14.1, adrf 0.1.14(Django REST framework
3.18)로 PostgreSQL, MySQL, MariaDB, Oracle에서 테스트한다.

| | 뷰에서 `await ....alist()` | 프레임워크의 자동 기능 | 이 페이지의 요청이 스레드로 가는 횟수 |
|---|---|---|---|
| django-modern-rest | 됨 | 커서 페이지네이션이 `aobjects`로 그대로 동작 | 없음 |
| django-ninja | 됨 | 아래 어댑터를 쓴 `@paginate` | 없음 |
| django-bolt | 됨 | 아래 어댑터를 쓴 `@paginate` | 없음. bolt는 자체 서버로 돈다 |
| adrf | 됨 | 아래 어댑터를 쓴 제네릭 뷰와 viewset | 3번: 인증, 권한, throttle을 포함한 뷰의 시작(async인 것은 루프로 돌아온다), 렌더링, 응답 닫기. viewset에서는 최대 2번 더 |

이 페이지의 어떤 요청도 Django의 연결을 열지 않으며 테스트가 이를 확인한다. 횟수는 [설정](setup-KO.md#구성)의 ASGI 핸들러와 asgiref 3.13 또는 3.14에서 성공한 요청
기준이다. 4xx 응답은 Django가 로그를 남기느라 한 번 더 간다.

## 공통 부분

`settings.py`와 `asgi.py`는 [설정](setup-KO.md#구성)에 나온 것에 `INSTALLED_APPS`의 `"dmr"`(django-modern-rest)와 `"rest_framework"`(adrf)를 더한 것이다. [django-bolt](#django-bolt)에는 `asgi.py`가 없다. 모델에는
`aobjects`가 있다:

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

트랜잭션이 필요하거나 모든 프레임워크가 부르는 코드는 평범한 async 함수다(`services.py`):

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

모두에 해당하는 규칙 네 가지:

- **응답이 읽는 것을 미리 로드한다.** 스키마와 시리얼라이저는 `book.author.name` 같은 속성을 읽는다. `select_related("author")`가 없으면
  책마다 쿼리하는 대신 `FieldFetchBlocked`가 난다([django-bolt](#django-bolt)에는 예외가 있다). 권한 클래스가 객체에서 읽는 것도 마찬가지다. django-ninja에서는 이 에러가 pydantic `ValidationError`에 감싸여 나오므로 메시지에서
  `FieldFetchBlocked`를 찾는다.
- 어댑터가 받는 경우가 아니면 **QuerySet이 아니라 행을 반환한다**: `await ....alist()`로 끝낸다.
- **`aget_object_or_404(Book, pk=...)`가 아니라 `aget_object_or_404(Book.aobjects, pk=...)`**: 앞의 것은 스레드에서 Django ORM으로 쿼리한다.
- **프레임워크가 스스로 쿼리하는 기능은 Django ORM을 쓴다.** Django의 연결로 돌고, 응답만 봐서는 알 수 없다. `async_atomic` 안에서 이런 쓰기를 하면
  `TransactionEscapeError`가 난다. 자주 쓰는 것은 각 절에 적었다.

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

- pydantic용 코드에는 extra가 필요하다: `django-modern-rest[pydantic]`.
- `CursorPaginator`에는 어댑터가 필요 없다. `aobjects`나 `aq()`로 만든 QuerySet을 넘긴다. `Book.objects`로 만든 것을 넘기면 스레드에서 쿼리한다.
- 내장 JWT 인증과 토큰 인증은 Django ORM으로 사용자를 읽는다. async JWT 인증을 상속해 `get_user()`를 재정의하고, 차단 목록을 쓰면 `check_auth()`도
  재정의한다.

## django-ninja

어댑터(`ninja_adapter.py`)는 기본 페이지네이션을 대신한다. 기본 페이지네이션은 `aq()` QuerySet을 받으면 실패하고, Django의 QuerySet은 스레드에서 쿼리한다:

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

API:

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

- 인증은 `async def`여야 한다. 동기 인증은 ninja가 스레드에서 실행한다. throttle은 캐시를 조회하는 것까지 이벤트 루프에서 실행한다.

## django-bolt

bolt는 ASGI가 아니라 자체 Rust 서버(`python -m django runbolt`)로 API를 제공한다. 설정(`bolt_settings.py`)은 위의 설정에
`INSTALLED_APPS`의 `"django_bolt"`와 `BOLT_API = ["library.bolt_api:api"]`를 더한 것이다. 이 앱은 요청 밖에서 `sync_to_async()`가 쓰는 스레드도 바꾸고 이는 ASGI 서버에도 적용되므로 모듈을 따로 둔다. 어댑터(`bolt_adapter.py`)는 페이지네이션용이다. 기본 페이지네이션은 `aq()` QuerySet을 받으면 실패하고, Django의
QuerySet은 스레드에서 쿼리한다:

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

API:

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

- **워커 스레드마다 이벤트 루프가 따로 있어서 풀도 따로 생긴다**: 연결 수는 `max_size` × `--workers` × `--processes`로 잡는다. 풀은 워커의 첫 쿼리에서 열리고
  Asyncopation이 이를 경고로 남긴다. bolt의 `lifespan`에서 `asyncopation.setup()`을 불러도 소용없다. 다른 이벤트 루프에서 돌기 때문이다. bolt에는 풀을 닫을 곳도
  없다. 프로세스가 마지막 요청을 마치고 끝날 때 연결도 함께 끝난다.
- **CPU를 더 쓰려면 `--processes`를 늘린다.** GIL이 있으면 `--workers`를 늘려도 동시에 계산하지 않는다. free-threaded Python에서는 동시에 계산하며, bolt가
  기본으로 CPU마다 워커를 띄운다. Python 계산이 많은 뷰에는 도움이 된다. 하지만 뷰에서 QuerySet을 만들면 모든 워커가 서로를 기다린다. [선언한 쿼리](reading-KO.md#자주-실행하는-쿼리-declare)만 쓰거나 `--workers 1`을 주고 프로세스를 늘린다
  ([측정](../free-threading.md)).
- **`BookOut.of()`처럼 응답을 직접 만들거나 관계를 모두 로드한다.** 응답 타입이 bolt의 `Serializer`이거나 다른 `Struct`를 품은 `Struct`이면, 로드하지 않은 관계를 bolt가
  스레드에서 Django ORM으로 읽는다. `Serializer`는 행마다 한 번씩 읽는다. 응답만 봐서는 알 수 없다. 페이지네이션 어댑터는 `Serializer`가 읽는 것을 미리
  로드하고(bolt 자체와 마찬가지로 `only()`, `defer()`, `union()`과는 함께 쓸 수 없다), 중첩된 `Struct`에는 `FieldFetchBlocked`를 낸다.
- `APIKeyAuthentication`은 정해진 키 집합만 받으므로 예제는 데이터베이스에 묻는 dependency를 쓴다. `JWTAuthentication`은 쿼리 없이 토큰을 확인하지만
  `request.user`와 `await request.auser()`는 Django ORM으로 사용자를 읽는다. `auser()`는 상속한 클래스에서 `get_user()`를 재정의하면 된다. [인증 백엔드](authentication-KO.md)를 거치지 않는다.

## adrf

어댑터(`adrf_adapter.py`)에는 제네릭 뷰와 viewset용 mixin, 그 페이지네이션, Asyncopation으로 저장하는 `ModelSerializer`가 있다:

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

API. 책은 직접 쓴 뷰로, 저자는 viewset으로 만든다:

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

- **직접 쓴 뷰에서는 REST framework의 시리얼라이저를 쓴다.** 행을 이미 로드했으므로 `.data`는 아무것도 쿼리하지 않는다. adrf 시리얼라이저의 `adata`는
  결과가 같지만 행마다, 필드마다 스레드로 두 번 간다.
- **`NativeModelSerializer`는 관련 객체가 여럿인 필드를 거부한다**(다대다 필드, 중첩 목록). 아무것도 쓰기 전에 `NotImplementedError`를 낸다. 이런 뷰는 직접
  쓴다: `acreate()`와 `aset()`으로 저장하고, 시리얼라이저가 읽기 전에 관계를 다시 로드한다.
- **쿼리하는 검증은 어댑터가 다루지 않는다.** `ModelSerializer`가 unique 필드마다 넣는 `UniqueValidator`와 관련 객체를 받는 필드는 `is_valid()`에서 쿼리한다.
  제네릭 뷰에서는 Django의 연결로 돌고, 직접 쓴 뷰에서는 `SynchronousOnlyOperation`이 난다. `AuthorSerializer`처럼 검증기를 빼고 INSERT의 `IntegrityError`를
  처리한다. 동시 요청 때문에 어차피 필요한 처리다.
- REST framework의 기본 인증 클래스(세션, basic)는 [인증 백엔드](authentication-KO.md)와 상관없이 동기 코드와 Django ORM으로 사용자를 읽는다. 예제는 `REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]`에서
  이를 껐다.
