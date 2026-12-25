"""The URLs of the example, and uses of its adapters that the example does not have."""

from __future__ import annotations

from typing import Any, ClassVar

from adrf.routers import SimpleRouter
from adrf.viewsets import ModelViewSet
from django.contrib.auth.models import User
from django.urls import include, path
from library.adrf_adapter import NativeModelSerializer, NativePagination, NativeQueries
from library.models import Author, Book
from library.ninja_adapter import NativePagination as NinjaPagination
from library.ninja_api import BookOut
from library.urls import urlpatterns as example
from ninja import NinjaAPI
from ninja.pagination import paginate
from rest_framework.filters import OrderingFilter

from asyncopation import aq, async_atomic

api = NinjaAPI(urls_namespace="more")
SOURCES = {
    "django": lambda: Book.objects.select_related("author").order_by("-id"),
    "aq": lambda: aq(Book.objects.select_related("author").order_by("-id")),
    "aobjects": lambda: Book.aobjects.select_related("author").order_by("-id"),
}


class InATransaction(NinjaPagination):
    async def apaginate_queryset(self, queryset: Any, *args: Any, **params: Any) -> Any:
        async with async_atomic():
            return await super().apaginate_queryset(queryset, *args, **params)


@api.get("/{source}", response=list[BookOut])
@paginate(InATransaction)
async def books(request: Any, source: str) -> Any:
    return SOURCES[source]()


@api.get("/emails/{username}", response=str)
async def email_of(request: Any, username: str) -> str:
    return (await aq(User.objects).aget(username=username)).email


class NameSerializer(NativeModelSerializer):
    class Meta:
        model = Author
        fields: ClassVar = ["id", "name"]
        extra_kwargs: ClassVar = {"name": {"validators": []}}


class WholeList(NativeQueries, ModelViewSet):
    queryset = Author.aobjects.order_by("-id")
    serializer_class = NameSerializer
    pagination_class = None


class Ordered(NativeQueries, ModelViewSet):
    queryset = Author.objects.all()
    serializer_class = NameSerializer
    pagination_class = NativePagination
    filter_backends: ClassVar = [OrderingFilter]


class UserSerializer(NativeModelSerializer):
    class Meta:
        model = User
        fields: ClassVar = ["id", "email", "groups"]


class Users(NativeQueries, ModelViewSet):
    queryset = User.objects.order_by("id")
    lookup_field = "username"
    serializer_class = UserSerializer


router = SimpleRouter(trailing_slash=False)
router.register("whole", WholeList, basename="whole")
router.register("ordered", Ordered, basename="ordered")
router.register("users", Users, basename="users")

urlpatterns = [*example, path("more/ninja/", api.urls), path("more/adrf/", include(router.urls))]
