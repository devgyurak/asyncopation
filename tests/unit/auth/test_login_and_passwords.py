"""The receiver of a login, and the check of a password, without a database (ADR-0026 Decisions 3 and 4)."""

import pytest

from tests.support.auth.fakes import (
    OwnCheck,
    checked,
    login_after_the_call,
    login_inside,
    login_outside,
    outdated_user,
    report_of_a_login,
)
from tests.support.auth.hashers import outdated


def test_a_login_inside_the_call_is_left_to_us():
    # when
    user, left = login_inside()
    # then
    assert user.saved == []
    assert left == [user]
    assert user.last_login is not None


@pytest.mark.parametrize("lazy", [1, 2])
def test_the_user_behind_a_lazy_object_is_left_to_us(lazy):
    # when
    user, left = login_inside(lazy=lazy)
    # then
    assert left[0] is user


def test_a_login_outside_the_call_is_django_s():
    # when
    user = login_outside()
    # then
    assert user.saved == [["last_login"]]


@pytest.mark.parametrize(
    ("call", "same_user", "saved"),
    [
        ("done", True, [["last_login"]]),
        ("done", False, [["last_login"]]),
        ("cancelled", False, [["last_login"]]),
        ("cancelled", True, []),
    ],
)
def test_who_saves_when_the_call_is_over(call, same_user, saved):
    # when
    user, left = login_after_the_call(call=call, same_user=same_user)
    # then
    assert user.saved == saved
    assert left == []


async def test_no_hash_is_made_on_the_event_loop():
    # given
    user = outdated_user("right")
    old = user.password
    # when
    answer, hashes = await checked(user, "right")
    # then
    assert answer is True
    assert hashes == ["thread", "thread"]
    assert user.password != old
    assert (user.saved, user._password) == (1, None)


async def test_a_wrong_password_saves_nothing():
    # given
    user = outdated_user("right")
    # when
    answer, hashes = await checked(user, "wrong")
    # then
    assert answer is False
    assert set(hashes) == {"thread"}
    assert user.saved == 0


async def test_a_missing_user_costs_a_hash():
    # when
    answer, hashes = await checked(None, "any")
    # then
    assert answer is False
    assert hashes == ["thread"]


async def test_a_user_model_with_its_own_check_is_asked():
    # given
    user = OwnCheck(outdated("right"))
    # when
    answer, hashes = await checked(user, "of the project")
    # then
    assert answer is True
    assert hashes == []


async def test_an_error_report_does_not_show_the_password():
    # when
    report = await report_of_a_login("explode-secret")
    # then
    assert report[0][0] == "aauthenticate"
    assert {"is_password_of", "setter", "make_it_again"} <= dict(report).keys()
    assert "explode-secret" not in str(report)
