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
