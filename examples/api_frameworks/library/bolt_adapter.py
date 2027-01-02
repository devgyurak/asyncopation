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
