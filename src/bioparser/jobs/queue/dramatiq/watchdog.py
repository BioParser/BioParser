"""Bounds on a queue's calls into its consumer loop.

A thread that will not return cannot be interrupted, and a live worker would keep
reporting healthy. Each call into the loop is watched. When a delivery's bound
passes, that delivery is settled without a retry and the process exits once the
settlement is stored. All state belongs to one `DeliveryGuard`, so queues in one
process do not affect each other.
"""

import asyncio
import concurrent.futures
import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Event, Lock, Timer

from dramatiq import Broker
from dramatiq.broker import MessageProxy
from dramatiq.middleware import Middleware
from dramatiq.middleware.time_limit import TimeLimit, TimeLimitExceeded

from ..errors import JobQueueConfigError, JobQueueError, JobTimeLimitExceeded

LOGGER = logging.getLogger(__name__)

# How often the worker thread checks for a time-limit exception while it waits.
# The exception is injected and lands at the next bytecode, so a blocking wait
# has to return on a short interval.
_WAIT_POLL_S = 0.1

# How long to wait, after the bound, for Dramatiq to store the settlement.
_ACK_WAIT_S = 30.0


class DeliveryGuard:
    """One queue's watchdog state."""

    def __init__(self, name: str) -> None:
        self.name = name
        # Set when a delivery's bound passes, so the exit middleware leaves once
        # Dramatiq has acked or rejected that delivery.
        self.exit_after_ack = Event()
        # The delivery message_id that triggered exit_after_ack, if any.
        self.exit_message_id: str | None = None
        # Set once that ack or rejection has happened.
        self.recorded = Event()
        self.middleware = _ExitAfterRecordedAttempt(self)

    @contextmanager
    def watch(
        self,
        bound_s: float,
        *,
        count_attempt: bool,
        message_id: str | None = None,
    ) -> Iterator["Watch"]:
        """Watch one call into the loop.

        Past `bound_s` a delivery (`count_attempt`) is settled without a retry, and
        the process exits once that settlement is stored, waiting up to `_ACK_WAIT_S`.
        Shutdown has no delivery to record, so it exits immediately.
        """
        watch = Watch(self, bound_s, count_attempt, message_id)
        timer = Timer(bound_s, watch.expire)
        timer.name = f"{self.name}-watchdog"
        timer.daemon = True
        timer.start()
        try:
            yield watch
        finally:
            watch.finish()
            timer.cancel()


class ShutdownWaitExpired(Exception):
    """A delivery cancelled for shutdown did not unwind within its cleanup grace."""


class Watch:
    """One watched call. `stuck` is set when its own bound passes."""

    def __init__(
        self,
        guard: DeliveryGuard,
        bound_s: float,
        count_attempt: bool,
        message_id: str | None,
    ) -> None:
        self._guard = guard
        self._bound_s = bound_s
        self._count_attempt = count_attempt
        self._message_id = message_id
        self._lock = Lock()
        self._finished = False
        self.stuck = Event()

    def finish(self) -> None:
        with self._lock:
            self._finished = True

    def expire(self) -> None:
        with self._lock:
            if self._finished:
                return
            if self._count_attempt:
                # Before `stuck`: the worker fails the delivery as soon as it sees `stuck`.
                self._guard.recorded.clear()
                self._guard.exit_message_id = self._message_id
                self._guard.exit_after_ack.set()
            self.stuck.set()
        outcome = "failing the delivery and exiting" if self._count_attempt else "exiting"
        _report_stuck(self._bound_s, outcome=outcome)
        if self._count_attempt and self._guard.recorded.wait(timeout=_ACK_WAIT_S):
            return
        if self._count_attempt:
            _report_stuck(self._bound_s, outcome="the settlement was not stored, exiting")
        os._exit(1)

    def wait[R](
        self,
        future: concurrent.futures.Future[R],
        *,
        ignore_injected_limit: bool = False,
        stop_event: Event | None = None,
        stop_grace_s: float = 0.0,
    ) -> R:
        """Block until `future` finishes.

        Raises `JobTimeLimitExceeded` once this call's bound has passed.
        Raises `ShutdownWaitExpired` when `stop_event` stays set past `stop_grace_s`.
        `TimeLimitExceeded` passes through unless `ignore_injected_limit` is set.
        """
        stop_deadline: float | None = None
        while True:
            try:
                done, _ = concurrent.futures.wait([future], timeout=_WAIT_POLL_S)
                if done:
                    return future.result()
                if self.stuck.is_set():
                    raise JobTimeLimitExceeded()
                if stop_event is not None and stop_event.is_set():
                    now = time.monotonic()
                    if stop_deadline is None:
                        stop_deadline = now + stop_grace_s
                    if now >= stop_deadline:
                        raise ShutdownWaitExpired()
            except TimeLimitExceeded:
                if not ignore_injected_limit:
                    raise

    def join_blocking(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        stop_event: Event | None = None,
        stop_grace_s: float = 0.0,
    ) -> None:
        """Wait until the one blocking thread is idle.

        This call is queued behind the handler's, and the thread runs them in order,
        so it returns only after those calls have. A call that never returns fails the
        delivery.
        """
        idle = asyncio.run_coroutine_threadsafe(asyncio.to_thread(_idle), loop)
        self.wait(
            idle,
            ignore_injected_limit=True,
            stop_event=stop_event,
            stop_grace_s=stop_grace_s,
        )


class _ExitAfterRecordedAttempt(Middleware):
    """Exit once Dramatiq has stored the settlement for a call that would not return."""

    def __init__(self, guard: DeliveryGuard) -> None:
        self._guard = guard

    def after_ack(self, broker: Broker, message: MessageProxy) -> None:
        """The delivery is settled. Leave before the next one starts."""
        guard = self._guard
        if message.actor_name != guard.name or not guard.exit_after_ack.is_set():
            return
        # Delay-queue acks share the actor name; only the stuck delivery's id may exit.
        if guard.exit_message_id is not None and message.message_id != guard.exit_message_id:
            return
        guard.recorded.set()
        os._exit(1)
        # Tests patch os._exit, so this returns. Clear the flags or the next delivery
        # in that process is treated as another stuck exit.
        guard.exit_after_ack.clear()
        guard.exit_message_id = None
        guard.recorded.clear()

    after_nack = after_ack


def start_time_limit(broker: Broker) -> None:
    """Start the broker's TimeLimit timer if it is not already running.

    A `Worker` built here does not emit `process_boot`, which is what normally
    starts the timer. One broker has one timer.
    """
    for middleware in broker.middleware:
        if isinstance(middleware, TimeLimit):
            manager = middleware.manager
            alive = getattr(manager, "is_alive", None)
            if callable(alive) and alive():
                return
            manager.start()
            return
    raise JobQueueConfigError("the broker has no TimeLimit middleware to enforce limits")


def use_blocking_executor(
    loop: asyncio.AbstractEventLoop,
    executor: concurrent.futures.ThreadPoolExecutor,
) -> None:
    """Send ``asyncio.to_thread`` on `loop` through `executor`."""
    installed = Event()

    def install() -> None:
        loop.set_default_executor(executor)
        installed.set()

    loop.call_soon_threadsafe(install)
    if not installed.wait(timeout=5.0):
        raise JobQueueError("the consumer loop did not install its blocking thread")


def _idle() -> None:
    return None


def _report_stuck(bound_s: float, *, outcome: str) -> None:
    LOGGER.critical(
        "a queue call was still running %.0f seconds after it started; %s",
        bound_s,
        outcome,
    )
