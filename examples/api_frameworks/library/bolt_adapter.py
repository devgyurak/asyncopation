from django_bolt.pagination import LimitOffsetPagination

from asyncopation import aq


class NativePagination(LimitOffsetPagination):
    """`@paginate(NativePagination)`: for `aobjects`, `aq()` and Django's own QuerySets."""

    page_size = 20
    max_page_size = 100

    async def _get_queryset_count(self, queryset):
        return await aq(queryset).acount()

    async def _evaluate_queryset_slice(self, queryset):
        return await aq(queryset).alist()
