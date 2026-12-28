"""The receiver of a login, and the check of a password, without a database (ADR-0026 Decisions 3 and 4)."""

from tests.support.auth.fakes import (
    OwnCheck,
    checked,
    login_in_a_task_that_outlived_the_call,
    login_inside,
    login_outside,
    outdated_user,
    report_of_a_failure,
)
from tests.support.auth.hashers import outdated


def test_a_login_inside_the_call_is_left_to_us():
    # when
    user, left = login_inside()
    # then
    assert user.saved == []
    assert left == [user]
    assert user.last_login is not None


def test_the_user_behind_a_lazy_object_is_left_to_us():
    # when
    user, left = login_inside(lazy=True)
    # then
    assert left[0] is user


def test_a_login_outside_the_call_is_django_s():
    # when
    user = login_outside()
    # then
    assert user.saved == [["last_login"]]


def test_a_login_in_a_task_that_outlived_the_call_is_django_s():
    # when
    user, left = login_in_a_task_that_outlived_the_call()
    # then
    assert user.saved == [["last_login"]]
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
    # given
    user = outdated_user("explode-secret")
    # when
    report = await report_of_a_failure(user, "explode-secret")
    # then
    assert "raw_password" in report
    assert "explode-secret" not in report
