"""Our ASGI handler answers as Django's does, and starts a thread only when something needs one (ADR-0018)."""

import pytest
from django.conf import settings
from django.core.handlers.asgi import ASGIHandler as DjangoHandler
from django.test import override_settings

from asyncopation._django.middleware import NATIVE
from tests.support.asgi.loading import (
    OTHERS,
    WITH_COUNTED,
    Reads,
    loaded_with,
    made,
    put_back_meanwhile,
    read_before,
    set_by_the_project,
)
from tests.support.asgi.run import (
    HANDLERS,
    HOSTS,
    MIDDLEWARES,
    RECEIVERS,
    REQUESTS,
    answer,
    answers,
    connected,
    second_answers,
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
        pytest.param("sync-view", 2, id="a-synchronous-view"),
        pytest.param("django-query", 2, id="a-query-of-django-s"),
        pytest.param("django-query-in-a-task", 2, id="a-query-of-django-s-in-a-task"),
        pytest.param("django-connect", 2, id="a-connection-of-django-s"),
        pytest.param("django-failed-connect", 2, id="a-connection-whose-connect-failed"),
        pytest.param("django-open-connection", 2, id="a-query-on-an-open-connection"),
        pytest.param("cached", 2, id="a-cache-that-has-to-be-closed"),
        pytest.param("open-cache", 1, id="a-cache-with-its-own-close"),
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


async def test_a_large_body_is_a_file_that_is_closed_in_a_thread():
    # when
    in_memory = await answer("ours", "large-body")
    on_disk = await answer("ours", "large-body", FILE_UPLOAD_MAX_MEMORY_SIZE=10)
    # then
    assert (in_memory.hops, on_disk.hops) == (0, 1)


@pytest.mark.parametrize("request_name", ["plain", "disconnect-later"])
@pytest.mark.parametrize("receiver", ["started-sync", "finished-sync"])
async def test_a_receiver_connected_for_django_s_handler_is_called(receiver, request_name):
    # when
    with connected(receiver, sender=DjangoHandler):
        ours, django_s = await answers(request_name)
    # then
    assert django_s.seen != []
    assert ours.visible == django_s.visible


async def test_a_receiver_of_the_project_is_called_for_a_request_that_cannot_be_read():
    # when
    with connected("finished-sync"):
        ours, django_s = await answers("bad-query-string")
    # then
    assert django_s.messages[0]["status"] == 400
    assert django_s.seen != []
    assert ours.visible == django_s.visible


async def test_a_request_that_cannot_be_read_needs_no_thread():
    # when
    ours = await answer("ours", "bad-query-string")
    # then
    assert ours.messages[0]["status"] == 400
    assert ours.hops == 0


async def test_a_request_that_fails_to_close_is_ignored():
    # when
    ours, django_s = await answers("broken-request-close")
    # then
    assert ours.hops == 0
    assert ours.error == ""
    assert ours.visible == django_s.visible


@pytest.mark.parametrize("host", list(HOSTS))
async def test_a_thread_that_requests_share_is_looked_after_as_by_django(host):
    # given: a host in which the connection of an earlier request may still be open
    # when
    ours, django_s = await second_answers(host, "sync-view")
    # then: the receivers of both signals run
    assert django_s.hops == 2
    assert ours.hops == 2


async def test_the_response_and_the_request_are_closed_and_the_urlconf_is_reset():
    # when
    ours = await answer("ours", "plain")
    # then
    assert ours.hops == 0
    assert ours.closed == ["request", (True, [])]
    assert ours.urlconf is None


@pytest.mark.parametrize("kind", [list, tuple])
@pytest.mark.parametrize("inside", ["nothing", "django", "ours"])
def test_only_our_handler_reads_our_middlewares(inside, kind):
    # when
    loading = loaded_with(inside, kind)
    # then: also when a middleware makes a handler of its own while ours loads
    assert loading.by["ours"] == loading.expected
    assert loading.inner == loading.expected_inner
    assert loading.setting_meanwhile == loading.written
    assert loading.setting_afterwards is loading.written


def test_a_handler_of_the_project_reads_what_it_wrote_while_it_loads():
    # when
    with override_settings(MIDDLEWARE=MIDDLEWARES):
        Reads()
    # then
    assert Reads.read == MIDDLEWARES[::-1] * 2


@pytest.mark.parametrize("times", [0, 1, 2])
def test_a_handler_loads_again_when_another_put_the_setting_back(times):
    # when
    loaded, calls, afterwards = put_back_meanwhile(times)
    # then
    assert loaded[1:] == list(map(NATIVE.get, MIDDLEWARES[::-1]))
    assert calls == times + 1
    assert made == ["once"]
    assert afterwards is WITH_COUNTED


def test_a_handler_that_is_always_disturbed_stops_loading():
    # when
    with pytest.warns(RuntimeWarning, match="Django's middlewares"):
        loaded, calls, _ = put_back_meanwhile(1000)
    # then: Django's own classes, which are slower
    assert loaded == WITH_COUNTED[::-1]
    assert (calls, made) == (10, ["once"])


def test_a_setting_that_the_project_makes_while_it_loads_is_kept():
    # when
    calls, afterwards = set_by_the_project()
    # then
    assert (calls, afterwards) == (1, OTHERS)


@pytest.mark.parametrize("whose", ["the package", "a handler of Django"])
def test_a_read_of_the_setting_before_ours_gets_what_the_project_wrote(whose):
    # when
    read, loaded = read_before(whose)
    # then
    assert read == MIDDLEWARES[::-1]
    assert loaded == list(map(NATIVE.get, read))


async def test_the_setting_is_what_the_project_wrote_when_a_middleware_does_not_load():
    # given
    broken = [*MIDDLEWARES, "tests.support.asgi.site.no_such_middleware"]
    # when
    with override_settings(MIDDLEWARE=broken):
        with pytest.raises(ImportError):
            HANDLERS["ours"]()
        after = settings.MIDDLEWARE
        read = list(reversed(after))
    # then
    assert after == broken
    assert read == broken[::-1]
