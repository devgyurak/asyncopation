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
