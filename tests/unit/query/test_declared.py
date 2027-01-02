"""``declare()`` and ``Param`` before any I/O: what is accepted, refused and kept (ADR-0020)."""

import pytest
from django.db.models import F

from asyncopation import Param, aq, declare
from asyncopation._django import query as dq
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation._django.params import Notes
from harness.catalog.models import Author, Book
from tests.support.compile_scope import make_wrapper
from tests.support.declared import (
    ORDERED,
    PREPARED_WITH,
    REFUSED,
    REFUSED_AS_AN_EXPRESSION,
    REFUSED_ELSEWHERE,
    REFUSED_LATER,
    TENANTS,
    ZONED,
    ZONED_WITHOUT_PARAM,
    Label,
    WithJson,
    bound,
    compiled_by_threads,
    compiled_with,
    compilers_left,
    compilers_left_after_errors,
    compilers_of,
    empty_by_its_ordering,
    for_tenants,
    in_time_zones,
    noted_joins,
    value_is_left,
)

OLDER = 150000  # another server version, so another wrapper


@pytest.mark.parametrize("name", list(REFUSED))
def test_a_param_that_is_not_compared_with_a_column_is_refused_when_declared(name):
    # given
    queryset = REFUSED[name]()
    # when / then
    with pytest.raises(NotImplementedError, match="Param"):
        declare(queryset)


@pytest.mark.parametrize("name", list(REFUSED_AS_AN_EXPRESSION))
def test_a_comparison_written_as_an_expression_is_refused(name):
    # given: Django sends its value as it is, where filter(pages__gte=...) prepares it for the column
    queryset = REFUSED_AS_AN_EXPRESSION[name]()
    # when / then
    with pytest.raises(NotImplementedError, match="write the filter with a keyword"):
        declare(queryset)


@pytest.mark.parametrize("name", list(REFUSED_ELSEWHERE))
def test_a_param_outside_the_filters_is_refused_when_declared(name):
    # given
    queryset = REFUSED_ELSEWHERE[name]()
    # when / then
    with pytest.raises(NotImplementedError, match=r"a Param (can only|inside)"):
        declare(queryset)


@pytest.mark.parametrize("name", list(REFUSED_LATER))
def test_a_param_in_another_part_of_the_query_is_refused_when_compiled(name):
    # given
    query = declare(REFUSED_LATER[name]())
    # when / then
    with pytest.raises(NotImplementedError, match="has no value"):
        compiled_with(make_wrapper("default"), query, {})


async def test_a_param_outside_a_declared_query_has_no_value(compile_env):
    # when / then
    with pytest.raises(NotImplementedError, match=r"Param\('pk'\) has no value"):
        await aq(Book.objects.filter(pk=Param("pk"))).alist()


@pytest.mark.parametrize("name", ["", "two words", "1", 1, None])
def test_the_name_of_a_param_is_a_keyword(name):
    # when / then
    with pytest.raises(ValueError, match="takes a name"):
        Param(name)


@pytest.mark.parametrize("values", [{}, {"other": 1}, {"pk": 1, "other": 1}])
@pytest.mark.parametrize("method", ["alist", "aget", "afirst"])
async def test_the_values_are_those_of_the_params(method, values, no_sql):
    # given
    query = declare(Book.objects.filter(pk=Param("pk")))
    # when / then
    with pytest.raises(TypeError, match=r"catalog.Book with \['pk'\]> was called with"):
        await getattr(query, method)(**values)


@pytest.mark.parametrize(
    ("value", "error"),
    [
        pytest.param(None, ValueError, id="none"),
        pytest.param(Author(pk=1), TypeError, id="an-object"),
        pytest.param(Book.objects.all(), TypeError, id="a-queryset"),
        pytest.param(Param("pk"), TypeError, id="an-expression"),
    ],
)
async def test_a_value_that_makes_another_query_is_refused(value, error, no_sql):
    # given
    query = declare(Book.objects.filter(author=Param("pk")))
    # when / then
    with pytest.raises(error, match=r"^pk "):
        await query.aget(pk=value)


@pytest.mark.parametrize("values", [[{"text": ""}], [{"text": "a"}, {"text": ""}]])
def test_a_value_that_the_field_stores_as_null_is_refused(values):
    # given: also when the SQL is there already
    query = declare(Label.objects.filter(empty_is_null=Param("text")))
    # when / then
    with pytest.raises(ValueError, match="text is NULL"):
        compiled_with(make_wrapper("default"), query, *values)


def test_the_sql_is_kept_for_the_same_wrapper_only():
    # given
    query = declare(Book.objects.filter(pk=Param("pk")))
    # when
    first, second = compiled_with(make_wrapper("default"), query, {"pk": 1}, {"pk": 2})
    (other,) = compiled_with(make_wrapper("default", OLDER), query, {"pk": 3})
    # then
    assert second.compiler is first.compiler
    assert other.compiler is not first.compiler
    assert [first.params, second.params, other.params] == [(1,), (2,), (3,)]


def test_the_sql_is_kept_for_the_same_transaction_mode_only():
    # given
    wrapper = make_wrapper("default")
    query = declare(Book.objects.filter(pk=Param("pk")))
    # when
    (outside,) = compiled_with(wrapper, query, {"pk": 1})
    (inside,) = compiled_with(wrapper, query, {"pk": 1}, autocommit=False)
    # then
    assert inside.compiler is not outside.compiler


def test_the_sql_is_not_kept_when_a_field_writes_its_column():
    # given
    query = declare(Label.objects.filter(pk=Param("pk")))
    # when
    first, second = compiled_with(make_wrapper("default"), query, {"pk": 1}, {"pk": 2})
    # then
    assert second.compiler is not first.compiler


@pytest.mark.parametrize("name", [*ZONED, *ZONED_WITHOUT_PARAM])
def test_the_active_time_zone_is_the_one_of_each_evaluation(name):
    # when
    ours, expected = in_time_zones(make_wrapper("default"), name, ("UTC", "Asia/Seoul", "UTC"))
    # then
    assert ours == expected
    assert ours[0] != ours[1]


@pytest.mark.parametrize("name", list(TENANTS))
def test_the_code_of_a_project_s_field_runs_for_each_evaluation(name):
    # when
    ours, expected = for_tenants(make_wrapper("default"), name, ("one", "two", "one"))
    # then
    assert ours == expected
    assert ours[0] != ours[1]


@pytest.mark.parametrize("name", list(ORDERED))
def test_ordering_by_a_column_of_a_project_s_field_keeps_the_sql(name):
    # when
    compilers = compilers_of(name, evaluations=3)
    # then
    assert compilers == 1


def test_a_join_along_a_relation_of_the_project_is_noted_in_both_directions():
    # when
    noted = noted_joins()
    # then
    assert noted == {"own": True, "own-backwards": True, "django-s": False}


def test_the_sql_is_not_kept_when_the_project_encodes_a_constant():
    # given
    query = declare(WithJson.objects.filter(data={"a": 1}, pk=Param("pk")))
    # when
    first, second = compiled_with(make_wrapper("default"), query, {"pk": 1}, {"pk": 2})
    # then
    assert second.compiler is not first.compiler


def test_a_query_that_its_ordering_empties_gives_no_statement():
    # given
    query = declare(empty_by_its_ordering())
    # when
    first, second = compiled_with(make_wrapper("default"), query, {}, {})
    # then
    assert (first.kind, first.sql) == (second.kind, second.sql)
    assert not first.sql


def test_threads_can_share_a_declared_query():
    # when
    found, expected = compiled_by_threads(8, 40)
    # then
    assert found == expected


def test_a_value_goes_to_every_place_of_its_filter():
    # when
    params = bound("%s", (0, 2))
    # then
    assert params == (9, 2, 9)


def test_a_field_finds_the_same_connection_for_every_value():
    # given
    query = declare(Label.objects.filter(reads_connection=Param("text")).values("pk"))
    wrapper = make_wrapper("default")
    PREPARED_WITH.clear()
    # when
    first, second = compiled_with(wrapper, query, {"text": "a"}, {"text": "b"})
    # then
    assert [wrapper, wrapper] == PREPARED_WITH
    assert second.compiler is first.compiler
    assert second.params == ("b",)


def test_a_filter_that_compiles_to_other_sql_than_before_is_not_used():
    # when
    params = bound("UPPER(%s)", (0,))
    # then
    assert params is None


def test_a_statement_that_is_not_kept_needs_no_garbage_collector():
    # given
    query = declare(Label.objects.filter(pk=Param("pk")))
    # when
    left = compilers_left(query, {"pk": 1}, {"pk": 2})
    # then
    assert left == 0


def test_a_compilation_that_never_got_a_compiler_can_be_ended():
    # given
    notes = Notes()
    # when
    ended = notes.end()
    # then
    assert ended is None


def test_an_expression_without_a_type_is_django_s_to_refuse():
    # given: a text and a number, which Django only refuses where it needs the type
    query = declare(Book.objects.filter(pages=F("title") + F("pages"), pk=Param("pk")))
    # when
    first, second = compiled_with(make_wrapper("default"), query, {"pk": 1}, {"pk": 2})
    # then
    assert second.compiler is first.compiler


def test_a_compilation_that_raises_needs_no_garbage_collector():
    # given
    query = declare(Book.objects.select_for_update().filter(pk=Param("pk")))
    # when
    compilers, left = compilers_left_after_errors(query, {"pk": 1}, 3)
    # then
    assert (compilers, left) == (3, 0)


def test_the_kept_statement_does_not_hold_the_first_value():
    # given
    query = declare(Author.objects.filter(name=Param("name")))
    # when
    left = value_is_left(query, "name")
    # then
    assert left == (True, False)
    assert len(query._all._kept) == 1


async def test_a_queryset_that_only_alist_evaluates_can_be_declared(compile_env):
    # given: Django does not reorder a slice
    compile_env.default.queue([])
    query = declare(Label.objects.filter(pk__gt=Param("pk")).values("pk")[1:5])
    # when
    rows = await query.alist(pk=1)
    # then
    assert rows == []
    with pytest.raises(TypeError, match="once a slice has been taken"):
        await query.afirst(pk=1)


@pytest.mark.parametrize(
    ("queryset", "order", "limit"),
    [
        pytest.param(Label.objects.all(), '."id" ASC', " LIMIT 1", id="unordered"),
        pytest.param(Author.objects.order_by("name"), '."name" ASC', " LIMIT 1", id="ordered"),
    ],
)
def test_afirst_orders_by_the_key_and_reads_one_row(queryset, order, limit):
    # given
    query = declare(queryset)
    # when
    (compiled,) = compiled_with(make_wrapper("default"), query, {}, method="_first")
    # then
    assert compiled.sql.endswith(order + limit)


async def test_an_evaluated_queryset_is_declared_without_its_rows(compile_env):
    # given
    compile_env.default.queue([])
    queryset = aq(Book.objects.all())
    await queryset.alist()
    # when
    query = declare(queryset)
    # then
    assert dq.cached_result(query._all.queryset) is None


def test_a_queryset_with_an_iterable_of_the_project_is_refused():
    # given
    queryset = Book.objects.all()
    queryset._iterable_class = type("Own", (), {})  # ty: ignore[invalid-assignment] - deliberately not a BaseIterable
    # when / then
    with pytest.raises(NotImplementedError):
        declare(queryset)


def test_a_query_without_params_is_kept_too():
    # given
    query = declare(Book.objects.filter(pages__gt=100))
    # when
    first, second = compiled_with(make_wrapper("default"), query, {}, {})
    # then
    assert second.compiler is first.compiler
    assert second.params == (100,)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(lambda queryset: queryset, id="queryset"),
        pytest.param(aq, id="aq"),
        pytest.param(lambda queryset: Book.aobjects.filter(pk=Param("pk")), id="aobjects"),
    ],
)
def test_what_is_declared_is_a_copy_that_reads_nothing_on_attribute_access(source):
    # given
    queryset = Book.objects.filter(pk=Param("pk"))
    # when
    query = declare(source(queryset))
    # then
    assert query._all.queryset is not queryset
    assert query._all.queryset._fetch_mode is FETCH_RAISE_PEERS
    assert repr(query) == "<DeclaredQuery of catalog.Book with ['pk']>"


@pytest.mark.parametrize("value", [None, 1, Book, "books"])
def test_only_a_queryset_or_a_manager_can_be_declared(value):
    # when / then
    with pytest.raises(TypeError, match="takes a QuerySet or a Manager"):
        declare(value)


def test_params_with_one_name_are_equal():
    # when
    params = {Param("a"), Param("a"), Param("b")}
    # then
    assert len(params) == 2
    assert Param("a") != "a"
