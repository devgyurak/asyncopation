"""Tests of a project that uses ``RollbackTestCase``. Django's runner and pytest-django run this module in a process of
its own (``runs.py``); pytest does not collect it here."""

from __future__ import annotations

import asyncio
import unittest
from functools import partial
from typing import Any

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.db import connection
from django.test import TestCase, override_settings

import asyncopation
from asyncopation import aq, async_atomic, on_commit
from asyncopation.connection import registry
from asyncopation.connection.executor import current_executor
from asyncopation.testing import RollbackTestCase, assert_num_queries
from harness.catalog.models import Tag
from harness.settings import VENDOR

PREFIX = "rbc-"
_DATABASE = {
    "postgresql": "SELECT current_database()",
    "mysql": "SELECT DATABASE()",
    "mariadb": "SELECT DATABASE()",
    "oracle": "SELECT SYS_CONTEXT('USERENV', 'SESSION_USER') FROM DUAL",
}


async def names() -> list[str]:
    tags = await Tag.aobjects.filter(name__startswith=PREFIX).order_by("name").alist()
    return [tag.name.removeprefix(PREFIX) for tag in tags]


async def add(name: str) -> Tag:
    return await Tag.aobjects.acreate(name=PREFIX + name)


class Passing(RollbackTestCase):
    log: list[str]

    def setUp(self) -> None:
        self.log = []

    async def asyncSetUp(self) -> None:
        self.tag = await add("setup")

    async def asyncTearDown(self) -> None:
        assert "setup" in await names()
        self.tag = None

    async def test_sees_what_asyncsetup_wrote(self) -> None:
        assert await names() == ["setup"]

    async def test_starts_without_the_rows_of_another_test(self) -> None:
        await add("other")
        assert await names() == ["other", "setup"]

    async def test_runs_on_commit_hooks(self) -> None:
        async with assert_num_queries(3), async_atomic(durable=True):
            await on_commit(partial(self.log.append, "hook"))
            await add("block")
            assert self.log == []
        assert self.log == ["hook"]

    async def test_gather(self) -> None:
        await asyncio.gather(*(add(f"g{number}") for number in range(5)))
        assert len(await names()) == 6

    async def test_uses_the_test_database(self) -> None:
        rows = await current_executor("default").fetch_all(_DATABASE[VENDOR], None)
        expected = connection.settings_dict["USER" if VENDOR == "oracle" else "NAME"]
        assert rows[0][0].lower() == expected.lower()
        assert VENDOR == "oracle" or expected.startswith("test_")

    async def test_ends_a_task_that_was_left_running(self) -> None:
        async def forever() -> None:
            while True:
                await names()
                await asyncio.sleep(0)

        self.task = asyncio.create_task(forever())
        await asyncio.sleep(0.01)

    async def test_survives_the_lifespan_of_an_application(self) -> None:
        await asyncopation.setup()
        await add("started")
        await asyncopation.close()
        assert await names() == ["setup", "started"]

    @unittest.skip("on purpose")
    async def test_is_skipped(self) -> None:
        raise AssertionError


class Failing(RollbackTestCase):
    """Each test fails, and says why."""

    async def test_fails(self) -> None:
        await add("failed")
        assert await names() == []

    def test_is_synchronous(self) -> None:
        Tag.objects.create(name=PREFIX + "sync")

    async def test_counts_django_s_queries(self) -> None:
        with self.assertNumQueries(1):
            await names()

    async def test_captures_django_s_hooks(self) -> None:
        with self.captureOnCommitCallbacks(execute=True):
            await names()


class FactoryInSetUp(RollbackTestCase):
    def setUp(self) -> None:
        Tag.objects.create(name=PREFIX + "factory")

    async def test_never_runs(self) -> None:
        raise AssertionError


class FactoryInSetUpTestData(RollbackTestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        Tag.objects.create(name=PREFIX + "data")

    async def test_never_runs(self) -> None:
        raise AssertionError


@override_settings(
    ROOT_URLCONF="tests.support.sessions.site",
    MIDDLEWARE=["django.contrib.sessions.middleware.SessionMiddleware"],
    SESSION_ENGINE="asyncopation.sessions.db",
    AUTHENTICATION_BACKENDS=["asyncopation.auth.backends.ModelBackend"],
)
class WithASession(RollbackTestCase):
    async_client: Any  # missing from django-types

    async def _write_and_read(self) -> None:
        await self.async_client.get("/write/")
        assert (await self.async_client.get("/read/")).content == b"written"
        assert await aq(Session.objects.all()).acount() == 1

    async def test_of_a_request(self) -> None:
        await self._write_and_read()

    async def test_of_a_request_in_another_test(self) -> None:
        await self._write_and_read()

    async def test_of_a_login(self) -> None:
        user = await aq(User.objects).acreate(username="ann")
        await self.async_client.aforce_login(user)
        assert (await aq(User.objects).aget()).last_login is not None


class LeavesATask(RollbackTestCase):
    """Without a query in ``asyncTearDown()``, for which the task would have to wait."""

    async def test_that_is_in_a_statement(self) -> None:
        async def forever() -> None:
            while True:
                await add("left")
                await Tag.aobjects.filter(name=PREFIX + "left").adelete()

        self.task = asyncio.create_task(forever())
        await asyncio.sleep(0.02)

    async def test_that_is_in_a_block(self) -> None:
        opened = asyncio.Event()

        async def forever() -> None:
            async with async_atomic():
                await add("left")
                opened.set()
                await asyncio.Event().wait()

        self.task = asyncio.create_task(forever())
        await opened.wait()


@override_settings(TIME_ZONE="Asia/Seoul")
class InAnotherZone(RollbackTestCase):
    """The settings of the class are there before the first query, and gone after it."""

    async def test_uses_the_settings_of_the_class(self) -> None:
        await add("zone")
        assert await names() == ["zone"]
        assert registry.configs()["default"].time_zone == "Asia/Seoul"


class AfterThem(TestCase):
    """The connection of Django may write again, also after a class that failed to start."""

    def test_the_settings_of_a_class_are_gone(self) -> None:
        assert registry.configs()["default"].time_zone == settings.TIME_ZONE != "Asia/Seoul"

    def test_django_may_write(self) -> None:
        Tag.objects.create(name=PREFIX + "django")
        assert Tag.objects.filter(name=PREFIX + "django").exists()
