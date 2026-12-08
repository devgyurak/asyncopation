"""The helpers of `tests/support/transaction/unit_atomic.py` themselves: the frame probe sees a
frame that a local keeps alive (so its `alive is False` on the exit shapes means something), with
the cyclic GC off until it checks; every exit shape names a path of its own (with its error); and
an `observed-` shape runs the shape it names with an observer subscribed."""

import dataclasses

from tests.support.transaction.unit_atomic import (
    EXIT_ERRORS,
    EXIT_HOWS,
    EXIT_PATHS,
    LEAKING_SCENARIO,
    exit_error_leaves_the_block_frame_alive,
)


async def test_the_frame_probe_sees_a_frame_a_local_of_it_keeps_alive(execenv, monkeypatch):
    # when
    frame = await exit_error_leaves_the_block_frame_alive(
        execenv, monkeypatch, how=LEAKING_SCENARIO
    )
    # then
    assert frame.alive is True
    assert frame.error_type is ValueError
    assert frame.gc_off is True


def test_every_exit_shape_names_its_path():
    # when
    named = list(EXIT_PATHS)
    # then
    assert named == EXIT_HOWS


def test_no_two_exit_shapes_name_the_same_path_and_error():
    # when
    distinct = set(zip(EXIT_PATHS.values(), EXIT_ERRORS.values(), strict=True))
    # then
    assert len(distinct) == len(EXIT_PATHS)


async def test_an_observed_shape_runs_the_shape_it_names_with_an_observer(execenv, monkeypatch):
    # when
    observed = await exit_error_leaves_the_block_frame_alive(
        execenv, monkeypatch, how="observed-commit-lost"
    )
    # then
    assert dataclasses.replace(observed.path, events=()) == EXIT_PATHS["commit-lost"]
    assert len(observed.path.events) == 4
