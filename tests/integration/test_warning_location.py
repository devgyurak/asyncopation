"""Where a deprecation warning raised while an `aq()` / `Model.aobjects` QuerySet is evaluated
points (#81). Accepted, not fixed (ADR-0006 Decision 2): Django attributes these warnings to the
first frame outside Django, which is our own compile or materialization code, not the caller.
These tests pin the file, not the line, so a change of the location shows up here. The
build-time cases are in `tests/unit/query/test_warning_location.py`."""

import pytest

from asyncopation import aq
from harness.catalog.models import FieldZoo
from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.deprecations import evaluation_locations, sync_evaluation_locations
from tests.support.legacy_models import BookOfLegacyAuthor, LegacyFromDbBook

DEPRECATED = "RemovedInDjango2028Warning"
FROM_DB_BINDING = "src/asyncopation/_django/query.py"
HERE = "tests/integration/test_warning_location.py"


@XFAIL_UNTIL_ASYNCMY
@pytest.mark.parametrize(
    "evaluate",
    [
        pytest.param(lambda: aq(FieldZoo.objects.filter(json=None)).alist(), id="aq-alist"),
        pytest.param(lambda: aq(FieldZoo.objects.filter(json=None)).afirst(), id="aq-afirst"),
        pytest.param(lambda: aq(FieldZoo.objects.filter(json=None)).acount(), id="aq-acount"),
        pytest.param(lambda: aq(FieldZoo.objects.filter(json=None)).aexists(), id="aq-aexists"),
        pytest.param(lambda: FieldZoo.aobjects.filter(json=None).alist(), id="aobjects-alist"),
    ],
)
async def test_json_exact_none_points_at_the_compile_step(async_env, evaluate):
    # when: the deprecated JSON-null meaning of `exact=None` warns while the SQL is compiled
    located = await evaluation_locations(evaluate)
    # then
    assert located == ((DEPRECATED, "src/asyncopation/engine/compiled.py"),)


@XFAIL_UNTIL_ASYNCMY
@pytest.mark.parametrize(
    "evaluate",
    [
        pytest.param(lambda: aq(LegacyFromDbBook.objects.order_by("pk")[:2]).alist(), id="aq"),
        pytest.param(lambda: LegacyFromDbBook.aobjects.all()[:2].alist(), id="aobjects"),
    ],
)
async def test_from_db_without_fetch_mode_points_at_the_from_db_binding(async_env, evaluate):
    # when: Django warns when the iterable binds a from_db() that does not accept fetch_mode
    located = await evaluation_locations(evaluate)
    # then
    assert located == ((DEPRECATED, FROM_DB_BINDING),)


@XFAIL_UNTIL_ASYNCMY
async def test_from_db_without_fetch_mode_of_a_related_model_points_at_the_from_db_binding(
    async_env,
):
    # when: the RelatedPopulator of select_related binds the related model's from_db()
    located = await evaluation_locations(
        lambda: aq(BookOfLegacyAuthor.objects.select_related("author").order_by("pk")[:2]).alist()
    )
    # then
    assert located == ((DEPRECATED, FROM_DB_BINDING),)


@pytest.mark.parametrize(
    "evaluate",
    [
        pytest.param(lambda: list(FieldZoo.objects.filter(json=None)), id="json-exact-none"),
        pytest.param(lambda: list(LegacyFromDbBook.objects.order_by("pk")[:2]), id="from-db"),
        pytest.param(
            lambda: list(BookOfLegacyAuthor.objects.select_related("author").order_by("pk")[:2]),
            id="related-from-db",
        ),
    ],
)
async def test_the_same_evaluation_on_the_sync_orm_points_at_the_caller(async_env, evaluate):
    # when
    located = await sync_evaluation_locations(evaluate)
    # then
    assert located == ((DEPRECATED, HERE),)
