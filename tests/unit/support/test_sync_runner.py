"""`run_core_sync` given a compile-only wrapper runs the core's synchronous stretches and its
`Compile` requests inside the wrapper's compile scope, as `run_core` does (review m5 of #22);
without one, the core sees Django's own connection. No statement is executed here."""

from tests.support.sync_runner_cases import compiled_with_a_wrapper, seen_in_the_stretch


def test_run_core_sync_given_a_wrapper_runs_the_core_inside_its_compile_scope(default_wrapper):
    # when
    is_wrapper, compile_only = seen_in_the_stretch(with_wrapper=True)
    # then
    assert (is_wrapper, compile_only) == (True, True)


def test_run_core_sync_without_a_wrapper_leaves_the_core_on_django_s_connection(default_wrapper):
    # when
    is_wrapper, compile_only = seen_in_the_stretch(with_wrapper=False)
    # then
    assert (is_wrapper, compile_only) == (False, False)


def test_run_core_sync_given_a_wrapper_compiles_on_it_and_restores_django_s_connection(
    default_wrapper,
):
    # when
    used, seen_after, restored = compiled_with_a_wrapper()
    # then
    assert (used, seen_after, restored) == (True, True, True)
