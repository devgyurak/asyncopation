"""In-memory rows for driving the collect core without a database (ADR-0013 Validation).

``Store`` answers a QuerySet the way the database would for the filters ``Collector.collect``
builds: it walks the QuerySet's where tree (``AND`` / ``OR`` nodes, ``exact`` / ``in`` /
``isnull`` lookups on a column of the model's own table) and returns fresh copies of the matching
rows, as every evaluation returns new instances. Anything else (a join, a subquery, another
lookup) raises ``UnsupportedFilter``, so a case never passes on a filter the store cannot read.

``seeded_store()`` holds a small copy of the on_delete coverage seed (``harness/seed.py``
``_seed_ondelete``) with fixed pks, plus rows of the refused models.
"""

from __future__ import annotations

from collections.abc import Iterable
from operator import attrgetter
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db.models import Model
from django.db.models.query import ValuesListIterable
from django.db.models.sql.where import AND, NothingNode, WhereNode

from harness.catalog.models import (
    HUB_FALLBACK_DEFAULT,
    HUB_FALLBACK_SET,
    Album,
    Artist,
    Book,
    Comment,
    DbHub,
    Fallback,
    Guard,
    GuardNote,
    Hub,
    Kiosk,
    Loose,
    Market,
    Rim,
    Song,
    SongNote,
    Spoke,
    Venue,
)
from tests.support.deletion import own_code
from tests.support.deletion.models import (
    Anchor,
    Badge,
    Bale,
    Barge,
    Bin,
    Branch,
    Canoe,
    Clamp,
    Cleat,
    Composer,
    Crate,
    CustomTarget,
    Dock,
    Engine,
    Ferry,
    Gate,
    Harbor,
    Hovercraft,
    Hull,
    Jetty,
    Latch,
    LatchNote,
    Leaf,
    Lid,
    Load,
    LookalikeTarget,
    Node,
    Notice,
    Oar,
    Owner,
    Pier,
    Pin,
    PinNote,
    Pontoon,
    Quay,
    Racer,
    Record,
    Remark,
    Root,
    Shelf,
    Skiff,
    Stake,
    Stamp,
    Stub,
    Ticket,
    Topic,
    Track,
    Trip,
    Vessel,
    Wharf,
)


class UnsupportedFilter(LookupError):
    """A filter the in-memory store cannot evaluate."""


def _normalized(value: Any) -> Any:
    """A lookup's right-hand side as a hashable, order-free value (an ``in`` list becomes a sorted
    tuple, so two collectors that built it from sets in different orders compare equal)."""
    if isinstance(value, (list, tuple, set, frozenset)):
        return tuple(sorted(value, key=repr))
    return value


def where_shape(node: Any) -> Any:
    """A structural, compile-free description of a where tree: ``(connector, negated, children)``
    for a node, ``(attname, lookup, rhs)`` for a lookup."""
    if isinstance(node, WhereNode):
        return (node.connector, node.negated, tuple(where_shape(child) for child in node.children))
    if isinstance(node, NothingNode):
        return ("nothing",)
    target = getattr(getattr(node, "lhs", None), "target", None)
    if target is None:
        raise UnsupportedFilter(f"no column on the left of {node!r}")
    return (target.attname, node.lookup_name, _normalized(node.rhs))


def deferred_shape(queryset: Any) -> tuple[tuple[str, ...], bool]:
    """``query.deferred_loading`` as a sorted tuple and the defer flag (``only()`` is False)."""
    names, defer = queryset.query.deferred_loading
    return tuple(sorted(names)), defer


def _matches(node: Any, obj: Model, base_table: str) -> bool:
    """Whether ``obj`` passes ``node``; a lookup on another table than ``base_table`` (a join)
    is refused."""
    if isinstance(node, WhereNode):
        results = [_matches(child, obj, base_table) for child in node.children]
        matched = all(results) if node.connector == AND else any(results)
        return not matched if node.negated else matched
    if isinstance(node, NothingNode):
        return False
    if node.lhs.alias != base_table:
        raise UnsupportedFilter(f"a lookup through a join: {node!r}")
    attname, lookup, rhs = where_shape(node)
    value = getattr(obj, attname)
    if lookup == "exact":
        return value == rhs
    if lookup == "in":
        return value in rhs
    if lookup == "isnull":
        return (value is None) == rhs
    raise UnsupportedFilter(f"the store cannot evaluate a {lookup!r} lookup")


def _copy(obj: Model, alias: str, model: Any) -> Model:
    """A fresh ``model`` instance (a proxy of the row's model, or that model) with the row's
    concrete values, as loaded from ``alias``."""
    copied = model(
        **{field.attname: getattr(obj, field.attname) for field in model._meta.concrete_fields}
    )
    copied._state.adding = False
    copied._state.db = alias
    return copied


def _defer(obj: Model, queryset: Any) -> Model:
    """``obj`` without the fields ``queryset``'s ``only()`` / ``defer()`` leaves out."""
    names, defer = queryset.query.deferred_loading
    if not names:
        return obj
    for field in obj._meta.concrete_fields:
        if not field.primary_key and (bool({field.name, field.attname} & names) == defer):
            vars(obj).pop(field.attname, None)
    return obj


class Store:
    """Rows per model; ``answer(queryset)`` is what evaluating ``queryset`` returns."""

    def __init__(self, rows: Iterable[Model]) -> None:
        self.rows: dict[type[Model], list[Model]] = {}
        for row in rows:
            self.rows.setdefault(type(row), []).append(row)

    def answer(self, queryset: Any) -> list[Any]:
        query = queryset.query
        model = queryset.model
        rows = self.rows.get(model._meta.concrete_model, [])
        matched = [row for row in rows if _matches(query.where, row, query.base_table)]
        copies = [_copy(row, queryset.db, model) for row in sorted(matched, key=lambda row: row.pk)]
        if issubclass(queryset._iterable_class, ValuesListIterable):
            # the load of a deferred field: `values_list()` rows
            return [attrgetter(*query.values_select)(copied) for copied in copies]
        return [_defer(copied, queryset) for copied in copies]


# -- the seed ------------------------------------------------------------------------------------
HUB_PK = 10
"""``hub-k`` has pk ``HUB_PK + k``."""
HUB5_SPOKES = 5
BOOK_TYPE = 30
"""The pk of the books' ContentType."""
TOPIC_TYPE = 40


def racer() -> Racer:
    return Racer(
        id=6,
        vessel_ptr_id=6,
        name="vessel-6",
        number=60,
        engine_ptr_id=60,
        power=60,
        hovercraft_ptr_id=6,
    )


def _hubs() -> list[Model]:
    return [
        Hub(pk=HUB_FALLBACK_DEFAULT, name="fallback-default"),
        Hub(pk=HUB_FALLBACK_SET, name="fallback-set"),
        *(Hub(pk=HUB_PK + k, name=f"hub-{k}") for k in range(6)),
    ]


def _spokes_and_rims() -> list[Model]:
    per_hub = {0: 2, 1: 2, 2: 3, 5: HUB5_SPOKES}
    spokes: list[Spoke] = []
    for hub, count in per_hub.items():
        spokes.extend(
            Spoke(pk=100 + len(spokes), hub_id=HUB_PK + hub, position=n) for n in range(count)
        )
    spokes.append(Spoke(pk=199, hub_id=None, position=0))
    with_rims = [spoke for spoke in spokes if spoke.hub_id in {HUB_PK, HUB_PK + 1, HUB_PK + 2}]
    on_hub_5 = [spoke for spoke in spokes if spoke.hub_id == HUB_PK + 5][:3]
    rims = [
        Rim(pk=300 + i, spoke_id=spoke.pk, label=f"rim-{i}")
        for i, spoke in enumerate(with_rims + on_hub_5)
    ]
    return [*spokes, *rims]


def _protected_and_updated() -> list[Model]:
    def hub(k: int) -> int:
        return HUB_PK + k

    return [
        Guard(pk=400, hub_id=hub(0), label="g-0"),
        Guard(pk=401, hub_id=hub(1), label="g-1"),
        Guard(pk=402, hub_id=hub(1), label="g-2"),
        GuardNote(pk=450, guard_id=400, label="gn-0"),
        Fallback(pk=500, nulled_id=hub(2), defaulted_id=hub(3), set_to_id=hub(4), label="f-0"),
        Fallback(pk=501, nulled_id=hub(3), defaulted_id=hub(2), set_to_id=hub(2), label="f-1"),
        Fallback(pk=502, nulled_id=None, defaulted_id=hub(4), set_to_id=hub(3), label="f-2"),
        Loose(pk=600, hub_id=hub(3), label="l-0"),
        Loose(pk=601, hub_id=hub(3), label="l-1"),
        Loose(pk=602, hub_id=hub(4), label="l-2"),
    ]


def _diamond() -> list[Model]:
    artists = [Artist(pk=700 + i, name=f"artist-{i}") for i in range(3)]
    album_artists = [0, 0, 1, 1, 2]
    albums = [
        Album(pk=710 + i, artist_id=700 + a, title=f"album-{i}")
        for i, a in enumerate(album_artists)
    ]
    songs = [
        Song(
            pk=720 + 2 * i + n, artist_id=album.artist_id, album_id=album.pk, title=f"song-{i}-{n}"
        )
        for i, album in enumerate(albums)
        for n in range(2)
    ]
    cross = Song(pk=730, artist_id=702, album_id=710, title="song-cross")
    note = SongNote(pk=740, song_id=730, label="sn-0")  # song-cross (album 0, artist 2)
    return [*artists, *albums, *songs, cross, note]


def _inheritance() -> list[Model]:
    markets = [Market(pk=800 + i, name=f"market-{i}") for i in range(3)]  # market-2: no kiosk
    kiosks = [
        Kiosk(id=810 + i, venue_ptr_id=810 + i, name=f"kiosk-{i}", market_id=market)
        for i, market in enumerate([800, 800, 801])
    ]
    parents = [Venue(pk=kiosk.pk, name=kiosk.name) for kiosk in kiosks]
    return [*markets, *kiosks, *parents, Venue(pk=820, name="venue-plain")]


def _others() -> list[Model]:
    return [
        DbHub(pk=900, name="db-hub-0"),
        Book(pk=1, title="book-1", pages=10),
        ContentType(pk=BOOK_TYPE, app_label="catalog", model="book"),
        Comment(pk=1, content_type_id=BOOK_TYPE, object_id=1, body="on the book"),
        Comment(pk=2, content_type_id=BOOK_TYPE + 1, object_id=1, body="on something else"),
        CustomTarget(pk=1),
        LookalikeTarget(pk=1),
        # a self-reference: node 1 is its own parent; 2 under 1, 3 under 2; a leaf on 3
        Node(pk=1, parent_id=1),
        Node(pk=2, parent_id=1),
        Node(pk=3, parent_id=2),
        Leaf(pk=1, node_id=3),
    ]


def _review_rows() -> list[Model]:
    """Rows of the review's unit models (``tests/support/deletion/models.py``)."""
    return [
        # root-1: branch 1 (pinned and clamped), branch 2 (pinned), and a stake
        # root-2: branch 3, unprotected; root-3: branch 4, pinned only
        Root(pk=1, name="root-1"),
        Root(pk=2, name="root-2"),
        Root(pk=3, name="root-3"),
        Branch(pk=1, root_id=1),
        Branch(pk=2, root_id=1),
        Branch(pk=3, root_id=2),
        Branch(pk=4, root_id=3),
        Pin(pk=1, branch_id=1),
        Pin(pk=2, branch_id=2),
        Pin(pk=3, branch_id=4),
        PinNote(pk=1, pin_id=3),
        Clamp(pk=1, branch_id=1),
        Stake(pk=1, root_id=1),
        # gate-1: a latch (RESTRICT) that a note references (CASCADE)
        Gate(pk=1, name="gate-1"),
        Latch(pk=1, gate_id=1),
        LatchNote(pk=1, latch_id=1),
        # composer-1: record 1 with tracks 1, 2, and track 3 on composer-0's record 2 (the cross)
        Composer(pk=1, name="composer-1"),
        Composer(pk=2, name="composer-0"),
        Record(pk=1, composer_id=1),
        Record(pk=2, composer_id=2),
        Track(pk=1, composer_id=1, record_id=1),
        Track(pk=2, composer_id=1, record_id=1),
        Track(pk=3, composer_id=1, record_id=2),
        # owner-a: two tickets by code (one with a stub) and a badge through the proxy
        Owner(pk=1, code="a"),
        Owner(pk=2, code="b"),
        Ticket(pk=1, owner_id="a", note="t-1"),
        Ticket(pk=2, owner_id="a", note="t-2"),
        Ticket(pk=3, owner_id="b", note="t-3"),
        Stub(pk=1, ticket_id=1),
        Badge(pk=1, holder_id=1),
        Badge(pk=2, holder_id=2),
        # shelf-1: two bins (collected through the prefetching base manager), one lid
        Shelf(pk=1, name="shelf-1"),
        Bin(pk=1, shelf_id=1),
        Bin(pk=2, shelf_id=1),
        Lid(pk=1, bin_id=1),
        # dock-1: two crates, fast-deleted through a base manager overriding _raw_delete (r1)
        Dock(pk=1, name="dock-1"),
        Crate(pk=1, dock_id=1),
        Crate(pk=2, dock_id=1),
        # wharf-1: one bale, its base manager's QuerySet class inherits the override (t7)
        Wharf(pk=1, name="wharf-1"),
        Bale(pk=1, wharf_id=1),
        # pier-1 / quay-1: rows referenced through base managers overriding update()
        Pier(pk=1, name="pier-1"),
        Quay(pk=1, name="quay-1"),
        Pontoon(pk=1, name="pontoon-1"),
        Anchor(pk=1, pontoon_id=1),
        # jetty-1: a cleat (SET_DEFAULT) and a skiff with an oar (a nullable CASCADE)
        Jetty(pk=1, name="jetty-1"),
        Cleat(pk=1, jetty_id=1),
        Skiff(pk=1, jetty_id=1),
        Oar(pk=1, skiff_id=1),
        # harbor-1: two ferries (a trip on each) and two barges (a load on one), each with its vessel
        Harbor(pk=1, name="harbor-1"),
        *(Vessel(pk=pk, name=f"vessel-{pk}") for pk in (1, 2, 3, 4)),
        *(Ferry(id=pk, vessel_ptr_id=pk, name=f"vessel-{pk}", harbor_id=1) for pk in (1, 2)),
        Trip(pk=1, ferry_id=1),
        Trip(pk=2, ferry_id=2),
        Barge(number=11, vessel_id=3, id=3, name="vessel-3", harbor_id=1),
        Barge(number=12, vessel_id=4, id=4, name="vessel-4", harbor_id=1),
        Load(pk=1, barge_id=11),
        # a hovercraft (two parents) and a racer (a hovercraft: three), each with its parents' rows
        *(Vessel(pk=pk, name=f"vessel-{pk}") for pk in (5, 6)),
        *(Engine(pk=pk, power=pk) for pk in (50, 60)),
        Hovercraft(id=5, vessel_ptr_id=5, name="vessel-5", number=50, engine_ptr_id=50, power=50),
        Hovercraft(id=6, vessel_ptr_id=6, name="vessel-6", number=60, engine_ptr_id=60, power=60),
        racer(),
        # topic-1: a remark and a stamp; the others are of something else
        ContentType(pk=TOPIC_TYPE, app_label="deletion_unit", model="topic"),
        Topic(pk=1),
        *(Remark(pk=pk, content_type_id=TOPIC_TYPE + pk - 1, object_id=1) for pk in (1, 2)),
        Stamp(pk=1, content_type_id=TOPIC_TYPE, object_id=1, remark_id=1),
        Stamp(pk=2, content_type_id=TOPIC_TYPE + 1, object_id=1, remark_id=2),
        Hull(pk=7, code="hull-7"),
        Canoe(id=7, code="hull-7", hull_id="hull-7"),
        Notice(pk=1),
    ]


def seeded_store() -> Store:
    return Store(
        [
            *_hubs(),
            *_spokes_and_rims(),
            *_protected_and_updated(),
            *_diamond(),
            *_inheritance(),
            *_others(),
            *_review_rows(),
            *own_code.rows(),
        ]
    )


__all__ = [
    "HUB5_SPOKES",
    "HUB_PK",
    "Store",
    "UnsupportedFilter",
    "deferred_shape",
    "racer",
    "seeded_store",
    "where_shape",
]


def stored(store: Store, model: type[Model], pk: Any) -> Model:
    """The row object ``store`` holds for ``model`` and ``pk`` (not a copy)."""
    return next(row for row in store.rows[model] if row.pk == pk)


def pks_of(rows: Iterable[Model]) -> list[Any]:
    return [row.pk for row in rows]


def classes_and_pks(rows: Iterable[Model]) -> list[tuple[str, Any]]:
    """``(class name, pk)`` of every row."""
    return [(type(row).__name__, row.pk) for row in rows]
