from adrf.serializers import ModelSerializer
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
        return await queryset[self.offset : self.offset + self.limit].alist()


class NativeQueries:
    """Goes before a generic view or viewset of adrf: `class Books(NativeQueries, ModelViewSet)`."""

    pagination_class = NativePagination  # or None

    async def afilter_queryset(self, queryset):  # the filter backends still get Django's QuerySet
        return aq(await super().afilter_queryset(queryset))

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
    """Saves with Asyncopation. Many-to-many fields are not covered: they raise a TypeError."""

    async def acreate(self, validated_data):
        return await aq(self.Meta.model._default_manager).acreate(**validated_data)

    async def aupdate(self, instance, validated_data):
        for name, value in validated_data.items():
            setattr(instance, name, value)
        await asave(instance)
        return instance

    async def ato_representation(self, instance):
        return self.to_representation(instance)  # the row is loaded: no thread per field
