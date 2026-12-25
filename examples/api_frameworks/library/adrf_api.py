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
