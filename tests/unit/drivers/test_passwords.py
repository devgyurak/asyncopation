"""``drivers.passwords``: calling the project's password function, its result and its time limit (ADR-0027)."""

import asyncio

import pytest
from django.core.exceptions import ImproperlyConfigured

from asyncopation.drivers.passwords import (
    PasswordCallError,
    PasswordFunction,
    check_password_function,
    is_password_error,
    password_error,
    password_error_summary,
    raise_password_error,
)
from tests.support.passwords import (
    SECRET_RESULT,
    AsyncPartial,
    CancelledFuturePassword,
    ChainedPassword,
    ForgingClassProxy,
    ForwardedAsyncCodeProxy,
    FrozenPasswordError,
    GroupPassword,
    NonLatin1Password,
    RaisingGetattrError,
    RecordingPassword,
    SyncPartial,
    make_password_error,
    marked_sync_password,
    password_timeout_keeps_frames,
    pending_cancelled_password_call,
    returns_a_list,
    stale_cancelled_password_call,
    timeout_cause_facts,
    wrong_type_password,
)


class AsyncCallable:
    def __init__(self, password: str) -> None:
        self.password = password
        self.calls: list[str] = []

    async def __call__(self, alias: str) -> str:
        self.calls.append(alias)
        return self.password


def sync_password(alias: str) -> str:
    return "pw"


class SyncCallable:
    def __call__(self, alias: str) -> str:
        return "pw"


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(AsyncCallable("pw"), id="async-callable"),
        pytest.param(wrong_type_password, id="async-function"),
        pytest.param(AsyncPartial(wrong_type_password), id="async-partial-subclass"),
    ],
)
def test_check_password_function_accepts_async_functions_and_async_callables(value):
    # when
    checked = check_password_function("default", value)
    # then
    assert checked is value


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("myproject.tokens.password", id="dotted-path"),
        pytest.param(sync_password, id="sync-function"),
        pytest.param(marked_sync_password, id="marked-sync-function"),
        pytest.param(SyncCallable(), id="sync-callable"),
        pytest.param(ForwardedAsyncCodeProxy(), id="forwarded-async-code-proxy"),
        pytest.param(ForgingClassProxy(), id="forging-class-proxy"),
        pytest.param(SyncPartial(wrong_type_password), id="sync-partial-subclass"),
        pytest.param(None, id="none"),
        pytest.param(42, id="number"),
    ],
)
def test_check_password_function_refuses_sync_non_callable_and_dotted_paths(value):
    # when / then
    with pytest.raises(ImproperlyConfigured, match="password"):
        check_password_function("default", value)


async def test_the_summary_names_only_the_error_class_not_its_message():
    # given
    function = RecordingPassword("pw")
    function.error = ValueError("token secret-value")
    password = PasswordFunction("default", function, timeout=1.0)
    with pytest.raises(PasswordCallError) as caught:
        await password()
    # when
    summary = password_error_summary(caught.value)
    # then
    assert summary == "the password function failed with ValueError"
    assert "secret-value" not in summary
    assert password_error_summary(OSError("plain")) is None


async def test_the_summary_finds_a_marked_error_behind_a_cause():
    # given
    function = RecordingPassword("pw")
    function.error = OSError("token secret-value")
    password = PasswordFunction("default", function, timeout=1.0)
    with pytest.raises(PasswordCallError) as caught:
        await password()
    outer = RuntimeError("driver timeout")
    outer.__cause__ = caught.value.error
    # when
    summary = password_error_summary(outer)
    # then
    assert summary == "the password function failed with OSError"
    assert "secret-value" not in summary


async def test_the_function_receives_the_alias_and_its_str_result_is_returned():
    # given
    function = RecordingPassword("pw-1")
    password = PasswordFunction("other", function, timeout=1.0)
    # when
    value = await password()
    # then
    assert value == "pw-1"
    assert function.calls == ["other"]
    assert function.returned == ["pw-1"]


async def test_a_result_that_is_not_str_raises_a_type_error_with_the_function_and_type_not_the_value():
    # given
    password = PasswordFunction("default", returns_a_list, timeout=1.0)
    # when / then
    with pytest.raises(PasswordCallError) as caught:
        await password()
    error = caught.value.error
    assert type(error) is TypeError
    assert "returns_a_list" in str(error)
    assert "str" in str(error)
    assert "list" in str(error)
    assert SECRET_RESULT not in str(error)
    assert password.last_error is error


@pytest.mark.parametrize("kind", ["oserror", "timeout", "library"])
async def test_an_error_of_the_function_is_carried_in_the_private_exception(kind):
    # given
    expected = make_password_error(kind)
    function = RecordingPassword("pw")
    function.error = expected
    password = PasswordFunction("default", function, timeout=1.0)
    # when
    with pytest.raises(PasswordCallError) as caught:
        await password()
    # then
    assert caught.value.error is expected
    assert password.last_error is expected
    assert expected.__traceback__ is None
    assert is_password_error(expected) is True


async def test_the_private_exception_is_not_an_os_error_so_a_driver_cannot_translate_it():
    # given
    function = RecordingPassword("pw")
    function.error = OSError("boom")
    password = PasswordFunction("default", function, timeout=1.0)
    # when
    with pytest.raises(Exception, match="the password function failed") as caught:
        await password()
    # then
    assert type(caught.value) is PasswordCallError
    assert not isinstance(caught.value, OSError)


async def test_the_carrier_unwraps_to_the_same_error_object():
    # given
    expected = ValueError("token service down")
    function = RecordingPassword("pw")
    function.error = expected
    password = PasswordFunction("default", function, timeout=1.0)
    with pytest.raises(PasswordCallError) as caught:
        await password()
    wrapper = caught.value
    original = password_error(wrapper)
    assert original is expected
    # when
    with pytest.raises(ValueError, match="token service down") as raised:
        raise_password_error(original)
    # then
    assert raised.value is expected


async def test_the_call_is_limited_by_its_timeout():
    # given
    function = RecordingPassword("pw")
    function.hang = True
    password = PasswordFunction("default", function, timeout=0.05)
    # when
    with pytest.raises(PasswordCallError) as caught:
        await password()
    # then
    error = caught.value.error
    assert isinstance(error, TimeoutError)
    assert "RecordingPassword" in str(error)
    assert "'default'" in str(error)
    assert "0.05" in str(error)
    assert function.cancelled.is_set()


async def test_a_cancellation_is_not_wrapped_and_stores_no_error():
    # given
    function = RecordingPassword("pw")
    function.hang = True
    password = PasswordFunction("default", function, timeout=10.0)
    task = asyncio.create_task(password())
    await function.started.wait()
    # when
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # then
    assert password.last_error is None
    assert function.cancelled.is_set()


async def test_the_next_success_clears_the_stored_error():
    # given
    expected = OSError("boom")
    function = RecordingPassword("pw")
    function.error = expected
    password = PasswordFunction("default", function, timeout=1.0)
    with pytest.raises(PasswordCallError):
        await password()
    # when
    function.error = None
    value = await password()
    # then
    assert value == "pw"
    assert password.last_error is None


async def test_forget_clears_the_stored_error():
    # given
    function = RecordingPassword("pw")
    function.error = OSError("boom")
    password = PasswordFunction("default", function, timeout=1.0)
    with pytest.raises(PasswordCallError):
        await password()
    # when
    password.forget()
    # then
    assert password.last_error is None


def test_an_ordinary_error_is_not_marked_as_a_password_error():
    # when
    result = is_password_error(OSError("x"))
    # then
    assert result is False


async def test_the_stored_error_keeps_no_frames_in_its_cause_or_context_chain():
    # given
    function = ChainedPassword()
    password = PasswordFunction("default", function, timeout=1.0)
    # when
    with pytest.raises(PasswordCallError):
        await password()
    # then
    assert password.last_error is function.outer
    assert function.outer.__cause__ is function.inner
    assert function.outer.__traceback__ is None
    assert function.inner.__traceback__ is None


async def test_a_non_latin1_result_is_rejected_without_the_value_for_mysql():
    # given
    function = NonLatin1Password()
    password = PasswordFunction("default", function, timeout=1.0, encoding="latin1")
    # when / then
    with pytest.raises(PasswordCallError) as caught:
        await password()
    error = caught.value.error
    assert type(error) is ValueError
    assert "NonLatin1Password" in str(error)
    assert "latin1" in str(error)
    assert function.value not in str(error)
    assert password.last_error is error


async def test_an_error_that_arrives_after_forget_is_not_stored():
    # given
    expected = OSError("late")
    function = RecordingPassword("pw")
    function.error = expected
    function.hang = True
    password = PasswordFunction("default", function, timeout=1.0)
    task = asyncio.create_task(password())
    await function.started.wait()
    # when
    password.forget()
    function.release.set()
    with pytest.raises(PasswordCallError) as caught:
        await task
    # then
    assert caught.value.error is expected
    assert password.last_error is None


async def test_an_exception_group_keeps_no_frames_in_its_members():
    # given
    function = GroupPassword()
    password = PasswordFunction("default", function, timeout=1.0)
    # when
    with pytest.raises(PasswordCallError) as caught:
        await password()
    # then
    assert caught.value.error is function.group
    assert function.group is not None
    assert function.group.__traceback__ is None
    assert function.inner.__traceback__ is None
    assert password.last_error is function.group


async def test_a_stored_frozen_exception_keeps_no_traceback():
    # given
    error = FrozenPasswordError("frozen")
    function = RecordingPassword("pw")
    function.error = error
    password = PasswordFunction("default", function, timeout=1.0)
    # when
    with pytest.raises(PasswordCallError) as caught:
        await password()
    # then
    assert caught.value.error is error
    assert password.last_error is error
    assert error.__traceback__ is None
    assert password_error_summary(error) == "the password function failed with FrozenPasswordError"


def test_the_generated_timeout_error_is_marked_for_summaries():
    # given
    password = PasswordFunction("default", RecordingPassword("pw"), timeout=1.0)
    # when
    error = password.timeout_error()
    # then
    assert isinstance(error, TimeoutError)
    assert password_error_summary(error) == "the password function failed with TimeoutError"


async def test_a_function_timeout_error_keeps_no_frame_alive():
    # given: the cyclic GC would otherwise reclaim the caller's frame by itself
    # when
    kept = await password_timeout_keeps_frames()
    # then
    assert kept is False


async def test_startup_and_borrow_timeout_causes_follow_the_stored_and_active_rules():
    # when
    facts = await timeout_cause_facts()
    # then
    assert isinstance(facts.startup_with_stored, TimeoutError)
    assert "0.3" in str(facts.startup_with_stored)
    assert facts.startup_with_stored.__cause__ is facts.stored
    assert facts.borrow_with_stored is facts.stored
    assert isinstance(facts.startup_without_stored, TimeoutError)
    assert "0.4" in str(facts.startup_without_stored)
    assert facts.startup_without_stored.__cause__ is None
    assert isinstance(facts.borrow_without_stored, TimeoutError)
    assert "0.5" in str(facts.borrow_without_stored)


async def test_an_independently_cancelled_future_is_carried_as_a_provider_error():
    # given
    password = PasswordFunction("default", CancelledFuturePassword(), timeout=1.0)
    # when
    with pytest.raises(PasswordCallError) as caught:
        await password()
    # then
    assert isinstance(caught.value.error, asyncio.CancelledError)
    assert "provider-secret" not in str(caught.value)
    assert password.last_error is caught.value.error


async def test_raising_an_independently_cancelled_provider_error_wraps_it_in_operational_error():
    # given
    from django.db import OperationalError

    from asyncopation.drivers.passwords import PasswordCallError, PasswordFunction

    password = PasswordFunction("default", CancelledFuturePassword(), timeout=1.0)
    with pytest.raises(PasswordCallError) as caught:
        await password()
    error = caught.value.error
    assert error is not None
    # when
    with pytest.raises(OperationalError) as raised:
        raise_password_error(error)
    # then
    assert raised.value.__cause__ is error
    assert not isinstance(raised.value, asyncio.CancelledError)
    assert "provider-secret" not in str(raised.value)
    assert "the password function failed with CancelledError" in str(raised.value)


def test_an_exception_with_a_raising_getattr_is_not_a_password_error():
    # given
    error = RaisingGetattrError("ordinary")
    # when / then
    assert is_password_error(error) is False
    assert password_error_summary(error) is None


async def test_a_provider_cancellation_in_a_task_with_a_stale_cancel_count_is_wrapped():
    # when
    result, cancelling = await stale_cancelled_password_call()
    # then
    assert isinstance(result, PasswordCallError)
    assert isinstance(result.error, asyncio.CancelledError)
    assert cancelling == 1


async def test_a_pending_cancellation_of_our_task_stays_a_cancellation():
    # when
    result = await pending_cancelled_password_call()
    # then
    assert isinstance(result, asyncio.CancelledError)
