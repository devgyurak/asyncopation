"""Our ASGI handler answers as Django's does, and starts a thread only when something needs one (ADR-0018)."""

import pytest
from django.conf import settings
from django.test import override_settings

from tests.support.asgi.run import (
    HANDLERS,
    MIDDLEWARES,
    RECEIVERS,
    REQUESTS,
    answer,
    answers,
    connected,
)

# Django's own warning about a file in an async response.
pytestmark = pytest.mark.filterwarnings("ignore:StreamingHttpResponse must consume:Warning")


@pytest.mark.parametrize("name", list(REQUESTS))
@pytest.mark.parametrize(
    "middleware", [pytest.param([], id="no-middleware"), pytest.param(MIDDLEWARES, id="all")]
)
async def test_the_answer_is_django_s(name, middleware):
    # when
    ours, django_s = await answers(name, middleware)
    # then: the messages, the error, and what of the project ran, on the loop or in a thread
    assert ours.visible == django_s.visible


@pytest.mark.parametrize("name", ["plain", "head", "options", "csrf-cookie", "bad-csrf-cookie"])
@pytest.mark.parametrize(
    "middleware", [pytest.param([], id="no-middleware"), pytest.param(MIDDLEWARES, id="all")]
)
async def test_an_async_view_needs_no_thread(name, middleware):
    # when
    ours, django_s = await answers(name, middleware)
    # then
    assert django_s.hops > 0
    assert ours.hops == 0


@pytest.mark.parametrize("name", ["form", "json-with-token"])
async def test_a_body_without_files_needs_no_thread_without_the_csrf_check(name):
    # when
    ours = await answer("ours", name)
    # then
    assert ours.hops == 0


@pytest.mark.parametrize(
    ("name", "hops"),
    [
        pytest.param("django-query", 2, id="a-query-of-django-s"),
        pytest.param("django-query-in-a-task", 2, id="a-query-of-django-s-in-a-task"),
        pytest.param("django-connect", 2, id="a-connection-of-django-s"),
        pytest.param("django-open-connection", 2, id="a-query-on-an-open-connection"),
        pytest.param("cached", 2, id="a-cache-that-has-to-be-closed"),
        pytest.param("stream", 1, id="a-streaming-response"),
        pytest.param("file", 2, id="a-file"),
        pytest.param("closing-response", 1, id="a-response-class-with-its-own-close"),
        pytest.param("patched-response", 1, id="a-response-with-a-replaced-close"),
        pytest.param("with-closer", 1, id="a-response-with-something-to-close"),
        pytest.param("upload", 1, id="an-uploaded-file"),
    ],
)
async def test_what_may_block_is_closed_in_a_thread(name, hops):
    # when
    ours = await answer("ours", name)
    # then: the view's own hop, if it has one, and Django's `response.close()`
    assert ours.hops == hops


@pytest.mark.parametrize("receiver", list(RECEIVERS))
@pytest.mark.parametrize("name", ["plain", "disconnect-later"])
async def test_a_receiver_of_the_project_is_called_as_by_django(receiver, name):
    # when
    with connected(receiver):
        ours, django_s = await answers(name)
    # then
    assert django_s.seen != []
    assert ours.visible == django_s.visible


async def test_the_response_and_the_request_are_closed_and_the_urlconf_is_reset():
    # when
    ours = await answer("ours", "plain")
    # then
    assert ours.hops == 0
    assert ours.closed == ["request", (True, [])]
    assert ours.urlconf is None


async def test_the_setting_is_what_the_project_wrote_after_loading():
    # when
    with override_settings(MIDDLEWARE=MIDDLEWARES):
        HANDLERS["ours"]()
        after = settings.MIDDLEWARE
    # then
    assert after is MIDDLEWARES


async def test_the_setting_is_put_back_when_a_middleware_does_not_load():
    # given
    broken = [*MIDDLEWARES, "tests.support.asgi.site.no_such_middleware"]
    # when
    with override_settings(MIDDLEWARE=broken):
        with pytest.raises(ImportError):
            HANDLERS["ours"]()
        after = settings.MIDDLEWARE
    # then
    assert after is broken
