"""User code that loads lazily while `aq()` or `afetch()` builds an instance runs before the
instance gets its fetch mode (`Model.from_db` sets it after `cls(*values)`): it sees `FETCH_ONE`
and takes Django's sync path, which raises `SynchronousOnlyOperation` on the event loop, where the
sync ORM queries (ADR-0010 Decision 1's mark, a known limitation)."""

from tests.support.watched_models import afetch_error, evaluation_error


async def test_a_lazy_load_while_aq_builds_an_instance_is_sync_only(async_env):
    # when
    error = await evaluation_error()
    # then: raised by the `post_init` handler's read
    assert error == ("SynchronousOnlyOperation", True)


async def test_a_lazy_load_while_afetch_builds_refresh_from_db_s_instance_is_sync_only(async_env):
    # when
    error = await afetch_error()
    # then: raised by the `post_init` handler's read
    assert error == ("SynchronousOnlyOperation", True)
