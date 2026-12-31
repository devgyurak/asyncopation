"""Logins and the requests after them, on our connections (ADR-0026 Decisions 2 and 4)."""

import pytest

from tests.support.auth.processes import DJANGO_S, OURS
from tests.support.auth.site import (
    CLIENT_LOGINS,
    both_logins,
    cancelled_login,
    client_login_whose_write_fails,
    columns_of_a_login,
    in_a_test,
    last_login_of,
    logged_in,
    login_inside_a_login,
    login_with_a_receiver_that_fails,
    login_with_the_receiver_disconnected,
    login_without_a_backend,
    logins_of_nobody,
    number_of_sessions,
    refused_login,
    set_password_of,
    visit,
)


@pytest.mark.parametrize("before", [None, "guest", "ann", "off"])
async def test_a_login_leaves_what_django_s_leaves(users, before):
    # when
    ours, django_s = await both_logins(before, OURS)
    # then
    assert ours == django_s
    assert ours.has_last_login
    assert ours.signals == [("User", "ann")]


async def test_a_login_without_a_backend_is_an_error_as_in_django(users):
    # when
    ours, django_s = await login_without_a_backend()
    # then
    assert ours == django_s
    assert ours[1] is None


@pytest.mark.parametrize("lazy", [False, True])
async def test_a_login_writes_one_column_of_the_user(users, lazy):
    # when
    columns = await columns_of_a_login(lazy=lazy)
    # then
    assert columns == [["last_login"]]


async def test_another_login_inside_a_login_is_not_left_to_it(users):
    # when
    updates = await login_inside_a_login()
    # then
    assert updates == 1


async def test_a_user_that_cannot_be_saved_is_refused_before_the_login(users):
    # when
    error, data, sessions = await refused_login()
    # then
    assert "alogin() of a SavesInSync: the model overrides save()" in error
    assert (data, sessions) == ({}, 0)


async def test_the_last_login_is_not_written_when_a_receiver_fails(users):
    # when
    raised, last_login = await login_with_a_receiver_that_fails()
    # then
    assert (raised, last_login) == ("a receiver of the project", None)


@pytest.mark.parametrize("how", ["a block", "a test"])
async def test_a_cancelled_login_leaves_nothing(users, how):
    # when
    last_login, was_cancelled = await cancelled_login(how)
    # then
    assert (last_login, was_cancelled) == (None, True)


async def test_a_login_of_nobody_is_django_s_error(users):
    # when
    none, django_s_none, anonymous, django_s_anonymous = await logins_of_nobody()
    # then
    assert none == django_s_none
    assert anonymous == django_s_anonymous


async def test_a_project_can_disconnect_the_receiver(users):
    # when
    last_login = await login_with_the_receiver_disconnected()
    # then
    assert last_login is None


@pytest.mark.parametrize("view", ["me", "permissions"])
async def test_a_request_of_a_user_needs_no_thread(users, view):
    # given
    key = await logged_in("member")
    # when
    seen = await visit(view, key)
    # then
    expected = {
        "me": "member",
        "permissions": "catalog.add_book,catalog.change_book,catalog.view_book",
    }
    assert seen.body == expected[view]
    assert seen.answer.hops == 0


async def test_a_login_in_a_view_is_seen_by_the_next_request(users):
    # when
    first = await visit("login")
    second = await visit("me", first.key)
    third = await visit("logout", first.key)
    # then
    assert (first.body, second.body, third.body) == ("old", "old", "bye")
    assert third.key == ""
    assert await last_login_of("old") is not None
    assert await number_of_sessions() == 0


async def test_a_login_in_a_block_is_rolled_back_with_it(users):
    # given
    key = await logged_in("ann")
    # when
    seen = await visit("login_in_a_block_that_fails", key)
    after = await visit("me", key)
    # then
    assert (seen.body, after.body) == ("rolled back", "ann")
    assert await last_login_of("old") is None


@pytest.mark.parametrize(
    ("backends", "expected"),
    [([OURS, DJANGO_S], "ann"), ([OURS], "nobody")],
    ids=["both are listed", "only ours"],
)
async def test_a_session_of_django_s_backend_needs_it_in_the_setting(users, backends, expected):
    # given
    key = await logged_in("ann", DJANGO_S)
    # when
    seen = await visit("me", key, AUTHENTICATION_BACKENDS=backends)
    # then
    assert seen.body == expected


async def test_a_new_password_ends_the_session(users):
    # given
    key = await logged_in("ann")
    await set_password_of("ann")
    # when
    seen = await visit("me", key)
    # then
    assert (seen.body, seen.key) == ("nobody", "")
    assert await number_of_sessions() == 0


@pytest.mark.parametrize(("fallbacks", "expected"), [(["old key"], "ann"), ([], "nobody")])
async def test_a_session_of_an_older_secret_key(users, fallbacks, expected):
    # given
    key = await logged_in("ann", SECRET_KEY="old key")
    # when
    seen = await visit("me", key, SECRET_KEY="new key", SECRET_KEY_FALLBACKS=fallbacks)
    # then
    assert seen.body == expected
    assert seen.key != key


@pytest.mark.parametrize("how", sorted(CLIENT_LOGINS))
async def test_a_login_in_a_test_is_rolled_back(users, how):
    # when
    seen = await in_a_test(how)
    # then
    assert seen.body == {"a view": "old"}.get(how, "ann")
    assert seen.had_last_login
    assert (seen.last_login_left, seen.sessions_left) == (None, 0)


async def test_a_client_whose_login_fails_is_not_logged_in(users):
    # when
    raised, name = await client_login_whose_write_fails()
    # then
    assert (raised, name) == ("no write", "nobody")
