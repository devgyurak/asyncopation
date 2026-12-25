"""`aget_or_create()` and `aupdate_or_create()` beside another connection (#21)."""

from tests.support.writes.updates import (
    create_beside,
    get_or_create_at_once,
    update_waits_for_the_lock,
)


async def test_an_object_added_after_the_read_is_returned(write_env):
    # when
    is_the_other, created, count, statements = await create_beside("raced")
    # then
    assert (is_the_other, created, count) == (True, False, 1)
    assert statements == ["SELECT", "BEGIN", "INSERT", "ROLLBACK", "SELECT"]


async def test_concurrent_calls_create_one_object(write_env):
    # when
    created, objects, rows = await get_or_create_at_once("raced", tasks=8)
    # then
    assert (created, objects, rows) == (1, 1, 1)


async def test_aupdate_or_create_waits_for_the_lock_of_its_row(write_env):
    # when
    done_before_the_commit, returned_price, price, pages = await update_waits_for_the_lock()
    # then
    assert (done_before_the_commit, returned_price) == (False, 555)
    assert (price, pages) == (555, 777)
