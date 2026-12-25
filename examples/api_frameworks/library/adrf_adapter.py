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
