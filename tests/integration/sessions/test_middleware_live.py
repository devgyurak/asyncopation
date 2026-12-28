"""Requests with a session of ours (ADR-0026 Decision 7): answered as Django answers them, without a thread."""

import pytest
from django.db.models.signals import post_init, pre_init

from tests.support.sessions.requests import (
    IN_THE_THREAD,
    cancelled_in_the_save,
    receiver,
    routed,
    serve,
    served,
    with_a_synchronous_one,
)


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
    ("view", "status", "in_the_row", "varies"),
    [
        pytest.param("roll_back", 400, "stored", False, id="the-new-row-is-gone"),
        pytest.param("roll_back_and_reopen", 200, "stored", True, id="opened-again"),
        pytest.param("roll_back_a_change", 200, "changed", True, id="the-row-was-there-before"),
    ],
)
async def test_a_session_after_a_rollback_is_what_the_guide_says(
    session_env, view, status, in_the_row, varies
):
    # when
    ours = await serve("ours", view, store="plain", cookie=True)
    # then
    assert ours.answer.messages[0]["status"] == status
    assert ours.row[0] == {"k": in_the_row}
    assert ours.others == []
    assert ((b"Vary", b"Cookie") in ours.answer.messages[0]["headers"]) is varies


@pytest.mark.parametrize(
    ("store", "by", "in_thread"),
    [
        pytest.param("plain", None, False, id="our-store"),
        pytest.param("sync override", "sync", True, id="a-synchronous-override"),
        pytest.param("async override", "sync", True, id="both-overrides"),
        pytest.param("model with a save()", "the model", True, id="a-model-with-a-save"),
        pytest.param("model as an attribute", "the model", True, id="a-model-as-an-attribute"),
        pytest.param("model with a save_base()", "save_base", True, id="a-model-with-a-save_base"),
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


@pytest.mark.parametrize("cookie", [True, False], ids=["with-a-cookie", "without-a-cookie"])
@pytest.mark.parametrize("view", ["write_in_a_thread", "expire_soon", "write_and_fail"])
@pytest.mark.parametrize(
    "store", ["expiry in two classes", "age from the database", "model from the database"]
)
async def test_a_method_of_the_project_that_may_block_runs_as_under_django(
    session_env, store, view, cookie
):
    # when
    ours, django_s = await served(view, store=store, cookie=cookie)
    # then
    assert ours.visible == django_s.visible


@pytest.mark.parametrize("cookie", [True, False], ids=["with-a-cookie", "without-a-cookie"])
@pytest.mark.parametrize(
    "store", ["model of a function", "model of the instance", "model of the class"]
)
async def test_a_session_with_a_model_of_the_project_is_saved_in_the_thread(
    session_env, store, cookie
):
    # when
    ours, django_s = await served("write", store=store, cookie=cookie)
    # then
    assert ours.visible == django_s.visible
    assert ours.answer.hops > 0


@pytest.mark.parametrize("view", ["nothing", "write", "write_and_fail"])
async def test_the_model_of_the_project_is_not_asked_for_on_the_loop(session_env, view):
    # when: the session is new, so that the view reads no row
    ours, django_s = await served(
        view, store="model not on the loop", cookie=False, SESSION_SAVE_EVERY_REQUEST=True
    )
    # then
    assert ours.visible == django_s.visible
    assert ours.answer.error == ""


@pytest.mark.parametrize("store", ["model with a manager", "model on the instance"])
async def test_a_manager_of_the_project_reads_a_session_that_the_view_did_not(session_env, store):
    # when
    ours, django_s = await served("nothing", store=store, SESSION_SAVE_EVERY_REQUEST=True)
    # then
    assert ours.visible == django_s.visible
    assert "Max-Age=60" in str(ours.answer.cookies)


@pytest.mark.parametrize("is_async", [False, True], ids=["synchronous", "async"])
@pytest.mark.parametrize(
    ("fails", "expected", "in_the_row"),
    [(False, [("committed", True)], "written"), (True, [], "stored")],
    ids=["returns", "raises"],
)
async def test_a_receiver_of_the_project_runs_in_the_transaction_of_the_save(
    session_env, is_async, fails, expected, in_the_row
):
    # given
    seen = []
    # when
    ours = await serve(
        "ours",
        "write",
        store="plain",
        cookie=True,
        during=receiver(seen, is_async=is_async, fails=fails),
    )
    # then: Django's `on_commit()` waits for the session, and is dropped with it
    assert seen == expected
    assert ours.answer.hops > 0
    assert ours.row[0] == {"k": in_the_row}


@pytest.mark.parametrize("signal", [pre_init, post_init], ids=["pre_init", "post_init"])
async def test_an_async_receiver_of_a_new_instance_runs_in_the_thread(session_env, signal):
    # given
    seen = []
    # when: the session is new, so that the view reads no row
    ours = await serve(
        "ours",
        "write",
        store="plain",
        cookie=False,
        during=receiver(seen, is_async=True, signal=signal),
    )
    # then
    assert ours.answer.messages[0]["status"] == 200
    assert seen == [("committed", False)]


async def test_a_serializer_of_the_project_does_not_empty_a_session(session_env):
    # when
    ours, django_s = await served(
        "nothing",
        SESSION_SAVE_EVERY_REQUEST=True,
        SESSION_SERIALIZER="tests.support.sessions.site.NotOnTheLoop",
    )
    # then
    assert ours.visible == django_s.visible
    assert ours.row[0] == {"k": "stored"}


@pytest.mark.parametrize("store", ["asked in the thread", "without django's init"])
async def test_an_unusual_engine_answers_a_view_without_a_session(session_env, store):
    # when
    ours, django_s = await served("nothing", store=store)
    # then
    assert ours.visible == django_s.visible
    assert ours.answer.messages[0]["status"] == 200


@pytest.mark.parametrize("inside", [True, False], ids=["inside", "outside"])
async def test_a_synchronous_middleware_beside_the_session_changes_nothing(session_env, inside):
    # when
    ours, django_s = await served("write", MIDDLEWARE=with_a_synchronous_one(inside=inside))
    # then
    assert ours.visible == django_s.visible
    assert ours.read_next == "written"


async def test_the_router_is_asked_for_the_model_of_the_store(session_env):
    # when
    asked = await routed()
    # then
    assert asked["ours"] == asked["django"] == ("Session", "Proxied")


@pytest.mark.parametrize(
    ("view", "cookie", "expected"),
    [
        ("write", True, "written"),
        ("write", False, "written"),
        ("new_key", True, "stored"),
        ("new_key", False, "None"),
        ("expire_soon", True, "stored"),
        ("expire_soon", False, "None"),
    ],
)
async def test_the_next_request_reads_the_session_with_the_cookie(
    session_env, view, cookie, expected
):
    # when
    ours, django_s = await served(view, cookie=cookie)
    # then
    assert ours.read_next == django_s.read_next == expected
    assert ours.expires == django_s.expires != ""


async def test_a_client_that_disconnects_before_the_commit_changes_nothing(session_env):
    # when
    row, rows = await cancelled_in_the_save()
    # then: the old data, and a connection that works
    assert row[0] == {"k": "stored"}
    assert rows == 1
