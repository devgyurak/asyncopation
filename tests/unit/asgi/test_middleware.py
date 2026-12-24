"""Django's middlewares on the event loop: what still goes to a thread, and what the project sees (ADR-0018)."""

import pytest

from tests.support.asgi.run import DEFAULT_PROJECT, MIDDLEWARES, SESSIONS, answer, answers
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
        pytest.param("form-with-token", [CSRF], {}, 1, id="the-csrf-check-of-a-form"),
        pytest.param("form-without-token", [CSRF], {}, 2, id="the-csrf-failure-view-and-its-log"),
        pytest.param("json-with-token", [CSRF], {}, 1, id="the-csrf-check-of-json"),
        pytest.param(
            "plain",
            [SESSIONS, CSRF],
            {"CSRF_USE_SESSIONS": True},
            3,
            id="a-csrf-token-in-the-session",
        ),
        pytest.param("session-read", [SESSIONS], {}, 0, id="a-session-that-is-read"),
        pytest.param("session-write", [SESSIONS], {}, 1, id="a-session-that-is-written"),
        pytest.param(
            "plain", [SESSIONS], {"SESSION_SAVE_EVERY_REQUEST": True}, 1, id="every-session-saved"
        ),
        pytest.param("message-add", [MESSAGES], {}, 1, id="a-message-that-is-added"),
        pytest.param("message-read", [MESSAGES], {}, 1, id="messages-that-are-read"),
        pytest.param(
            "plain",
            [MESSAGES],
            {"MESSAGE_STORAGE": "tests.support.asgi.run.BlockingMessages"},
            1,
            id="a-message-storage-with-its-own-update",
        ),
        pytest.param(
            "plain",
            ["tests.support.asgi.run.ProjectMiddleware"],
            {},
            1,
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
