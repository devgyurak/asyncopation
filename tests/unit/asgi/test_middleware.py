"""Django's middlewares on the event loop: what still goes to a thread, and what the project sees (ADR-0018)."""

from unittest import mock

import pytest
from django.http import HttpRequest

from asyncopation._django.middleware import SessionMiddleware
from tests.support.asgi.run import (
    DEFAULT_PROJECT,
    MIDDLEWARES,
    SESSIONS,
    answer,
    answers,
    traced_middlewares,
)
from tests.support.lifecycle_scripts import run_isolated

CSRF = "django.middleware.csrf.CsrfViewMiddleware"
MESSAGES = "django.contrib.messages.middleware.MessageMiddleware"


@pytest.mark.parametrize("middleware", MIDDLEWARES)
@pytest.mark.parametrize("name", ["missing", "append-slash", "broken", "form-with-token"])
async def test_one_middleware_answers_as_django_s(middleware, name):
    # when
    ours, django_s = await answers(name, [middleware])
    # then
    assert ours.visible == django_s.visible


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param({"SECURE_SSL_REDIRECT": True}, id="https-redirect"),
        pytest.param({"SECURE_REFERRER_POLICY": None}, id="no-referrer-policy"),
        pytest.param({"X_FRAME_OPTIONS": "SAMEORIGIN"}, id="frame-options"),
        pytest.param({"SECURE_CSP": {}}, id="no-content-security-policy"),
        pytest.param({"APPEND_SLASH": False}, id="no-append-slash"),
        pytest.param({"CSRF_USE_SESSIONS": True}, id="csrf-token-in-the-session"),
        pytest.param({"SESSION_SAVE_EVERY_REQUEST": True}, id="save-every-session"),
        pytest.param({"ALLOWED_HOSTS": ["example.com"]}, id="a-host-that-is-not-allowed"),
    ],
)
@pytest.mark.parametrize("name", ["plain", "append-slash", "session-write", "form-with-token"])
async def test_the_settings_of_a_middleware_apply_as_under_django(settings, name):
    # when
    ours, django_s = await answers(name, MIDDLEWARES, **settings)
    # then
    assert ours.visible == django_s.visible


@pytest.mark.parametrize(
    ("name", "middleware", "settings", "hops"),
    [
        pytest.param("form-with-token", [CSRF], {}, 2, id="the-csrf-check-of-a-form"),
        pytest.param("form-without-token", [CSRF], {}, 3, id="the-csrf-failure-view-and-its-log"),
        pytest.param("json-with-token", [CSRF], {}, 2, id="the-csrf-check-of-json"),
        pytest.param("exempt-post", [CSRF], {}, 0, id="a-view-without-the-csrf-check"),
        pytest.param(
            "plain",
            [SESSIONS, CSRF],
            {"CSRF_USE_SESSIONS": True},
            3,
            id="a-csrf-token-in-the-session",
        ),
        pytest.param("session-read", [SESSIONS], {}, 0, id="a-session-that-is-read"),
        pytest.param("session-write", [SESSIONS], {}, 2, id="a-session-that-is-written"),
        pytest.param(
            "plain", [SESSIONS], {"SESSION_SAVE_EVERY_REQUEST": True}, 2, id="every-session-saved"
        ),
        pytest.param(
            "plain",
            [SESSIONS],
            {"SESSION_ENGINE": "tests.support.asgi.run"},
            2,
            id="a-session-engine-with-its-own-init",
        ),
        pytest.param("message-add", [MESSAGES], {}, 2, id="a-message-that-is-added"),
        pytest.param("message-read", [MESSAGES], {}, 2, id="messages-that-are-read"),
        pytest.param(
            "plain",
            [MESSAGES],
            {"MESSAGE_STORAGE": "tests.support.asgi.run.BlockingMessages"},
            3,
            id="a-message-storage-of-the-project",
        ),
        pytest.param(
            "plain",
            ["tests.support.asgi.run.ProjectMiddleware"],
            {},
            2,
            id="a-subclass-of-the-project",
        ),
    ],
)
async def test_what_may_block_runs_in_a_thread_as_under_django(name, middleware, settings, hops):
    # when
    ours, django_s = await answers(name, middleware, **settings)
    # then
    assert ours.visible == django_s.visible
    assert ours.hops == hops


async def test_the_process_view_of_the_project_runs_in_a_thread():
    # when
    ours, django_s = await answers("plain", ["tests.support.asgi.run.ProjectView"])
    # then
    assert django_s.seen == [("project process_view", "thread")]
    assert ours.visible == django_s.visible


async def test_a_safe_request_is_marked_as_checked():
    # when
    ours, django_s = await answers("csrf-done", [CSRF])
    # then
    assert django_s.messages[1]["body"] == b"True"
    assert ours.visible == django_s.visible


@pytest.mark.parametrize("name", ["plain", "form-without-token", "form-with-token"])
async def test_a_package_may_wrap_the_methods_of_a_middleware(name):
    # when
    with traced_middlewares():
        ours, django_s = await answers(name, [CSRF])
    # then
    assert django_s.error == ""
    assert ours.visible == django_s.visible


@pytest.mark.parametrize("position", [0, 3, 7])
@pytest.mark.parametrize(
    "name", ["plain", "form-without-token", "form-with-token", "session-write"]
)
async def test_a_synchronous_middleware_among_them_changes_nothing(position, name):
    # given
    middleware = [
        *MIDDLEWARES[:position],
        "tests.support.asgi.run.SyncOnly",
        *MIDDLEWARES[position:],
    ]
    # when
    ours, django_s = await answers(name, middleware)
    # then
    assert ("synchronous middleware", "thread") in django_s.seen
    assert ours.visible == django_s.visible


async def test_a_form_post_checks_the_token():
    # when
    accepted = await answer("ours", "form-with-token", [CSRF])
    refused = await answer("ours", "form-without-token", [CSRF])
    # then
    assert accepted.messages[0]["status"] == 200
    assert refused.messages[0]["status"] == 403
    assert refused.seen == [("failure view", "thread")]


def test_the_middlewares_of_a_new_project_need_no_thread_and_its_security_checks_stay_on():
    # when
    ran = run_isolated(DEFAULT_PROJECT)
    # then: the same answer without a hop; W001-W003 would report a missing middleware
    assert ran.stdout.splitlines() == [
        "200 True 0 True",
        "['security.W004', 'security.W008', 'security.W009', 'security.W012', 'security.W016']",
    ]


def test_a_session_class_without_an_init_is_created_in_the_thread():
    # given
    middleware = SessionMiddleware(mock.AsyncMock())
    # when
    with mock.patch.object(middleware, "SessionStore", type("Store", (), {})):
        in_thread = middleware.in_thread_before(HttpRequest())
    # then
    assert in_thread
