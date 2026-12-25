from ninja.pagination import LimitOffsetPagination

from asyncopation import aq


class NativePagination(LimitOffsetPagination):
    """`@paginate(NativePagination)`: for `aobjects`, `aq()` and Django's own QuerySets."""

    async def apaginate_queryset(self, queryset, pagination, request, **params):
        queryset = aq(queryset)
        end = pagination.offset + min(pagination.limit, self.max_limit)
        # One after the other, not with gather(): a transaction has one connection.
        rows = await queryset[pagination.offset : end].alist()
        return {self.items_attribute: rows, "count": await queryset.acount()}
