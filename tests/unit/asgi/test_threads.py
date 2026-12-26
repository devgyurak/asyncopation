"""Whether a request has a thread, where asgiref cannot tell (ADR-0018 Decision 4)."""

from types import SimpleNamespace
from unittest import mock

import asgiref
import pytest
from asgiref.sync import ThreadSensitiveContext, sync_to_async

from asyncopation._django import threads
from asyncopation._django.handler import ASGIHandler
from asyncopation._django.middleware import CsrfViewMiddleware


async def test_a_request_has_a_thread_once_synchronous_code_ran():
    # given
    async with ThreadSensitiveContext():
        # when
        before = threads.request_has_a_thread()
        await sync_to_async(str)()
        after = threads.request_has_a_thread()
    # then
    assert (before, after) == (False, True)


async def test_without_a_context_the_thread_of_the_process_is_used():
    # when: `handle()` called without `__call__`, as nobody should
    has_one = threads.request_has_a_thread()
    # then
    assert has_one


async def test_an_asgiref_that_does_not_tell_means_django_s_own_path():
    # given
    async with ThreadSensitiveContext():
        # when
        with mock.patch.object(threads, "_to_the_thread", SimpleNamespace()):
            has_one = threads.request_has_a_thread()
    # then
    assert has_one


async def test_a_release_of_asgiref_that_was_not_read_means_django_s_own_path():
    # given
    async with ThreadSensitiveContext():
        # when
        with mock.patch.object(asgiref, "__version__", "3.99.0"):
            has_one = threads.request_has_a_thread()
    # then
    assert has_one


@pytest.mark.parametrize("version", ["3.13.0", "3.14.0"])
async def test_a_request_without_synchronous_code_has_no_thread_with_each_release_that_was_read(
    version,
):
    # given
    async with ThreadSensitiveContext():
        # when
        with mock.patch.object(asgiref, "__version__", version):
            has_one = threads.request_has_a_thread()
    # then
    assert not has_one


def test_the_installed_asgiref_is_one_that_was_read():
    # when: after an upgrade, read `SyncToAsync.__call__` again and change `_READ`
    version = asgiref.__version__
    # then
    assert version.startswith(threads._READ)


def test_a_synchronous_chain_gets_the_method_as_it_is():
    # given
    process_view = CsrfViewMiddleware(mock.Mock()).process_view
    # when
    adapted = ASGIHandler.adapt_method_mode(mock.Mock(spec=ASGIHandler), False, process_view)
    # then
    assert adapted == process_view
