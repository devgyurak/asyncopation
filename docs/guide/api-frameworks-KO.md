<!-- i18n: source=docs/guide/api-frameworks.md source-sha256=070e09009831 -->
# API 프레임워크

[django-ninja](https://django-ninja.dev), [django-modern-rest](https://django-modern-rest.readthedocs.io),
[adrf](https://github.com/em1208/adrf)(비동기 Django REST framework)에는 별도 어댑터가 필요 없다. 이 프레임워크들의 async 뷰는 코드를 이벤트 루프에서
await하므로 `aobjects`와 `aq()`가 보통의 async 뷰에서처럼 동작한다. 이 쪽에서는 같은 작은 API를 셋으로 각각 만든다: 책 목록, 책 하나 읽기,
API 키로 책 추가하기.

코드는 [`examples/api_frameworks`](../../examples/api_frameworks/README.md) 프로젝트에 있다. django-ninja 1.8, django-modern-rest 0.17, adrf 0.1.14로
PostgreSQL, MySQL, MariaDB에서 테스트한다.

| | async 뷰와 인증 | 이 쪽의 성공한 요청이 스레드로 가는 횟수 |
|---|---|---|
| django-ninja | 이벤트 루프에서 | 없음 |
| django-modern-rest | 이벤트 루프에서 | 없음 |
| adrf | 뷰는 이벤트 루프에서. 인증, 권한, throttle은 스레드에서 시작하고 async인 것은 루프로 돌아온다 | 3번: 뷰의 시작, 렌더링, 응답 닫기 |

어떤 요청도 Django의 연결을 열지 않는다. 횟수는 [설정](setup-KO.md#구성)의 ASGI 핸들러와 asgiref 3.13 기준이다.

## 공통 부분

`settings.py`와 `asgi.py`는 [설정](setup-KO.md#구성)에 나온 그대로이고, `INSTALLED_APPS`에 `"rest_framework"`(adrf)와 `"dmr"`(django-modern-rest)만 더한다. 모델에는 `aobjects`가 있다:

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

셋 모두에 해당하는 규칙 네 가지:

- **응답이 읽는 것을 미리 로드한다.** 스키마와 시리얼라이저는 `book.author.name` 같은 속성을 읽는다. `select_related("author")`가 없으면
  책마다 쿼리하는 대신 `FieldFetchBlocked`가 난다.
- **QuerySet이 아니라 행을 반환한다.** `await ....alist()`로 끝낸다. 프레임워크는 받은 것을 동기로 순회하는데 `aq()` QuerySet은 이를 거부한다.
- **`aget_object_or_404(Book, pk=...)`가 아니라 `aget_object_or_404(Book.aobjects, pk=...)`**: 앞의 것은 스레드에서 Django ORM으로 쿼리한다.
- **프레임워크가 스스로 쿼리하는 도우미는 Django ORM을 쓴다**: 스레드에서, Django의 연결로 돌기 때문에 `async_atomic` 바깥이다. 자주 쓰는 것은 각 절에
  적었다.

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

- 인증은 `async def`여야 한다. 동기 인증은 ninja가 스레드에서 실행한다. throttle은 캐시를 조회하는 것까지 이벤트 루프에서 실행한다.
- `@paginate`는 Django의 QuerySet에만 동작하고 우리 것에는 `SyncEvaluationError`를 낸다. `limit`과 `offset`을 파라미터로 받아
  `await books[offset : offset + limit].alist()`로 자르고, 전체 개수는 `await books.acount()`로 구한다.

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

- 내장 JWT 인증과 토큰 인증은 Django ORM으로 사용자를 읽는다. async JWT 인증을 상속해 `get_user()`를 재정의하고, 차단 목록을 쓰면 `check_auth()`도
  재정의한다.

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

- **REST framework 자체의 시리얼라이저를 쓴다.** 행을 이미 로드했으므로 `.data`는 아무것도 쿼리하지 않는다. adrf 시리얼라이저의 `adata`는 결과가
  같지만 행마다, 필드마다 스레드로 두 번 간다.
- adrf의 `ModelSerializer`가 가진 `asave()`와 제네릭 뷰, viewset은 Django ORM을 쓴다. 위처럼 뷰를 직접 쓰거나 쿼리하는 메서드를
  재정의한다.
- `ModelSerializer`가 unique 필드마다 넣는 `UniqueValidator`는 `is_valid()`에서 쿼리하므로 async 뷰에서 `SynchronousOnlyOperation`을 낸다.
  이를 빼고(`extra_kwargs = {"name": {"validators": []}}`) INSERT의 `IntegrityError`를 처리한다. 동시 요청 때문에 어차피 필요한 처리다.
