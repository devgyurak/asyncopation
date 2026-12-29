"""The session engine without a database (ADR-0026): what it takes from Django, and when it is saved on the loop."""

import logging
from types import SimpleNamespace
from unittest import mock

import pytest
from django.contrib.sessions.backends.db import SessionStore as DjangoStore
from django.contrib.sessions.models import Session
from django.db.models import signals
from django.utils import timezone

from asyncopation._django.middleware import is_code_of_django
from asyncopation._django.sessions import may_save_on_the_loop
from asyncopation.sessions import db as sessions_db
from asyncopation.sessions.db import SessionStore
from tests.support.lifecycle_scripts import run_isolated
from tests.support.passwords import marked_exception
from tests.support.sessions.engine import (
    ENGINE_WITHOUT_THE_APP,
    PROJECT_STORES,
    coroutines_with_a_thread,
    in_use,
    new_session,
    patched,
)
from tests.support.sessions.requests import receiver
from tests.support.sessions.site import STORES, ShortLived


def test_a_session_of_django_can_be_read_by_ours_and_the_other_way_round():
    # when
    ours = DjangoStore().decode(SessionStore().encode({"k": "v"}))
    django_s = SessionStore().decode(DjangoStore().encode({"k": "v"}))
    # then
    assert ours == django_s == {"k": "v"}


def test_no_async_method_of_the_store_uses_a_thread():
    # when
    left = coroutines_with_a_thread(SessionStore)
    # then: the check finds them in Django's store
    assert left == []
    assert "asave" in coroutines_with_a_thread(DjangoStore)


@pytest.mark.parametrize(("name", "expected"), sorted(PROJECT_STORES))
def test_a_store_is_saved_on_the_loop_only_when_it_is_ours(name, expected):
    # when
    on_the_loop = may_save_on_the_loop(in_use(PROJECT_STORES[name, expected]))
    # then
    assert on_the_loop is (
        name in ("our store", "both methods")
    )  # the second one is marked as ours


@pytest.mark.parametrize(("name", "expected"), sorted(PROJECT_STORES))
def test_a_test_that_rolls_back_leaves_no_method_of_a_store_out(name, expected):
    # when
    on_the_loop = may_save_on_the_loop(in_use(PROJECT_STORES[name, expected]), in_a_test=True)
    # then
    assert on_the_loop is expected


@pytest.mark.parametrize(
    "method", ["aload", "asave", "acreate", "adelete", "aflush", "aclear_expired"]
)
@pytest.mark.parametrize("name", ["pre_init", "post_init"])
async def test_an_async_receiver_of_a_new_instance_is_refused_with_its_name(name, method):
    # given
    session = SessionStore("k" * 32)
    # when
    with (
        receiver([], is_async=True, signal=getattr(signals, name)),
        pytest.raises(NotImplementedError) as refused,
    ):
        await getattr(session, method)()
    # then
    assert f"Session has an async receiver of {name}" in str(refused.value)


@pytest.mark.parametrize("method", ["asave", "acreate"])
async def test_a_refused_session_gets_no_key(method):
    # given
    session = SessionStore()
    # when
    with (
        receiver([], is_async=True, signal=signals.post_init),
        pytest.raises(NotImplementedError),
    ):
        await getattr(session, method)()
    # then: a later save would otherwise update a row that does not exist
    assert session.session_key is None


@pytest.mark.parametrize(
    ("file", "expected"),
    [
        ("/venv/site-packages/django/core/handlers/base.py", True),
        ("django/core/handlers/base.py", True),
        ("/project/mydjango/core/handlers/base.py", False),
        ("/project/shop/handlers.py", False),
    ],
)
def test_code_of_django_is_known_by_its_file(file, expected):
    # given
    code = compile("", file, "exec")
    # when
    known = is_code_of_django(code, "core/handlers/base.py")
    # then
    assert known is expected


@pytest.mark.parametrize("method", ["asave", "acreate"])
@pytest.mark.parametrize("store", ["model with a save()", "model with a save_base()"])
async def test_a_model_that_asave_refuses_gives_no_key(store, method):
    # given
    session = STORES[store]["ours"]()
    # when
    with pytest.raises(NotImplementedError):
        await getattr(session, method)()
    # then
    assert session.session_key is None


def test_a_manager_that_the_project_puts_on_django_s_model_is_not_left_out():
    # given
    session = SessionStore("k" * 32)
    # when
    with mock.patch.object(Session, "objects", ShortLived.objects):
        on_the_loop = may_save_on_the_loop(session)
    # then
    assert (on_the_loop, may_save_on_the_loop(session)) == (False, True)


def test_the_engine_is_imported_before_the_sessions_app_is_installed():
    # when
    ran = run_isolated(ENGINE_WITHOUT_THE_APP)
    # then
    assert (ran.stdout, ran.stderr) == ("SessionStore SessionStore False", "")


async def test_a_new_session_is_saved_on_the_loop():
    # when
    answer = await new_session(traced=False)
    # then
    assert answer.seen == [("asave", "loop")]
    assert answer.hops == 0


async def test_a_package_that_wraps_the_method_of_the_middleware_is_called():
    # when
    answer = await new_session(traced=True)
    # then: its function is synchronous, so all of it runs in the thread
    assert answer.seen == [("traced", "thread"), ("save", "thread")]


@pytest.mark.parametrize(
    ("how", "when", "expected"),
    [
        ("function", "before", "traced 200 save thread"),
        ("function", "after", "traced 200 save thread"),
        ("proxy", "before", "traced 200 save thread"),
        ("proxy", "after", "traced 200 save thread"),
        ("class", "before", "traced 200 save thread"),
        ("unrelated class", "before", "200 asave loop"),
        ("nothing", "before", "200 asave loop"),
    ],
)
def test_a_patch_of_the_middleware_is_called_whenever_it_was_made(how, when, expected):
    # when
    printed = patched(how, when)
    # then
    assert printed == expected


def test_the_time_is_the_one_that_a_test_sets():
    # when
    read = sessions_db.timezone
    # then: `mock.patch("django.utils.timezone.now")` applies, as with Django's store
    assert read is timezone


async def test_a_password_suspicious_operation_in_the_session_loader_logs_only_its_class(caplog):
    # given
    from django.core.exceptions import SuspiciousOperation

    session = SessionStore("k" * 32)
    error = await marked_exception(SuspiciousOperation("token-secret-value"))

    async def failing_aget(**kwargs):
        raise error

    fake = SimpleNamespace(aget=failing_aget)
    caplog.set_level(logging.WARNING, "django.security.SuspiciousOperation")
    # when
    with mock.patch.object(sessions_db, "aq", return_value=fake):
        await session._aget_session_from_db()
    # then
    assert session.session_key is None
    assert "token-secret-value" not in caplog.text
    assert "the password function failed with SuspiciousOperation" in caplog.text
