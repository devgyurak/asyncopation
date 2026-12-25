from ninja.pagination import LimitOffsetPagination

from asyncopation import aq


class NativePagination(LimitOffsetPagination):
    """`@paginate(NativePagination)`: for `aobjects`, `aq()` and Django's own QuerySets."""

    async def apaginate_queryset(self, queryset, pagination, request, **params):
        queryset, start = aq(queryset), pagination.offset
        end = start + min(pagination.limit, self.max_limit)
        # One after the other, not with gather(): a transaction has one connection.
        count = await queryset.acount()
        rows = await queryset[start:end].alist() if start < count else []
        return {self.items_attribute: rows, "count": count}
