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
