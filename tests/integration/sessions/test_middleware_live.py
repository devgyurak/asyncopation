"""Requests with a session of ours (ADR-0026 Decision 7): answered as Django answers them, without a thread."""

import pytest

from tests.support.sessions.requests import IN_THE_THREAD, cancelled_in_the_save, serve, served


@pytest.mark.parametrize("cookie", [True, False], ids=["with-a-cookie", "without-a-cookie"])
@pytest.mark.parametrize(
    "view",
    [
        "nothing",
        "read",
        "write",
        "mark",
        "write_and_fail",
        "expire_with_browser",
        "expire_soon",
        "new_key",
        "flush",
        "log_out_elsewhere",
    ],
)
async def test_a_request_is_answered_as_under_django_without_a_thread(session_env, view, cookie):
    # when
    ours, django_s = await served(view, cookie=cookie)
    # then
    assert ours.visible == django_s.visible
    assert ours.answer.error == ""


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param({"SESSION_SAVE_EVERY_REQUEST": True}, id="save-every-session"),
        pytest.param({"SESSION_EXPIRE_AT_BROWSER_CLOSE": True}, id="browser-session"),
        pytest.param(
            {"SESSION_COOKIE_SECURE": True, "SESSION_COOKIE_SAMESITE": "Strict"}, id="cookie"
        ),
    ],
)
@pytest.mark.parametrize("view", ["nothing", "read", "write", "flush"])
async def test_the_settings_of_the_session_apply_as_under_django(session_env, settings, view):
    # when
    ours, django_s = await served(view, **settings)
    # then
    assert ours.visible == django_s.visible


@pytest.mark.parametrize("view", ["read", "write", "mark", "new_key", "flush", "expire_soon"])
async def test_a_session_of_ours_needs_no_thread(session_env, view):
    # when
    ours, django_s = await served(view)
    # then
    assert ours.answer.hops == 0
    assert django_s.answer.hops > 0


async def test_a_session_that_was_deleted_meanwhile_is_refused(session_env):
    # when
    ours, _ = await served("log_out_elsewhere")
    # then
    assert ours.answer.messages[0]["status"] == 400
    assert ours.row is None


@pytest.mark.parametrize(
    ("view", "status"),
    [
        pytest.param("roll_back", 400, id="the-row-is-gone"),
        pytest.param("roll_back_and_flush", 200, id="flushed-afterwards"),
    ],
)
async def test_a_session_whose_block_was_rolled_back_needs_a_flush(session_env, view, status):
    # when
    ours = await serve("ours", view, store="plain", cookie=True)
    # then
    assert ours.answer.messages[0]["status"] == status
    assert ours.others == []


@pytest.mark.parametrize(
    ("store", "by", "in_thread"),
    [
        pytest.param("plain", None, False, id="our-store"),
        pytest.param("sync override", "sync", True, id="a-synchronous-override"),
        pytest.param("async override", "async", False, id="both-overrides"),
        pytest.param("model with a save()", "the model", True, id="a-model-with-a-save"),
        pytest.param("model as an attribute", "the model", True, id="a-model-as-an-attribute"),
        pytest.param("in front of an existing store", "sync", True, id="a-store-behind-ours"),
    ],
)
async def test_an_override_of_the_project_is_not_left_out(session_env, store, by, in_thread):
    # when
    ours, django_s = await served("write", store=store)
    # then
    assert ours.row[0].get("by") == by
    assert ours.answer.visible == django_s.answer.visible
    assert (ours.answer.hops > 0) == in_thread


@pytest.mark.parametrize("cookie", [True, False], ids=["with-a-cookie", "without-a-cookie"])
@pytest.mark.parametrize("view", sorted(IN_THE_THREAD))
async def test_what_uses_the_session_in_the_thread_is_saved_as_under_django(
    session_env, view, cookie
):
    # when
    ours, django_s = await served(view, cookie=cookie, **IN_THE_THREAD[view])
    # then
    assert ours.visible == django_s.visible
    assert ours.answer.messages[0]["status"] == 200


async def test_a_session_of_another_engine_on_the_request_is_saved_as_under_django(session_env):
    # when
    ours, django_s = await served("another_store")
    # then
    assert ours.visible == django_s.visible
    assert ours.answer.messages[0]["status"] == 200


async def test_a_request_that_is_cancelled_while_it_saves_changes_nothing(session_env):
    # when
    row, rows = await cancelled_in_the_save()
    # then: the old data, and a connection that works
    assert row[0] == {"k": "stored"}
    assert rows == 1
