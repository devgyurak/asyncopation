"""The receiver of a login, and the check of a password, without a database (ADR-0026 Decisions 3 and 4)."""

import pytest

from tests.support.auth.fakes import (
    OwnCheck,
    another_login_inside,
    checked,
    login_after_an_error_behind_the_receiver,
    login_after_the_call,
    login_inside,
    login_outside,
    outdated_user,
    report_of_a_login,
    two_logins_after_a_cancel,
)
from tests.support.auth.hashers import outdated


def test_a_login_inside_the_call_is_left_to_us():
    # when
    user, left = login_inside()
    # then
    assert user.saved == []
    assert left == [user]
    assert user.last_login is not None


@pytest.mark.parametrize("same_user", [True, False])
def test_another_login_inside_the_call_writes_for_itself(same_user):
    # when
    user, left = another_login_inside(same_user=same_user)
    # then
    assert user.saved == [["last_login"]]
    assert left == []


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
    ("call", "same_user", "same_request", "saved"),
    [
        ("done", True, True, [["last_login"]]),
        ("done", False, True, [["last_login"]]),
        ("cancelled", False, True, [["last_login"]]),
        ("cancelled", True, False, [["last_login"]]),
        ("cancelled", True, True, []),
    ],
)
def test_who_saves_when_the_call_is_over(call, same_user, same_request, saved):
    # when
    user, left = login_after_the_call(call=call, same_user=same_user, same_request=same_request)
    # then
    assert user.saved == saved
    assert left == []


def test_only_the_receiver_of_a_cancelled_login_writes_nothing():
    # when
    saved = two_logins_after_a_cancel()
    # then
    assert saved == [0, 1]


def test_a_login_after_one_that_failed_behind_the_receiver_is_written():
    # when
    user = login_after_an_error_behind_the_receiver()
    # then
    assert user.saved == [["last_login"]]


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


async def test_our_part_of_an_error_report_does_not_show_the_password():
    # when
    report = await report_of_a_login("explode-secret")
    # then
    assert report[0][0] == "aauthenticate"
    assert {"is_password_of", "setter", "make_it_again"} <= dict(report).keys()
    assert "explode-secret" not in str(report)
