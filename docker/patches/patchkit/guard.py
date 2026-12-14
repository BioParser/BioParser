"""Keep a patch failure inside the patch.

A patched package calls these functions in the middle of its own work. A bug in
the patch must not break that work. ``isolated`` catches the exception, logs
with rate-limiting per function name, and returns a neutral value.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar, Token
from functools import wraps
from typing import Any, ParamSpec, TypeVar

P = ParamSpec("P")
R = TypeVar("R")

_LOG = logging.getLogger("bioparser.patchkit")
_LOG_INTERVAL_SECONDS = 60.0
_reported_lock = threading.Lock()
_reported: dict[str, float] = {}


class _ErrorCount:
    """One document's failure count (thread-safe across asyncio.to_thread stages).

    MinerU runs each stage with ``asyncio.to_thread``, and the thread copies the
    context. A ``ContextVar.set`` in that thread stays there. Mutating this object
    under a lock is visible to every stage that copied the same one.
    """

    __slots__ = ("_lock", "value")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.value = 0

    def increment(self) -> None:
        with self._lock:
            self.value += 1

    def take(self) -> int:
        with self._lock:
            count = self.value
            self.value = 0
            return count

    def clear(self) -> None:
        with self._lock:
            self.value = 0


# The object opened for the current document. None until ``open_document``.
_errors: ContextVar[_ErrorCount | None] = ContextVar("bioparser_patch_errors", default=None)


def open_document() -> Token[_ErrorCount | None]:
    """Start this document's count, before MinerU splits the parse across threads.

    The next call replaces the object. ``attach_lines`` clears the value.
    """
    return _errors.set(_ErrorCount())


def close_document() -> None:
    """The analysis scope has ended. The count stays.

    ``runtime_document_scope`` wraps only the analysis. ``attach_lines`` runs
    after that scope returns, so resetting the variable here would drop every
    failure from OCR, glyph capture, and the vision cell pass.
    """


def note_failure() -> None:
    """Count one swallowed patch failure on the current document."""
    current = _errors.get()
    if current is None:
        # Same thread, no document open. The count cannot cross into another thread.
        current = _ErrorCount()
        _errors.set(current)
    current.increment()


def take_errors() -> int:
    """Return this document's failure count and start the next read at zero."""
    current = _errors.get()
    if current is None:
        return 0
    return current.take()


def clear_errors() -> None:
    """Drop this document's failure count without reading it."""
    current = _errors.get()
    if current is not None:
        current.clear()


def recorded_patch_failure(text: str) -> bool:
    """True when service logs contain a swallowed patch failure.

    The parity run treats that line as a failed comparison. ``errors`` on the document
    is the per parse record, including a failure from another stage's thread.
    """
    return any(
        "patch function " in line and line.rstrip().endswith(" failed")
        for line in text.splitlines()
    )


def _log_once(name: str) -> None:
    note_failure()
    now = time.monotonic()
    with _reported_lock:
        last = _reported.get(name)
        if last is not None and (now - last) < _LOG_INTERVAL_SECONDS:
            return
        _reported[name] = now
    _LOG.exception("patch function %s failed", name)


def nothing(*_args: object, **_kwargs: object) -> None:
    """Fallback for a function that returns nothing."""
    return


def empty(*_args: object, **_kwargs: object) -> list[object]:
    """Fallback for a function that returns a list."""
    return []


def isolated(fallback: Callable[..., Any]) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Return ``fallback`` when the wrapped function raises."""

    def decorate(func: Callable[P, R]) -> Callable[P, R]:
        @wraps(func)
        def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
            try:
                return func(*args, **kwargs)
            except Exception:  # noqa: BLE001  A patch bug must not escape into MinerU.
                _log_once(func.__name__)
                result: R = fallback(*args, **kwargs)
                return result

        return wrapped

    return decorate
