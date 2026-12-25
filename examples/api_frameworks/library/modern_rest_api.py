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
