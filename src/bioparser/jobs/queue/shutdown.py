"""Distinguish worker-shutdown cancellation from queue time-limit cancellation."""

from contextvars import ContextVar
from threading import Event

# Bound on each delivery task created by a queue consumer. Set only when the
# worker cancels an in-flight delivery because the process is shutting down.
SHUTDOWN_CANCEL: ContextVar[Event | None] = ContextVar("bioparser_shutdown_cancel", default=None)


def is_shutdown_cancellation() -> bool:
    """True when the current delivery task was cancelled for worker shutdown."""
    event = SHUTDOWN_CANCEL.get()
    return event is not None and event.is_set()
