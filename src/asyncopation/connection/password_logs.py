"""Keep password-function messages out of the logs of Asyncopation and of Django's requests, security, dispatch and
tasks (ADR-0027 Decision 9). Installed only when a database has a password function."""

from __future__ import annotations

import contextlib
import functools
import logging
import re
import weakref
from collections import UserDict, UserList, deque
from collections.abc import Callable, ItemsView, Iterable, Iterator, KeysView, Mapping, ValuesView
from types import MappingProxyType
from typing import Any, cast

from django.core.exceptions import SuspiciousOperation

from asyncopation.connection import registry
from asyncopation.drivers import passwords

_CONTAINERS = (
    Mapping,
    dict,
    list,
    tuple,
    set,
    frozenset,
    deque,
    MappingProxyType,
    UserDict,
    UserList,
    KeysView,
    ItemsView,
    ValuesView,
)


def _is_a(value: object, classes: type | tuple[type, ...]) -> bool:
    return issubclass(type(value), classes)


def _exceptions(record: logging.LogRecord) -> Iterator[BaseException]:
    info = record.exc_info
    if _is_a(info, BaseException):
        yield cast(BaseException, info)
    else:
        info_tuple = cast(tuple[Any, ...], info)
        if _is_a(info, tuple) and len(info_tuple) >= 2 and _is_a(info_tuple[1], BaseException):
            yield cast(BaseException, info_tuple[1])
    pending: list[Any] = [record.msg, record.args]
    seen: set[int] = set()
    containers = _CONTAINERS
    while pending:
        value = pending.pop()
        if value is None or _is_a(value, (str, bytes, bytearray)):
            continue
        if id(value) in seen:
            continue
        seen.add(id(value))
        if _is_a(value, BaseException):
            yield value
        elif _is_a(value, containers):
            pending.extend(passwords.contents(value))


def _add_text(messages: list[str], text: str) -> None:
    if not text:
        return
    if text not in messages:
        messages.append(text)
    escaped = text.encode("unicode_escape").decode("ascii")
    if escaped and escaped not in messages:
        messages.append(escaped)


def _messages(error: BaseException) -> list[str]:
    pending: list[tuple[Any, bool]] = [(error, False)]
    seen: set[int] = set()
    messages: list[str] = []
    containers = _CONTAINERS
    while pending:
        current, add_strings = pending.pop()
        if _is_a(current, str):
            if add_strings:
                _add_text(messages, current)
            continue
        if _is_a(current, (bytes, bytearray)) or current is None:
            continue
        if not _is_a(current, (BaseException, *containers)):
            continue
        if id(current) in seen:
            continue
        seen.add(id(current))
        if _is_a(current, BaseException):
            for render in (str, repr, ascii):
                try:
                    text = render(current)
                except Exception:
                    continue
                _add_text(messages, text)
            with contextlib.suppress(Exception):
                for note in current.__notes__:
                    if _is_a(note, str):
                        _add_text(messages, note)
            marked = passwords.is_password_error(current)
            nested_strings = add_strings or marked
            with contextlib.suppress(Exception):
                for argument in getattr(current, "args", ()) or ():
                    pending.append((argument, nested_strings))
            if _is_a(current, BaseExceptionGroup):
                pending.extend((child, nested_strings) for child in current.exceptions)
            if current.__cause__ is not None:
                pending.append((current.__cause__, nested_strings))
            if current.__context__ is not None:
                pending.append((current.__context__, nested_strings))
        elif _is_a(current, Mapping):
            with contextlib.suppress(Exception):
                for key in current:
                    pending.append((key, add_strings))
                for item in current.values():
                    pending.append((item, add_strings))
        else:
            with contextlib.suppress(Exception):
                for item in current:
                    pending.append((item, add_strings))
    return messages


class _SafeSummary:
    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text

    def __str__(self) -> str:
        return self.text

    def __repr__(self) -> str:
        return self.text


def _error_spans(message: str, replacements: list[tuple[str, str]]) -> list[tuple[int, int, str]]:
    replacements_by_text: dict[str, str] = {}
    for text, replacement in sorted(replacements, key=lambda item: len(item[0]), reverse=True):
        if text and text not in replacements_by_text:
            replacements_by_text[text] = replacement
    spans: list[tuple[int, int, str, int]] = []
    for text, replacement in replacements_by_text.items():
        if len(text) == 1:
            pattern = re.compile(rf"(?<!\w){re.escape(text)}(?!\w)")
            spans.extend(
                (match.start(), match.end(), replacement, len(text))
                for match in pattern.finditer(message)
            )
            continue
        start = 0
        while True:
            index = message.find(text, start)
            if index < 0:
                break
            spans.append((index, index + len(text), replacement, len(text)))
            start = index + 1
    if not spans:
        return []
    spans.sort(key=lambda span: (span[0], -span[3]))
    merged: list[list[Any]] = []
    for start, end, replacement, length in spans:
        if not merged or start >= merged[-1][1]:
            merged.append([start, end, replacement, length])
            continue
        previous = merged[-1]
        if length > previous[3]:
            previous[2] = replacement
            previous[3] = length
        if end > previous[1]:
            previous[1] = end
    return [(int(start), int(end), str(replacement)) for start, end, replacement, _ in merged]


def _redact_text(message: str, replacements: list[tuple[str, str]]) -> str:
    spans = _error_spans(message, replacements)
    if not spans:
        return message
    parts: list[str] = []
    position = 0
    for start, end, replacement in spans:
        parts.append(message[position:start])
        parts.append(replacement)
        position = end
    parts.append(message[position:])
    return "".join(parts)


def _summary_ranges(message: str, replacements: list[tuple[str, str]]) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for summary in {summary for _, summary in replacements}:
        start = 0
        while True:
            index = message.find(summary, start)
            if index < 0:
                break
            ranges.append((index, index + len(summary)))
            start = index + 1
    ranges.sort()
    merged: list[tuple[int, int]] = []
    for start, end in ranges:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _redact_message(message: str, replacements: list[tuple[str, str]]) -> str:
    spans = _error_spans(message, replacements)
    if not spans:
        return message
    protected = _summary_ranges(message, replacements)
    final: list[tuple[int, int, str]] = []
    for start, end, replacement in spans:
        segments = [(start, end)]
        for protected_start, protected_end in protected:
            if not segments:
                break
            next_segments: list[tuple[int, int]] = []
            for segment_start, segment_end in segments:
                if protected_end <= segment_start or protected_start >= segment_end:
                    next_segments.append((segment_start, segment_end))
                    continue
                if segment_start < protected_start:
                    next_segments.append((segment_start, protected_start))
                if protected_end < segment_end:
                    next_segments.append((protected_end, segment_end))
            segments = next_segments
        for segment_start, segment_end in segments:
            final.append((segment_start, segment_end, replacement))
    if not final:
        return message
    final.sort()
    parts: list[str] = []
    position = 0
    for start, end, replacement in final:
        parts.append(message[position:start])
        parts.append(replacement)
        position = end
    parts.append(message[position:])
    return "".join(parts)


def _safe_arg(
    value: Any,
    replacements: list[tuple[str, str]],
    by_text: dict[str, str],
    seen: set[int],
) -> Any:
    if _is_a(value, BaseException):
        summary = passwords.password_error_summary(value)
        if summary is not None:
            return _SafeSummary(summary)
        return value
    if _is_a(value, str):
        if value in by_text:
            return _SafeSummary(by_text[value])
        return _redact_text(value, replacements)
    if _is_a(value, Mapping):
        if id(value) in seen:
            return "<recursive>"
        seen.add(id(value))
        try:
            try:
                items = list(value.items())
            except Exception:
                return "<mapping>"
            result: dict[Any, Any] = {}
            for key, item in items:
                safe_key = _safe_arg(key, replacements, by_text, seen)
                safe_item = _safe_arg(item, replacements, by_text, seen)
                try:
                    hash(safe_key)
                except Exception:
                    safe_key = f"<unhashable key {len(result)}>"
                result[safe_key] = safe_item
            return result
        finally:
            seen.remove(id(value))
    if _is_a(value, _CONTAINERS[1:]):
        if id(value) in seen:
            return "<recursive>"
        seen.add(id(value))
        try:
            try:
                raw_items = list(value)
            except Exception:
                return "<sequence>"
            items = [_safe_arg(item, replacements, by_text, seen) for item in raw_items]
            if _is_a(value, tuple):
                return tuple(items)
            if _is_a(value, (set, frozenset)):
                safe_items: list[Any] = []
                for item in items:
                    try:
                        hash(item)
                    except Exception:
                        item = "<unhashable item>"
                    safe_items.append(item)
                if _is_a(value, frozenset):
                    return frozenset(safe_items)
                return set(safe_items)
            return items
        finally:
            seen.remove(id(value))
    return value


def _no_record() -> logging.LogRecord | None:
    return None


_last: Callable[[], logging.LogRecord | None] = _no_record  # the last record that was searched
_last_state: tuple[int, ...] = ()  # and what it held then


def _state(record: logging.LogRecord) -> tuple[int, ...]:
    """What :func:`_exceptions` reads, by ``id()``: a reference would keep the arguments and frames."""
    return id(record.exc_info), id(record.msg), id(record.args)


class PasswordErrorLogFilter(logging.Filter):
    """Replace a password-function exception in a log record by its safe summary."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not passwords.any_failure():
            return True
        if (
            _last() is record
            and _last_state == _state(record)
            and _is_ours(logging.getLogRecordFactory())
        ):
            return True  # searched by our record factory, and nothing has added to it since
        return self.search(record)

    def search(self, record: logging.LogRecord) -> bool:
        """The factories always search: one of another library may stand between two of ours."""
        global _last, _last_state
        try:
            return self._filter(record)
        except Exception:
            return True
        finally:
            _last = weakref.ref(record)
            _last_state = _state(record)

    @staticmethod
    def _fail_closed(record: logging.LogRecord, lowered: list[tuple[BaseException, str]]) -> None:
        summaries: list[str] = []
        for _, summary in lowered:
            if summary not in summaries:
                summaries.append(summary)
        record.msg = "; ".join(summaries)
        record.args = ()
        record.exc_info = None
        record.exc_text = None

    def _filter(self, record: logging.LogRecord) -> bool:
        lowered: list[tuple[BaseException, str]] = []
        try:
            for error in _exceptions(record):
                summary = passwords.password_error_summary(error)
                if summary is not None:
                    lowered.append((error, summary))
        except Exception:
            pass
        if not lowered:
            return True
        try:
            # The alias is the argument of the function, so it is a likely text (`KeyError('default')`),
            # and no secret: replaced, it would garble the paths of requests.
            aliases = {text for alias in registry.configs() for text in (alias, repr(alias))}
            replacements = [
                (text, summary)
                for error, summary in lowered
                for text in _messages(error)
                if text not in aliases
            ]
            by_text = {text: summary for text, summary in replacements}
            if _is_a(record.msg, BaseException):
                summary = passwords.password_error_summary(cast(BaseException, record.msg))
                if summary is not None:
                    record.msg = _SafeSummary(summary)
            if _is_a(record.args, _CONTAINERS):
                record.args = _safe_arg(record.args, replacements, by_text, set())
            try:
                message = record.getMessage()
            except Exception:
                try:
                    message = str(record.msg)
                except Exception:
                    message = ""
            message = _redact_message(message, replacements)
            for _, summary in lowered:
                if summary not in message:
                    message = f"{message} ({summary})" if message else summary
            record.msg = message
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            return True
        except Exception:
            self._fail_closed(record, lowered)
            return True


_FILTER = PasswordErrorLogFilter()
_LOGGERS = ("django.request", "django.security", "django.dispatch", "django.tasks", "asyncopation")
_PREFIXES = tuple(f"{name}." for name in _LOGGERS)

# Every wrapper of ours that is still referred to, by its `id()`: another factory may not be hashable.
# A library that replaces the factory for a while puts back the one it found, which may not be our last.
_wrappers: weakref.WeakValueDictionary[int, Any] = weakref.WeakValueDictionary()


def _is_ours(make: object) -> bool:
    return _wrappers.get(id(make)) is make


def _add_filter(logger: logging.Logger) -> None:
    if not any(isinstance(item, PasswordErrorLogFilter) for item in logger.filters):
        logger.addFilter(_FILTER)


def _is_covered(name: object) -> bool:
    return isinstance(name, str) and f"{name}.".startswith(_PREFIXES)


def _filtered(record: logging.LogRecord) -> logging.LogRecord:
    if passwords.any_failure() and _is_covered(record.name):
        _FILTER.search(record)
    return record


def _wrap_factory(make: Callable[..., logging.LogRecord]) -> None:
    @functools.wraps(make)
    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        return _filtered(make(*args, **kwargs))

    _wrappers[id(factory)] = factory
    logging.setLogRecordFactory(factory)


def _wrap_make_log_record(make: Callable[..., logging.LogRecord]) -> None:
    @functools.wraps(make)
    def make_log_record(dict: Mapping[str, object]) -> logging.LogRecord:
        return _filtered(make(dict))

    _wrappers[id(make_log_record)] = make_log_record
    logging.makeLogRecord = cast(Any, make_log_record)


def install_password_log_filter() -> None:
    """Filter Asyncopation's loggers and Django's request, security, dispatch and task loggers, with
    their later children, also records of ``logging.makeLogRecord()`` (idempotent)."""
    for name in _LOGGERS:
        _add_filter(logging.getLogger(name))
    pending: list[Any] = [SuspiciousOperation]
    while pending:
        class_ = pending.pop()
        _add_filter(logging.getLogger(f"django.security.{class_.__name__}"))
        pending.extend(class_.__subclasses__())
    factory: Any = logging.getLogRecordFactory()
    if not _is_ours(factory):
        _wrap_factory(factory)
    if not _is_ours(logging.makeLogRecord):
        _wrap_make_log_record(logging.makeLogRecord)


def install_for(databases: Iterable[Mapping[str, Any]]) -> None:
    """:func:`install_password_log_filter` when one of ``databases`` has a password function: the
    logging of every other project stays as it is."""
    for settings_dict in databases:
        options = settings_dict.get("ASYNCOPATION")
        if isinstance(options, Mapping) and options.get("password") is not None:
            install_password_log_filter()
            return
