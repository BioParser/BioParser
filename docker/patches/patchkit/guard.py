"""Keep a patch failure inside the patch.

A patched package calls these functions in the middle of its own work. A bug in
the patch must not break that work. ``isolated`` catches the exception, logs the
function once, and returns a neutral value.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import wraps
from typing import Any, ParamSpec, TypeVar

P = ParamSpec("P")
R = TypeVar("R")

_LOG = logging.getLogger("bioparser.patchkit")
_reported: set[str] = set()


def _log_once(name: str) -> None:
    if name in _reported:
        return
    _reported.add(name)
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
