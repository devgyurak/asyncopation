"""``asave()`` / ``acreate()`` / ``abulk_create()`` run to their end on the gated recording driver of
``compile_env`` (no database). Every function observes and returns; the tests assert."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, ClassVar

from django.db import IntegrityError
from django.db.backends.postgresql.operations import DatabaseOperations
from django.db.models import FETCH_RAISE, signals  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.sql.subqueries import InsertQuery
from django.db.transaction import TransactionManagementError
from django.test import override_settings

from asyncopation import aq, asave, async_atomic
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation._django.release import AFTER_6_1
from asyncopation._django.returning import returned_rows
from asyncopation._django.save import order_attnames
from asyncopation._django.update import BulkUpdate, bulk_update_limits
from asyncopation.testing import ExecResult
from asyncopation.writes.deferred import load_core
from harness.catalog.models import Book, Member, Place, Publisher, Restaurant
from tests.support.afetch_unit import saved
from tests.support.engine import routers
from tests.support.engine.evaluate import CompileEnv
from tests.support.related_managers import cache_content_type, isolated_content_type_cache
from tests.support.writes.models import (
    LinkedElsewhere,
    Marked,
    Noted,
    Owner,
    Pictured,
    Plain,
    PlainProxy,
    Remark,
    Stamped,
    UsesConnection,
)


def rows(*returned: tuple[Any, ...]) -> ExecResult:
    """The answer of an INSERT / UPDATE that returns ``returned``."""
    return ExecResult(rowcount=len(returned), rows=list(returned))


def count(rowcount: int) -> ExecResult:
    return ExecResult(rowcount=rowcount)


@dataclass(frozen=True)
class Run:
    result: Any
    error: str | None
    statements: list[str]
    """The driver's calls, each statement by its verb."""


def _said(env: CompileEnv) -> list[str]:
    return [
        (statement.sql or "").split()[0]
        if statement.kind in ("execute", "fetch_all")
        else statement.kind
        for statement in env.default.statements
    ]


def parameters(env: CompileEnv) -> tuple[Any, ...]:
    """The parameters of the last statement."""
    return tuple(env.default.statements[-1].params or ())


async def run(env: CompileEnv, call: Awaitable[Any], *queued: Any) -> Run:
    env.default.queue(*queued)
    try:
        result = await call
    except Exception as exc:
        return Run(None, type(exc).__name__, _said(env))
    return Run(result, None, _said(env))


def new_plain(name: str = "n", pk: int | None = None) -> Any:
    return Plain(pk=pk, name=name)


def loaded(obj: Any) -> Any:
    """``obj`` as if it came from the database."""
    return saved(obj)


def loaded_plain() -> Any:
    return loaded(Plain(pk=1, name="n"))


def loaded_without_name() -> Any:
    plain = loaded_plain()
    del plain.__dict__["name"]
    return plain


def picture_without_its_image() -> Any:
    picture = loaded(Pictured(pk=1, name="n", width=3))
    del picture.__dict__["image"]
    return picture


def stamped_copy_without_what_pre_save_sets() -> Any:
    copy = loaded(Stamped(pk=1, name="n"))
    del copy.__dict__["editor"], copy.__dict__["note"]
    copy.pk = None
    return copy


def loaded_to_raise_without_name() -> Any:
    plain = loaded_without_name()
    plain._state.fetch_mode = FETCH_RAISE
    return plain


def remark_without_its_target_key() -> Any:
    remark = loaded(Remark(pk=1, content_type_id=5, object_id=7))
    del remark.__dict__["object_id"]
    return remark


def order_attnames_and_what_django_reads() -> tuple[list[str], list[str]]:
    remark = Remark(content_type_id=5, object_id=7)
    target: Any = Remark._meta.order_with_respect_to
    return order_attnames(Remark), list(target.get_filter_kwargs_for_object(remark))


def child_without_its_parents_key() -> Any:
    child = loaded(LinkedElsewhere(id=1, name="n"))
    del child.__dict__["id"]
    child.__dict__.pop("plain_ptr_id", None)
    return child


def load_whose_pk_changes() -> tuple[list[Any], Any]:
    """The pks a load asks for when another task changes the pk while the first answer is on its way, and
    the value it ends with."""
    plain = loaded_without_name()
    core: Any = load_core(plain, ["name"])
    first = next(core)
    plain.pk = 2
    second = core.send([loaded(Plain(pk=1, name="old"))])
    asked = [
        re.findall(r'"id" = (\d+)', str(request.queryset.query)) for request in (first, second)
    ]
    with contextlib.suppress(StopIteration):
        core.send([loaded(Plain(pk=2, name="new"))])
    return asked, plain.name


def publisher_without_its_name() -> Any:
    """Loaded with its country, so a save on its own database writes that field only."""
    publisher = saved(Publisher(pk=1, name="n", country="KR"))
    del publisher.__dict__["name"]
    return publisher


def new_restaurant() -> Any:
    return Restaurant(name="r", serves_pizza=True)


def new_noted(**values: Any) -> Any:
    return Noted(name="n", **values)


def uses_connection(how: str) -> Any:
    return UsesConnection(name=how)


def scope_calls() -> list[tuple[str, bool]]:
    return Noted._meta.get_field("count").calls  # ty: ignore[missing-attribute]


def states(objs: list[Any]) -> list[tuple[Any, bool, str | None]]:
    return [state(obj) for obj in objs]


def state(obj: Any) -> tuple[Any, bool, str | None]:
    return obj.pk, obj._state.adding, obj._state.db


class NotingValidator:
    changed: ClassVar[list[tuple[Any, Any]]] = []

    def password_changed(self, password: Any, user: Any) -> None:
        NotingValidator.changed.append((password, user.email))


def restaurant_with_a_cached_parent() -> Any:
    """A new restaurant that holds a ``Place`` object as its parent."""
    place = saved(Place(pk=1, name="p"))
    return Restaurant(place_ptr=place, name="r", serves_pizza=True)


def holds_its_parent(obj: Any) -> bool:
    return obj._meta.get_field("place_ptr").is_cached(obj)


# -- cancellation ------------------------------------------------------------------------------------
async def cancelled(env: CompileEnv, call: Awaitable[Any], *queued: Any) -> tuple[bool, list[str]]:
    """``call`` cancelled in its second statement: whether ``CancelledError`` came out, the statements."""
    env.default.queue(*queued)
    first = env.default.hold_statements()
    task = asyncio.ensure_future(call)
    await first.wait_entered()
    second = env.default.hold_statements()
    first.release()
    await second.wait_entered()
    task.cancel()
    (outcome,) = await asyncio.gather(task, return_exceptions=True)
    return isinstance(outcome, asyncio.CancelledError), _said(env)


# -- signals -----------------------------------------------------------------------------------------
@dataclass
class Received:
    events: list[tuple[str, int]] = field(default_factory=list)
    """Each receiver with the number of statements sent before it."""


@contextlib.contextmanager
def async_receivers(env: CompileEnv, sender: Any) -> Generator[Received]:
    received = Received()

    async def note(signal: Any, **named: Any) -> None:
        await asyncio.sleep(0)
        name = "pre_save" if signal is signals.pre_save else "post_save"
        received.events.append((name, len(env.default.statements)))

    signals.pre_save.connect(note, sender=sender)
    signals.post_save.connect(note, sender=sender)
    try:
        yield received
    finally:
        signals.pre_save.disconnect(note, sender=sender)
        signals.post_save.disconnect(note, sender=sender)


async def save_with_receivers(
    env: CompileEnv, obj: Any, *queued: Any, sender: Any = None
) -> list[tuple[str, int]]:
    """The receivers of ``sender`` (the object's class) that ran while ``obj`` was saved."""
    env.default.queue(*queued)
    with async_receivers(env, sender or type(obj)) as received:
        await asave(obj)
    return received.events


async def sends_without_receivers(env: CompileEnv, monkeypatch: Any) -> list[Any]:
    """The signals a save sends when nobody listens."""
    sent: list[Any] = []

    async def asend(self: Any, sender: Any, **named: Any) -> list[Any]:
        sent.append(self)
        return []

    monkeypatch.setattr(type(signals.pre_save), "asend", asend)
    env.default.queue(rows((7,)))
    await asave(new_plain())
    return sent


def auto_created_row() -> Any:
    """A row of the table Django creates for a many-to-many relation."""
    return Book.tags.through(book_id=1, tag_id=2)


def new_proxy() -> Any:
    return PlainProxy(name="n")


def restaurant_copy_without_serves_pizza() -> Any:
    restaurant = loaded(Restaurant(id=1, place_ptr_id=1, name="r"))
    restaurant.pk = None
    del restaurant.__dict__["serves_pizza"]
    return restaurant


def restaurant_with_a_pk() -> Any:
    return Restaurant(id=5, name="n", serves_pizza=True)


# -- acreate() and abulk_create() ---------------------------------------------------------------------
async def create_through(env: CompileEnv, entry: str) -> tuple[Any, bool, list[str]]:
    """``Publisher`` created through ``entry``: its pk, whether it raises on access to what is not
    loaded, the statements."""
    env.default.queue(rows((7,)))
    publisher = await CREATORS[entry]()
    return publisher.pk, publisher._state.fetch_mode is FETCH_RAISE_PEERS, _said(env)


CREATORS: dict[str, Callable[[], Awaitable[Any]]] = {
    "aq": lambda: aq(Publisher.objects).acreate(name="n", country="KR"),
    "aobjects": lambda: Publisher.aobjects.acreate(name="n", country="KR"),
    "chained": lambda: Publisher.aobjects.filter(country="KR").acreate(name="n", country="KR"),
}


async def create_related(
    env: CompileEnv, owner: Any, relation: str, *before: Any, method: str = "acreate", **values: Any
) -> tuple[list[list[str]], bool]:
    """``method`` through ``owner``'s related manager ``relation``, writes routed by the instance: the
    calls on ``default`` and on ``other``, and whether the owner still has what it prefetched. ``before``:
    the results of the statements before the INSERT."""
    env.default.queue(*before, rows((7,)))
    env.other.queue(*before, rows((7,)))
    with (
        isolated_content_type_cache(),
        override_settings(DATABASE_ROUTERS=[routers.WRITE_BY_INSTANCE_PATH]),
    ):
        cache_content_type(type(owner))
        manager = getattr(owner, relation)
        name = (
            getattr(manager, "prefetch_cache_name", None) or manager.field.remote_field.cache_name
        )
        prefetched = manager.model._base_manager.all()
        prefetched._result_cache = []
        owner._prefetched_objects_cache = {name: prefetched}
        await getattr(aq(manager), method)(**values)
    return [env.default.kinds(), env.other.kinds()], name in owner._prefetched_objects_cache


def named_owner(name: str) -> Any:
    """Loaded from the database the router writes it to."""
    return saved(Owner(pk=1, name=name, code="c"), alias="other" if name == "other" else "default")


def saved_book() -> Any:
    """Its comments are a generic relation."""
    return saved(Book(pk=1, title="t"))


def owner_without_a_code() -> Any:
    return saved(Owner(pk=1, name="n"))


def one_row_per_statement(monkeypatch: Any) -> None:
    """The backend takes one row per INSERT."""
    monkeypatch.setattr(DatabaseOperations, "bulk_batch_size", lambda self, fields, objs: 1)


def last_sql(env: CompileEnv) -> str:
    return env.default.statements[-1].sql or ""


def bulk(objs: Any, **options: Any) -> Awaitable[Any]:
    return aq(Plain.objects.all()).abulk_create(objs, **options)


def bulk_proxies(*names: str) -> Awaitable[Any]:
    return aq(PlainProxy.objects.all()).abulk_create([PlainProxy(name=name) for name in names])


def plains(*names: str) -> list[Any]:
    return [new_plain(name) for name in names]


def updates(method: str, /, *args: Any, **kwargs: Any) -> Awaitable[Any]:
    """``aq(Plain.objects.all()).<method>(...)``."""
    return getattr(aq(Plain.objects.all()), method)(*args, **kwargs)


def names(objs: list[Any]) -> list[str]:
    return [obj.name for obj in objs]


def duplicate() -> Exception:
    return IntegrityError("duplicate key")


def two_loaded_without_name() -> list[Any]:
    objs = [saved(Plain(pk=pk, name="n")) for pk in (1, 2)]
    for obj in objs:
        del obj.__dict__["name"]
    return objs


async def fetch_modes_of_the_results(env: CompileEnv) -> list[Any]:
    """The fetch mode of an object ``aget_or_create()`` found, of one it created and of one
    ``aupdate_or_create()`` created, through a QuerySet that was wrapped evaluated and keeps its own mode."""
    evaluated = Plain.objects.all()
    evaluated._result_cache = []
    env.default.queue([(1, "a")], [], rows((2,)), [], rows((3,)))
    found, _ = await aq(evaluated).aget_or_create(name="a")
    created, _ = await aq(evaluated).aget_or_create(name="b")
    put, _ = await aq(evaluated).aupdate_or_create(name="c")
    return [obj._state.fetch_mode for obj in (found, created, put)]


async def lookup_of_an_update_or_create(env: CompileEnv) -> str:
    """The SELECT of an ``aupdate_or_create()`` that finds its row."""
    env.default.queue([(1, "n")], count(1))
    await updates("aupdate_or_create", {"name": "m"}, name="n")
    texts = [statement.sql or "" for statement in env.default.statements]
    return next(sql for sql in texts if sql.startswith("SELECT"))


def bulk_update_batch(asked: int | None, allowed: int) -> tuple[int, list[str]]:
    """The batch size of a ``bulk_update()`` of ``name`` where the backend allows ``allowed`` objects, and
    the fields the backend was asked about."""
    asked_about: list[str] = []

    def bulk_batch_size(fields: Any, objs: Any) -> int:
        asked_about.extend(field.name for field in fields)
        return allowed

    connection = SimpleNamespace(
        ops=SimpleNamespace(bulk_batch_size=bulk_batch_size),
        features=SimpleNamespace(requires_casted_case_in_updates=False),
    )
    bulk = BulkUpdate(
        Plain.objects.all(), "default", tuple(plains("a")), [Plain._meta.get_field("name")], asked
    )
    return bulk_update_limits(bulk, connection)[0], asked_about


async def rows_after_an_update(env: CompileEnv) -> tuple[list[str], list[str], Any]:
    """The names an evaluated QuerySet's wrapper gives before and after ``aupdate()`` on it, and the
    fetch mode of the row read after it."""
    evaluated = Plain.objects.all()
    evaluated._result_cache = [saved(Plain(pk=1, name="old"))]
    wrapper = aq(evaluated)
    env.default.queue(count(1), [(1, "new")])
    before = names(await wrapper.alist())
    await wrapper.aupdate(name="new")
    after = await wrapper.alist()
    return before, names(after), after[0]._state.fetch_mode


async def rows_after_an_update_of_a_prefetched_relation(env: CompileEnv) -> list[list[str]]:
    """The names a prefetched manager's wrapper gives: ``all()`` before ``aupdate()``, then the wrapper itself
    and its ``all()`` after it, each from a query of its own."""
    owner = named_owner("n")
    cached = owner.by_code.all()
    cached._result_cache = [saved(cached.model(pk=1, name="old"))]
    owner._prefetched_objects_cache = {owner.by_code.field.remote_field.cache_name: cached}
    wrapper = aq(owner.by_code)
    before = names(await wrapper.all().alist())
    env.default.queue(count(1))
    await wrapper.aupdate(name="new")
    columns = len(cached.model._meta.concrete_fields)
    name = [f.attname for f in cached.model._meta.concrete_fields].index("name")
    env.default.queue([tuple("new" if n == name else 1 for n in range(columns))], [])
    return [before, names(await wrapper.alist()), names(await wrapper.all().alist())]


async def marked_put(env: CompileEnv) -> dict[str, Any]:
    """``aupdate_or_create()`` that finds a row of a model with its own ``asave()``: what that got."""
    env.default.queue([(1, "n")], count(1))
    found, _ = await aq(Marked.objects.all()).aupdate_or_create({"name": "m"}, pk=1)
    return found.given


async def marked_created(env: CompileEnv) -> tuple[str, dict[str, Any]]:
    """``acreate()`` of a model with its own ``asave()``: the name it set, what it was called with."""
    env.default.queue(rows((1,)))
    created = await aq(Marked.objects.all()).acreate(name="n")
    return created.name, created.given


async def marked_saved(env: CompileEnv, **options: Any) -> dict[str, Any]:
    """``asave(obj, **options)`` of such a model: what its ``asave()`` was called with."""
    env.default.queue(count(1))
    obj = saved(Marked(pk=1, name="n"))
    await asave(obj, **options)
    return obj.given


async def saved_to(env: CompileEnv, obj: Any, *queued: Any, **options: Any) -> list[list[str]]:
    """``asave(obj, **options)`` with ``queued`` on ``other``, writes routed there for an instance with that
    name: the calls on ``default`` and on ``other``."""
    env.other.queue(*queued)
    with override_settings(DATABASE_ROUTERS=[routers.WRITE_BY_INSTANCE_PATH]):
        await asave(obj, **options)
    return [env.default.kinds(), env.other.kinds()]


def rows_without_returning(model: Any, lastrowid: int) -> tuple[list[Any], list[str]]:
    """What a save reads back from a backend without ``INSERT ... RETURNING``, and the columns whose
    converters were asked for."""
    asked_for: list[str] = []

    def get_converters(columns: Any) -> dict[int, Any]:
        asked_for.extend(column.target.name for column in columns)
        return {}

    query = InsertQuery(model)
    query.objs = [model()]
    features = SimpleNamespace(
        can_return_rows_from_bulk_insert=False, can_return_columns_from_insert=False
    )
    compiler = SimpleNamespace(
        query=query,
        returning_fields=model._meta.db_returning_fields,
        connection=SimpleNamespace(features=features),
        get_converters=get_converters,
    )
    return returned_rows(compiler, None, lastrowid), asked_for


async def saved_in_a_block(obj: Any) -> None:
    async with async_atomic():
        await asave(obj)


# In 6.1 an async receiver runs in a task of its own, which may not use the connection of the block (ADR-0014
# Decision 4); later it is awaited in the task of the save.
A_QUERY_OF_A_RECEIVER = (
    (None, ["begin", "INSERT", "SELECT", "commit"])
    if AFTER_6_1
    else ("ConcurrentQueryError", ["begin", "INSERT", "rollback"])
)
"""The error and the statements of :func:`saved_in_a_block_with_a_querying_receiver`."""


async def saved_in_a_block_with_a_querying_receiver() -> None:
    async def receiver(**kwargs: Any) -> None:
        await aq(Plain.objects.all()).aexists()

    signals.post_save.connect(receiver, sender=Plain)
    try:
        await saved_in_a_block(new_plain())
    finally:
        signals.post_save.disconnect(receiver, sender=Plain)


async def query_after_a_failed_save(env: CompileEnv) -> tuple[str, str]:
    """In a block: the error of a failed ``asave()``, then the one of the next query."""
    env.default.queue(IntegrityError("no"))
    errors: list[str] = []
    with contextlib.suppress(TransactionManagementError):
        async with async_atomic():
            for call in (asave(new_plain()), aq(Plain.objects.all()).acount()):
                try:
                    await call
                except Exception as exc:
                    errors.append(type(exc).__name__)
    return errors[0], errors[1]


async def passwords_changed(env: CompileEnv) -> tuple[list[tuple[Any, Any]], Any]:
    """The validators' ``password_changed()`` calls of two saves of a user whose password was set once,
    and what is left on the instance."""
    env.default.queue(rows((1,)), count(1))
    member: Any = Member(email="m@example.com")
    member._password = "secret"  # what set_password() leaves
    NotingValidator.changed = []
    with override_settings(
        AUTH_PASSWORD_VALIDATORS=[{"NAME": f"{NotingValidator.__module__}.NotingValidator"}]
    ):
        await asave(member)
        await asave(member)
    return NotingValidator.changed, member._password


async def routed_saves(env: CompileEnv) -> tuple[list[str], list[str], str | None]:
    """Every kind of write under a router that writes to ``other``: the calls on each driver, the alias
    of the created object."""
    env.other.queue(
        *(rows((1,)), rows((2,)), rows((3,))),
        *(count(1), count(1), [(1, "n")], [(1, "n")], count(1)),
    )
    with override_settings(DATABASE_ROUTERS=[routers.WRITE_TO_OTHER_PATH]):
        await asave(new_plain())
        created = await aq(Plain.objects.all()).acreate(name="n")
        await bulk(plains("a"))
        await updates("aupdate", name="x")
        await updates("abulk_update", [loaded_plain()], ["name"])
        await updates("aget_or_create", name="n")
        await updates("aupdate_or_create", {"name": "m"}, name="n")
    return env.default.kinds(), env.other.kinds(), created._state.db
