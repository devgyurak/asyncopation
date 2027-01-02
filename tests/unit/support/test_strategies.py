import pytest
from hypothesis import find, given

from tests.support.select_related_cases import (
    every_root_path,
    root_path_columns,
    select_related_paths,
)
from tests.support.strategies import (
    ROOTS,
    ExpressionProjectionSpec,
    QuerySetSpec,
    RootedSelectSpec,
    ZooProjectionSpec,
    bare_spec,
    build_expression_projection,
    build_queryset,
    build_rooted_queryset,
    build_zoo_queryset,
    combined_read_queryset_specs,
    expected_deferred_loading,
    expected_iterable_class,
    expression_projection_specs,
    find_spec_with_combinator,
    find_uncombined_spec_ordered_by_extra,
    get_queryset_specs,
    has_extra_column,
    ordered_by_selected_columns,
    projected_specs,
    projection_iterable_class,
    queryset_specs,
    read_queryset_specs,
    root_row_count,
    rooted_select_related_specs,
    tie_break_is_present,
    window_start,
    zoo_projection_specs,
)


@given(spec=queryset_specs())
def test_build_queryset_applies_exactly_the_spec_annotations(spec: QuerySetSpec):
    # when
    qs = build_queryset(spec)
    # then
    assert tuple(sorted(qs.query.annotations)) == spec.annotations


@given(spec=queryset_specs())
def test_build_queryset_always_orders_by_pk_last(spec: QuerySetSpec):
    # when
    qs = build_queryset(spec)
    # then
    assert qs.query.order_by[-1] == "pk"


@given(spec=combined_read_queryset_specs())
def test_build_queryset_orders_a_combined_queryset_by_the_spec_terms_and_the_pk(
    spec: QuerySetSpec,
):
    # when
    qs = build_queryset(spec)
    # then
    assert tuple(qs.query.order_by) == (*spec.order_by, "pk")


@given(spec=queryset_specs())
def test_build_queryset_applies_the_spec_deferred_loading(spec: QuerySetSpec):
    # when
    qs = build_queryset(spec)
    # then
    assert qs.query.deferred_loading == expected_deferred_loading(spec)


@given(spec=projected_specs())
def test_projected_specs_have_a_projection_and_no_deferral(spec: QuerySetSpec):
    # when
    projection, deferred = spec.projection, spec.deferred
    # then
    assert projection is not None
    assert deferred is None


@given(spec=projected_specs())
def test_build_queryset_applies_the_spec_projection_iterable(spec: QuerySetSpec):
    # when
    qs = build_queryset(spec)
    # then
    assert qs._iterable_class is expected_iterable_class(spec)


@given(spec=projected_specs())
def test_projected_specs_order_a_projected_tag_name_totally(spec: QuerySetSpec):
    # when
    total = tie_break_is_present(spec)
    # then
    assert total


@given(spec=read_queryset_specs())
def test_read_queryset_specs_order_a_projected_tag_name_totally(spec: QuerySetSpec):
    # when
    total = tie_break_is_present(spec)
    # then
    assert total


@given(spec=combined_read_queryset_specs())
def test_combined_read_queryset_specs_order_a_projected_tag_name_totally(spec: QuerySetSpec):
    # when
    total = tie_break_is_present(spec)
    # then
    assert total


@given(spec=read_queryset_specs())
def test_build_queryset_applies_the_read_spec_distinct(spec: QuerySetSpec):
    # when
    qs = build_queryset(spec)
    # then
    assert qs.query.distinct is spec.distinct


@given(spec=read_queryset_specs())
def test_build_queryset_applies_the_read_spec_extra_select(spec: QuerySetSpec):
    # when
    qs = build_queryset(spec)
    # then
    assert has_extra_column(qs) is spec.extra


@given(spec=read_queryset_specs().filter(lambda spec: spec.window is None))
def test_build_queryset_applies_the_read_spec_none(spec: QuerySetSpec):
    # when
    qs = build_queryset(spec)
    # then
    assert qs.query.is_empty() is spec.none


@given(spec=read_queryset_specs())
def test_build_queryset_applies_the_read_spec_projection(spec: QuerySetSpec):
    # when
    qs = build_queryset(spec)
    # then
    assert (qs._fields is not None) is (spec.projection is not None)  # ty: ignore[missing-attribute] - missing from django-types


@given(spec=queryset_specs())
def test_queryset_specs_leave_the_read_dimensions_off(spec: QuerySetSpec):
    # when
    read_dimensions = (spec.distinct, spec.extra, spec.projection, spec.none, spec.combinator)
    # then
    assert read_dimensions == (False, False, None, False, None)


@given(spec=read_queryset_specs().filter(lambda spec: not spec.none))
def test_build_queryset_applies_the_read_spec_combinator(spec: QuerySetSpec):
    # when
    qs = build_queryset(spec)
    # then
    assert qs.query.combinator == spec.combinator


@given(spec=get_queryset_specs())
def test_get_queryset_specs_have_no_window_and_no_combinator(spec: QuerySetSpec):
    # when
    shape = (spec.window, spec.combinator)
    # then
    assert shape == (None, None)


@pytest.mark.parametrize("combinator", ["union", "intersection", "difference"])
def test_read_queryset_specs_draw_every_combinator(combinator):
    # when
    spec = find_spec_with_combinator(combinator)
    # then
    assert build_queryset(spec).query.combinator == combinator


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        pytest.param(
            bare_spec(("author__name", "title")),
            ("title",),
            id="a-related-column-is-not-selected",
        ),
        pytest.param(
            bare_spec(("extra_pages", "pk")),
            ("pk",),
            id="the-extra-select-is-not-selected",
        ),
        pytest.param(
            bare_spec(("-pages", "-title"), deferred=("only", ("title",))),
            ("-title",),
            id="only-keeps-the-listed-columns",
        ),
        pytest.param(
            bare_spec(("pages", "title", "price"), deferred=("defer", ("pages",))),
            ("title", "price"),
            id="defer-drops-the-listed-columns",
        ),
        pytest.param(
            bare_spec(("pk", "-pages"), deferred=("only", ("title",))),
            ("pk",),
            id="only-always-selects-the-pk",
        ),
        pytest.param(
            bare_spec(("-double_pages", "pages"), annotations=("double_pages",)),
            ("-double_pages", "pages"),
            id="an-annotation-is-selected",
        ),
        pytest.param(
            bare_spec(
                ("-double_pages", "-n_tags"),
                deferred=("only", ("title",)),
                annotations=("double_pages",),
            ),
            ("-double_pages",),
            id="only-keeps-the-annotations-of-the-spec",
        ),
        pytest.param(
            bare_spec(("pages", "title"), projection=("values", ("title",))),
            ("title",),
            id="a-projection-selects-only-its-fields",
        ),
        pytest.param(
            bare_spec(("pk", "pages"), projection=("values", ("title",))),
            ("pk",),
            id="a-projection-gains-the-pk",
        ),
        pytest.param(
            bare_spec(("-title", "tags__name"), projection=("values", ("title", "tags__name"))),
            ("-title", "tags__name"),
            id="a-projected-related-column-is-kept",
        ),
    ],
)
def test_ordered_by_selected_columns_keeps_exactly_the_selected_terms(spec, expected):
    # when
    ordered = ordered_by_selected_columns(spec)
    # then
    assert ordered.order_by == expected


@pytest.mark.parametrize(
    ("projection", "expected"),
    [
        pytest.param(("flat", ("title",)), ("values_list", ("title", "pk")), id="flat"),
        pytest.param(("values", ("title",)), ("values", ("title", "pk")), id="values"),
        pytest.param(
            ("named", ("title", "pages")), ("named", ("title", "pages", "pk")), id="named"
        ),
        pytest.param(("flat", ("pk",)), ("flat", ("pk",)), id="flat-with-the-pk"),
        pytest.param(("values", ("pages", "pk")), ("values", ("pages", "pk")), id="has-the-pk"),
        pytest.param(
            ("values", ("title", "tags__name")),
            ("values", ("title", "tags__name", "pk")),
            id="a-related-column-is-kept",
        ),
    ],
)
def test_ordered_by_selected_columns_gives_a_projection_the_pk(projection, expected):
    # when
    ordered = ordered_by_selected_columns(bare_spec((), projection=projection))
    # then
    assert ordered.projection == expected


def test_read_queryset_specs_without_a_combinator_keep_every_ordering_term():
    # when
    spec = find_uncombined_spec_ordered_by_extra()
    # then
    assert "extra_pages" in spec.order_by


@given(spec=combined_read_queryset_specs())
def test_read_queryset_specs_output_is_already_ordered_by_selected_columns(spec: QuerySetSpec):
    # when
    ordered = ordered_by_selected_columns(spec)
    # then
    assert ordered == spec


@given(spec=expression_projection_specs())
def test_build_expression_projection_applies_the_spec_iterable(spec: ExpressionProjectionSpec):
    # when
    qs = build_expression_projection(spec)
    # then
    assert qs._iterable_class is projection_iterable_class(spec.kind)


@given(spec=expression_projection_specs())
def test_build_expression_projection_always_orders_by_pk_last(spec: ExpressionProjectionSpec):
    # when
    qs = build_expression_projection(spec)
    # then
    assert qs.query.order_by[-1] == "pk"


@given(spec=expression_projection_specs())
def test_build_expression_projection_selects_every_field_and_expression(
    spec: ExpressionProjectionSpec,
):
    # when
    qs = build_expression_projection(spec)
    # then
    assert len(qs._fields) == len(spec.fields) + len(spec.expressions)  # ty: ignore[missing-attribute] - missing from django-types


@given(spec=zoo_projection_specs())
def test_build_zoo_queryset_selects_the_spec_fields(spec: ZooProjectionSpec):
    # when
    qs = build_zoo_queryset(spec)
    # then
    assert qs._fields == spec.projection[1]  # ty: ignore[missing-attribute] - missing from django-types


@given(spec=expression_projection_specs())
def test_expression_projection_specs_project_at_least_one_expression(
    spec: ExpressionProjectionSpec,
):
    # when
    count = len(spec.expressions)
    # then
    assert count >= 1


@given(spec=expression_projection_specs().filter(lambda spec: spec.kind == "flat"))
def test_expression_projection_specs_flatten_exactly_one_expression(
    spec: ExpressionProjectionSpec,
):
    # when
    shape = (len(spec.fields), len(spec.expressions))
    # then
    assert shape == (0, 1)


@given(spec=expression_projection_specs())
def test_expression_projection_specs_carry_no_deferral(spec: ExpressionProjectionSpec):
    # when
    deferred = spec.base.deferred
    # then
    assert deferred is None


@given(spec=zoo_projection_specs())
def test_build_zoo_queryset_applies_the_spec_iterable(spec: ZooProjectionSpec):
    # when
    qs = build_zoo_queryset(spec)
    # then
    assert qs._iterable_class is projection_iterable_class(spec.projection[0])


@given(spec=zoo_projection_specs())
def test_build_zoo_queryset_always_orders_by_pk_last(spec: ZooProjectionSpec):
    # when
    qs = build_zoo_queryset(spec)
    # then
    assert qs.query.order_by[-1] == "pk"


@given(spec=zoo_projection_specs().filter(lambda spec: spec.projection[0] == "flat"))
def test_zoo_projection_specs_flatten_exactly_one_field(spec: ZooProjectionSpec):
    # when
    size = len(spec.projection[1])
    # then
    assert size == 1


@given(spec=rooted_select_related_specs())
def test_build_rooted_queryset_always_orders_by_pk_last(spec: RootedSelectSpec):
    # when
    qs = build_rooted_queryset(spec)
    # then
    assert qs.query.order_by[-1] == "pk"


@given(spec=rooted_select_related_specs())
def test_build_rooted_queryset_selects_the_spec_relations(spec: RootedSelectSpec):
    # when
    qs = build_rooted_queryset(spec)
    # then
    assert set(spec.select_related) <= select_related_paths(qs)


@given(spec=rooted_select_related_specs())
def test_build_rooted_queryset_reads_the_spec_root(spec: RootedSelectSpec):
    # when
    qs = build_rooted_queryset(spec)
    # then
    assert qs.model is ROOTS[spec.root][0]


@given(spec=rooted_select_related_specs().filter(lambda spec: spec.window is not None))
def test_rooted_select_related_specs_start_a_window_on_a_seeded_row(spec: RootedSelectSpec):
    # when
    start = window_start(spec)
    # then
    assert start < root_row_count(spec.root)


@pytest.mark.parametrize("root", sorted(ROOTS))
def test_rooted_select_related_specs_draw_every_root(root):
    # when
    spec = find(rooted_select_related_specs(), lambda spec: spec.root == root)
    # then
    assert spec.root == root


@pytest.mark.parametrize(("root", "path"), every_root_path())
def test_every_rooted_select_related_path_compiles(root, path):
    # when
    columns = root_path_columns(root, path)
    # then: never fewer than the root's own (`Restaurant` -> `place_ptr` adds none: a multi-table
    # child already selects its parent's columns)
    assert columns >= root_path_columns(root, None)
