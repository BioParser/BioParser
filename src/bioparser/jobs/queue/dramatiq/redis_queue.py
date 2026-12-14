"""Redis-backed job queue (Dramatiq).

Delivery is at-least-once: a worker crash or handler exception can re-run a job.

Defaults:
- ``time_limit``: 10 minutes (600_000 ms). Cancels the handler.
- ``max_retries``: 3. Handler exceptions retry.
- ``min_backoff``: 15 seconds before the first retry, backing off exponentially.

One thread consumes the queue. ``asyncio.to_thread`` uses one more thread, so a
handler's blocking calls run in the order they were started. After a time limit
the handler may stop and record the outcome. A call still running at the
backstop is a final failure: ``on_failed`` runs, the message is not sent again,
and the process exits.

Messages that leave the queue without a successful handler run are poisoned.
"""

import asyncio
import concurrent.futures
import logging
import re
import time
from collections.abc import Callable, Coroutine, Iterator, Mapping
from contextlib import contextmanager
from threading import Event, Lock, Thread, Timer
from typing import Any

import dramatiq
import redis
from dramatiq import Actor, Broker, Worker
from dramatiq.asyncio import EventLoopThread
from dramatiq.brokers.redis import MAINTENANCE_SCALE, RedisBroker
from dramatiq.common import compute_backoff, current_millis
from dramatiq.middleware import CurrentMessage
from dramatiq.middleware.time_limit import TimeLimitExceeded
from pydantic import BaseModel, SecretStr, ValidationError

from ..errors import (
    JobDeferralExpired,
    JobDeferred,
    JobQueueConfigError,
    JobQueueError,
    JobTimeLimitExceeded,
    MalformedJob,
)
from ..protocol import JobConsumer, JobHandler, JobSubmitter
from ..shutdown import SHUTDOWN_CANCEL
from .watchdog import DeliveryGuard, ShutdownWaitExpired, start_time_limit, use_blocking_executor

LOGGER = logging.getLogger(__name__)

# Defaults for one delivery. The grace is how long a handler may keep running
# after its time limit.
_DEFAULT_TIME_LIMIT_MS = 600_000
_BACKSTOP_GRACE_S = 60.0
_DEFAULT_MAX_RETRIES = 3
_DEFAULT_MIN_BACKOFF_MS = 15_000

# Redis key prefix, empty-queue poll, socket timeout, and dead-worker recovery.
# Dramatiq's default maintenance_chance is 1000 / 1_000_000 (0.1%), which leaves a dead
# worker's unacked messages stranded for ~17-50 minutes on a single-threaded worker that
# polls once a second. Running maintenance on 25% of consumer polls recovers dead workers
# within a few seconds after heartbeat_timeout elapses while bounding Redis KEYS scans when
# another queue's worker dies. Submitters disable maintenance entirely (chance = 0).
_DEFAULT_BROKER_NAMESPACE = "bioparser"
_DEFAULT_WORKER_TIMEOUT_MS = 1000
_DEFAULT_REDIS_TIMEOUT_S = 5.0
_DEFAULT_HEARTBEAT_TIMEOUT_MS = 30_000
_DEFAULT_MAINTENANCE_CHANCE = MAINTENANCE_SCALE // 4

# Shutdown bounds. On SIGTERM/SIGINT, consumers stop fetching first (<= worker_timeout_ms),
# then an in-flight job gets a short grace to finish naturally before being cancelled and
# immediately requeued. Combined with cleanup (including MinerU task cancellation, which
# uses a 5 s quick-call timeout), shutdown completes within Kubernetes' 30 s termination
# grace period instead of hitting SIGKILL.
_DEFAULT_SHUTDOWN_GRACE_S = 2.0
_SHUTDOWN_CLEANUP_S = 6.0
_SHUTDOWN_REQUEUE_ATTEMPTS = 2
_SHUTDOWN_REQUEUE_RETRY_DELAY_S = 0.25

# Options owned by Dramatiq's transport/retry machinery that must not be copied onto a
# freshly requeued message during graceful shutdown.
_TRANSIENT_MESSAGE_OPTIONS = frozenset(
    {"redis_message_id", "eta", "requeue_timestamp", "traceback"}
)

# Delay while a dependency is down. It doubles from the minimum up to the cap,
# and sending stops at the deadline.
_DEFER_MIN_DELAY_MS = 30_000
_DEFER_MAX_DELAY_MS = 300_000
_DEFER_DEADLINE_MS = 3_600_000

# Options stored on a deferred message.
_OPTION_DEFERRED_SINCE = "deferred_since"
_OPTION_DEFERRALS = "deferrals"

# Queue names Dramatiq accepts.
_QUEUE_NAME_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9._-]*")


class _DeliveryStuck(Exception):
    """The handler was still running when the backstop passed."""


class _DeliveryInterrupted(Exception):
    """The handler was cancelled because the worker is shutting down."""


class DramatiqJobConsumer[T: BaseModel](JobConsumer[T]):
    """Consumes one named Redis queue bound to one pydantic message model."""

    def __init__(
        self,
        *,
        name: str,
        model: type[T],
        broker: Broker,
        time_limit_ms: int = _DEFAULT_TIME_LIMIT_MS,
        max_retries: int = _DEFAULT_MAX_RETRIES,
        min_backoff_ms: int = _DEFAULT_MIN_BACKOFF_MS,
        worker_timeout_ms: int = _DEFAULT_WORKER_TIMEOUT_MS,
        shutdown_grace_s: float = _DEFAULT_SHUTDOWN_GRACE_S,
    ) -> None:
        _require_queue_name(name)
        if max_retries < 0:
            raise JobQueueConfigError("max_retries must be >= 0")
        if time_limit_ms <= 0:
            raise JobQueueConfigError("time_limit_ms must be > 0")
        if min_backoff_ms <= 0:
            raise JobQueueConfigError("min_backoff_ms must be > 0")
        if worker_timeout_ms <= 0:
            raise JobQueueConfigError("worker_timeout_ms must be > 0")
        if shutdown_grace_s < 0:
            raise JobQueueConfigError("shutdown_grace_s must be >= 0")
        if name in broker.actors:
            raise JobQueueConfigError(f"queue {name!r} is already registered on this broker")
        self._name = name
        self._model = model
        self._broker = broker
        self._max_retries = max_retries
        self._time_limit_ms = time_limit_ms
        self._worker_timeout_ms = worker_timeout_ms
        self._shutdown_grace_s = shutdown_grace_s
        self._handler: JobHandler[T] | None = None
        self._loop_thread: EventLoopThread | None = None
        self._worker: Worker | None = None
        self._blocking: concurrent.futures.ThreadPoolExecutor | None = None
        self._abandoned: list[concurrent.futures.ThreadPoolExecutor] = []
        self._consuming = Lock()
        self._inflight_lock = Lock()
        self._inflight_cancel: Callable[[], None] | None = None
        self._skip_ack_message_ids: set[str] = set()
        self._shutting_down = Event()
        self._guard = DeliveryGuard(name)
        try:
            _ensure_current_message(broker)
            start_time_limit(broker)
            broker.add_middleware(self._guard.middleware)
            self._actor = self._register_actor(
                time_limit_ms=time_limit_ms,
                max_retries=max_retries,
                min_backoff_ms=min_backoff_ms,
            )
        except ValueError as exc:
            raise JobQueueConfigError(str(exc)) from exc

    @classmethod
    def from_redis(
        cls,
        url: str,
        *,
        password: SecretStr | None = None,
        name: str,
        model: type[T],
        timeout_s: float = _DEFAULT_REDIS_TIMEOUT_S,
        namespace: str = _DEFAULT_BROKER_NAMESPACE,
        time_limit_ms: int = _DEFAULT_TIME_LIMIT_MS,
        max_retries: int = _DEFAULT_MAX_RETRIES,
        min_backoff_ms: int = _DEFAULT_MIN_BACKOFF_MS,
        worker_timeout_ms: int = _DEFAULT_WORKER_TIMEOUT_MS,
        shutdown_grace_s: float = _DEFAULT_SHUTDOWN_GRACE_S,
        heartbeat_timeout_ms: int = _DEFAULT_HEARTBEAT_TIMEOUT_MS,
        maintenance_chance: int = _DEFAULT_MAINTENANCE_CHANCE,
    ) -> "DramatiqJobConsumer[T]":
        """A queue backed by Redis. The broker stays inside this backend.

        password is for a url that holds none.
        """
        return cls(
            name=name,
            model=model,
            broker=_create_redis_broker(
                url,
                password=password,
                timeout_s=timeout_s,
                namespace=namespace,
                heartbeat_timeout_ms=heartbeat_timeout_ms,
                maintenance_chance=maintenance_chance,
            ),
            time_limit_ms=time_limit_ms,
            max_retries=max_retries,
            min_backoff_ms=min_backoff_ms,
            worker_timeout_ms=worker_timeout_ms,
            shutdown_grace_s=shutdown_grace_s,
        )

    def consume(
        self,
        handler: JobHandler[T],
        *,
        until_empty: bool = False,
        stop: Event | None = None,
    ) -> None:
        self._shutting_down.clear()
        with self._bind(handler), self._event_loop(handler):
            worker = Worker(
                self._broker,
                queues={self._name},
                worker_timeout=self._worker_timeout_ms,
                worker_threads=1,
            )
            # Fetch only the one job this single worker thread can run. Dramatiq defaults
            # to worker_threads * 2 (2), which hoards a waiting job in RAM and strands both
            # messages if the worker dies or restarts.
            worker.queue_prefetch = 1
            worker.start()
            self._worker = worker
            shutdown_timer: Timer | None = None
            try:
                if until_empty:
                    try:
                        self._broker.join(self._name)
                    except redis.RedisError as exc:
                        raise JobQueueError(f"could not drain queue {self._name!r}") from exc
                else:
                    (stop if stop is not None else Event()).wait()
            finally:
                self._worker = None
                try:
                    # Stop fetching before any shutdown requeue so this dying worker cannot
                    # pull its own requeued message back off the broker. Stopping worker
                    # threads first also prevents starting another buffered message.
                    for thread in worker.workers:
                        thread.stop()
                    for consumer in worker.consumers.values():
                        self._wrap_skip_ack(consumer)
                        consumer.stop()
                    consumer_wait_s = max(self._worker_timeout_ms / 1000 + 1.0, 5.0)
                    for consumer in worker.consumers.values():
                        consumer.join(timeout=consumer_wait_s)
                    shutdown_timer = Timer(self._shutdown_grace_s, self._interrupt_inflight)
                    shutdown_timer.name = f"{self._name}-shutdown"
                    shutdown_timer.daemon = True
                    shutdown_timer.start()
                    worker.stop()
                finally:
                    if shutdown_timer is not None:
                        shutdown_timer.cancel()
                        shutdown_timer.join()
                    with self._inflight_lock:
                        self._skip_ack_message_ids.clear()
                    self._shutting_down.clear()

    def _wrap_skip_ack(self, consumer: Any) -> None:
        """Skip ack/nack for an interrupted message whose shutdown requeue failed."""
        original = consumer.post_process_message

        def post_process(message: Any) -> None:
            with self._inflight_lock:
                skip = message.message_id in self._skip_ack_message_ids
                if skip:
                    self._skip_ack_message_ids.discard(message.message_id)
            if skip:
                return
            original(message)

        consumer.post_process_message = post_process

    def _interrupt_inflight(self) -> None:
        with self._inflight_lock:
            self._shutting_down.set()
            cancel = self._inflight_cancel
            if cancel is not None:
                cancel()

    @contextmanager
    def _event_loop(self, handler: JobHandler[T]) -> Iterator[None]:
        """Open the handler on one loop, run it, then close the handler on it."""
        loop_thread = EventLoopThread(LOGGER)
        loop_thread.start(timeout=5.0)
        self._loop_thread = loop_thread
        # One thread, so a handler's blocking calls run in submission order. The join
        # after a time limit queues behind them.
        self._blocking = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix=f"{self._name}-blocking"
        )
        try:
            use_blocking_executor(loop_thread.loop, self._blocking)
            self._on_loop(handler.aopen(), bound_s=self._time_limit_ms / 1000, count_attempt=False)
            yield
        finally:
            try:
                self._on_loop(
                    handler.aclose(),
                    bound_s=min(self._time_limit_ms / 1000, _SHUTDOWN_CLEANUP_S),
                    count_attempt=False,
                )
            except Exception:
                LOGGER.exception("handler aclose failed on queue %s", self._name)
            finally:
                try:
                    self._close_blocking()
                finally:
                    loop_thread.stop()  # type: ignore[no-untyped-call]
                    self._loop_thread = None

    def is_healthy(self) -> bool:
        """Return False if the active event loop or Dramatiq consumer/worker threads died."""
        loop_thread = self._loop_thread
        if loop_thread is not None and (
            not loop_thread.is_alive() or not loop_thread.loop.is_running()
        ):
            return False
        worker = self._worker
        if worker is not None:
            workers = list(worker.workers)
            consumers = list(worker.consumers.values())
            if not workers or not consumers:
                return False
            if any(not wthread.is_alive() for wthread in workers):
                return False
            if any(not cthread.is_alive() for cthread in consumers):
                return False
        return True

    def close(self) -> None:
        """Close the underlying Dramatiq broker and its Redis connection pool."""
        _close_broker(self._broker)

    def _close_blocking(self) -> None:
        """Stop the blocking pools with a bounded wait so stuck I/O cannot hang shutdown."""
        current = self._blocking
        self._blocking = None
        for executor in self._abandoned:
            executor.shutdown(wait=False)
        self._abandoned.clear()
        if current is not None:
            done = Event()

            def _wait_shutdown() -> None:
                try:
                    current.shutdown(wait=True)
                finally:
                    done.set()

            waiter = Thread(
                target=_wait_shutdown,
                name=f"{self._name}-blocking-shutdown",
                daemon=True,
            )
            waiter.start()
            if not done.wait(timeout=_SHUTDOWN_CLEANUP_S):
                LOGGER.warning(
                    "blocking executor did not exit within %.1fs on queue %s; abandoning thread",
                    _SHUTDOWN_CLEANUP_S,
                    self._name,
                )
                current.shutdown(wait=False)

    def _replace_blocking_executor(self) -> None:
        loop_thread = self._loop_thread
        if loop_thread is None:
            return
        stuck = self._blocking
        if stuck is not None:
            self._abandoned.append(stuck)
            stuck.shutdown(wait=False)
        replacement = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix=f"{self._name}-blocking"
        )
        use_blocking_executor(loop_thread.loop, replacement)
        self._blocking = replacement

    def _on_loop[R](
        self,
        coroutine: Coroutine[Any, Any, R],
        *,
        bound_s: float,
        count_attempt: bool,
        interrupt_on_shutdown: bool = False,
    ) -> R:
        """Run `coroutine` on the consumer loop. Return when this worker can take another message.

        `bound_s` is how long this call may sit here. See `DeliveryGuard.watch` for what
        happens past it.
        """
        loop_thread = self._loop_thread
        if loop_thread is None:
            coroutine.close()
            raise JobQueueError("the queue is not consuming")
        message_id: str | None = None
        if count_attempt:
            current = CurrentMessage.get_current_message()
            message_id = current.message_id if current is not None else None
        # Set from the task callback. A cancel before the first step never enters the
        # coroutine, so a `finally` there would not run.
        unwound: concurrent.futures.Future[None] = concurrent.futures.Future()
        completed: list[R] = []
        failed: list[BaseException] = []
        task: asyncio.Task[R] | None = None
        shutdown_event = Event()
        shutdown_at: list[float] = []

        def finished(done: asyncio.Task[R]) -> None:
            if not done.cancelled():
                error = done.exception()
                if error is None:
                    completed.append(done.result())
                else:
                    failed.append(error)
            unwound.set_result(None)

        def start() -> None:
            nonlocal task
            token = SHUTDOWN_CANCEL.set(shutdown_event) if interrupt_on_shutdown else None
            try:
                task = loop_thread.loop.create_task(coroutine)
            finally:
                if token is not None:
                    SHUTDOWN_CANCEL.reset(token)
            task.add_done_callback(finished)
            if interrupt_on_shutdown and shutdown_event.is_set():
                task.cancel()

        def cancel() -> None:
            if task is not None:
                task.cancel()

        def interrupt_for_shutdown() -> None:
            # Called while holding self._inflight_lock.
            if not shutdown_at:
                shutdown_at.append(time.monotonic())
            shutdown_event.set()
            try:
                loop_thread.loop.call_soon_threadsafe(cancel)
            except RuntimeError:
                pass

        def remaining_cleanup_s() -> float:
            with self._inflight_lock:
                started = shutdown_at[0] if shutdown_at else None
            if started is None:
                return _SHUTDOWN_CLEANUP_S
            return max(0.0, _SHUTDOWN_CLEANUP_S - (time.monotonic() - started))

        def finish_shutdown_unwind(watch: Any) -> R:
            if completed:
                return completed[0]
            try:
                watch.join_blocking(
                    loop_thread.loop,
                    stop_event=shutdown_event,
                    stop_grace_s=remaining_cleanup_s(),
                )
            except (ShutdownWaitExpired, JobTimeLimitExceeded):
                self._replace_blocking_executor()
            if failed:
                LOGGER.warning(
                    "handler on queue %s raised while unwinding for shutdown; requeuing",
                    self._name,
                    exc_info=failed[0],
                )
            raise _DeliveryInterrupted() from None

        if interrupt_on_shutdown:
            with self._inflight_lock:
                self._inflight_cancel = interrupt_for_shutdown
                if self._shutting_down.is_set():
                    shutdown_at.append(time.monotonic())
                    shutdown_event.set()

        # Used instead of EventLoopThread.run_coroutine, which returns one second after
        # the time limit and would let this worker take the next message while a blocking
        # call was still running.
        try:
            with self._guard.watch(
                bound_s, count_attempt=count_attempt, message_id=message_id
            ) as watch:
                loop_thread.loop.call_soon_threadsafe(start)
                try:
                    watch.wait(
                        unwound,
                        stop_event=shutdown_event if interrupt_on_shutdown else None,
                        stop_grace_s=_SHUTDOWN_CLEANUP_S,
                    )
                except ShutdownWaitExpired:
                    if not completed:
                        self._replace_blocking_executor()
                        LOGGER.warning(
                            "handler on queue %s did not unwind within %.0f s of shutdown; "
                            "requeuing",
                            self._name,
                            _SHUTDOWN_CLEANUP_S,
                        )
                        raise _DeliveryInterrupted() from None
                except JobTimeLimitExceeded:
                    if not completed:
                        self._replace_blocking_executor()
                        if interrupt_on_shutdown and shutdown_event.is_set():
                            raise _DeliveryInterrupted() from None
                        raise _DeliveryStuck() from None
                except TimeLimitExceeded:
                    if interrupt_on_shutdown and shutdown_event.is_set():
                        try:
                            watch.wait(
                                unwound,
                                ignore_injected_limit=True,
                                stop_event=shutdown_event,
                                stop_grace_s=remaining_cleanup_s(),
                            )
                        except (ShutdownWaitExpired, JobTimeLimitExceeded):
                            if not completed:
                                self._replace_blocking_executor()
                                raise _DeliveryInterrupted() from None
                        return finish_shutdown_unwind(watch)
                    # Dramatiq injects this once per delivery. This except is that injection.
                    loop_thread.loop.call_soon_threadsafe(cancel)
                    try:
                        watch.wait(
                            unwound,
                            ignore_injected_limit=True,
                            stop_event=shutdown_event if interrupt_on_shutdown else None,
                            stop_grace_s=_SHUTDOWN_CLEANUP_S,
                        )
                        watch.join_blocking(
                            loop_thread.loop,
                            stop_event=shutdown_event if interrupt_on_shutdown else None,
                            stop_grace_s=remaining_cleanup_s(),
                        )
                    except ShutdownWaitExpired:
                        if not completed:
                            self._replace_blocking_executor()
                            raise _DeliveryInterrupted() from None
                    except JobTimeLimitExceeded:
                        # The blocking thread is still inside the handler, or cleanup is queued
                        # behind it so this task never finishes. Free the pool for the hook.
                        if not completed:
                            self._replace_blocking_executor()
                            if failed:
                                LOGGER.error(
                                    "handler on queue %s raised after cancel during backstop wait",
                                    self._name,
                                    exc_info=failed[0],
                                )
                            raise _DeliveryStuck() from None
                    if completed:
                        # The handler took the cancellation and returned, for example after
                        # recording a permanent failure. The delivery is handled: no retry.
                        LOGGER.warning(
                            "handler on queue %s returned after the time limit", self._name
                        )
                        return completed[0]
                    if failed:
                        raise failed[0] from None
                    raise
                if completed:
                    return completed[0]
                if interrupt_on_shutdown and shutdown_event.is_set():
                    return finish_shutdown_unwind(watch)
                if failed:
                    raise failed[0]
                raise concurrent.futures.CancelledError
        finally:
            if interrupt_on_shutdown:
                with self._inflight_lock:
                    if self._inflight_cancel is interrupt_for_shutdown:
                        self._inflight_cancel = None

    @contextmanager
    def _bind(self, handler: JobHandler[T]) -> Iterator[None]:
        """Hold the queue's single consumer slot: a second consumer would unbind this one."""
        if not self._consuming.acquire(blocking=False):
            raise JobQueueError(f"queue {self._name!r} is already being consumed")
        self._handler = handler
        try:
            yield
        finally:
            self._handler = None
            self._consuming.release()

    def _register_actor(
        self, *, time_limit_ms: int, max_retries: int, min_backoff_ms: int
    ) -> Actor[[object], None]:
        queue = self

        @dramatiq.actor(
            broker=self._broker,
            actor_name=self._name,
            queue_name=self._name,
            max_retries=max_retries,
            min_backoff=min_backoff_ms,
            time_limit=time_limit_ms,
            throws=(MalformedJob,),
        )
        def dispatch(payload: object) -> None:
            try:
                queue._dispatch(payload)
            except _DeliveryInterrupted:
                LOGGER.info(
                    "delivery on queue %s interrupted by shutdown; requeuing message",
                    queue._name,
                )
                queue._requeue_for_shutdown(payload)
            except JobDeferred:
                # A new message, so the wait uses none of this delivery's retries.
                queue._defer(payload)
            except MalformedJob as exc:
                queue._end_deferral()
                LOGGER.warning("malformed message on queue %s: %s", queue._name, exc)
                queue._notify_malformed(payload)
                raise
            except (Exception, TimeLimitExceeded) as exc:
                # A retry enqueues this same message. Drop the outage clock first.
                queue._end_deferral()
                if queue._is_last_retry():
                    reported = JobTimeLimitExceeded() if isinstance(exc, TimeLimitExceeded) else exc
                    queue._notify_failed(payload, reported)
                raise
            else:
                queue._end_deferral()

        return dispatch

    def _end_deferral(self) -> None:
        """This delivery was not deferred, so its outage clock is over.

        A retry enqueues the same message. Without these options the next
        deferral starts a new hour.
        """
        current = CurrentMessage.get_current_message()
        if current is None:
            return
        current.options.pop(_OPTION_DEFERRED_SINCE, None)
        current.options.pop(_OPTION_DEFERRALS, None)

    def _defer(self, payload: object) -> None:
        current = CurrentMessage.get_current_message()
        options = current.options if current is not None else {}
        now = current_millis()
        since = _option_int(options, _OPTION_DEFERRED_SINCE)
        if since is not None and now - since >= _DEFER_DEADLINE_MS:
            LOGGER.error(
                "dependency is still unavailable on queue %s. Not sending it again",
                self._name,
            )
            self._notify_failed(payload, JobDeferralExpired())
            return
        deferrals = _option_int(options, _OPTION_DEFERRALS)
        if deferrals is None or deferrals < 0:
            deferrals = 0
        deferrals, delay_ms = compute_backoff(
            deferrals,
            factor=_DEFER_MIN_DELAY_MS,
            max_backoff=_DEFER_MAX_DELAY_MS,
        )
        resend_options: dict[str, Any] = {
            _OPTION_DEFERRED_SINCE: now if since is None else since,
            _OPTION_DEFERRALS: deferrals,
        }
        try:
            self._actor.send_with_options(args=(payload,), delay=delay_ms, **resend_options)
        except redis.RedisError as exc:
            raise JobQueueError(f"could not defer a message on queue {self._name!r}") from exc

    def _requeue_for_shutdown(self, payload: object) -> None:
        """Put an interrupted delivery back on the queue immediately without using a retry.

        If Redis is temporarily unreachable during shutdown, leave the original message
        unacknowledged instead of raising into Dramatiq's retry middleware (which could
        ack/drop or dead-letter the message without running on_failed). Dead-worker
        maintenance reclaims the unacked message once heartbeat_timeout elapses.
        """
        current = CurrentMessage.get_current_message()
        preserved = (
            {
                key: value
                for key, value in current.options.items()
                if key not in _TRANSIENT_MESSAGE_OPTIONS
            }
            if current is not None
            else {}
        )
        envelope: dramatiq.Message[None] = dramatiq.Message(
            queue_name=self._name,
            actor_name=self._name,
            args=(payload,),
            kwargs={},
            options=preserved,
        )
        for attempt in range(_SHUTDOWN_REQUEUE_ATTEMPTS):
            try:
                self._broker.enqueue(envelope)
                return
            except redis.RedisError:
                if attempt + 1 < _SHUTDOWN_REQUEUE_ATTEMPTS:
                    time.sleep(_SHUTDOWN_REQUEUE_RETRY_DELAY_S)
                    continue
                if current is not None:
                    with self._inflight_lock:
                        self._skip_ack_message_ids.add(current.message_id)
                LOGGER.exception(
                    "could not requeue interrupted message on queue %s; leaving message "
                    "unacknowledged for dead-worker recovery",
                    self._name,
                )

    def _dispatch(self, payload: object) -> None:
        if not isinstance(payload, dict):
            raise MalformedJob(f"payload on queue {self._name} is not an object")
        try:
            message = self._model.model_validate(payload)
        except ValidationError as exc:
            raise MalformedJob(
                f"payload on queue {self._name} failed validation: {_validation_summary(exc)}"
            ) from exc
        handler = self._handler
        if handler is None:
            LOGGER.error("no handler set on queue %s; message will be retried", self._name)
            raise JobQueueError(f"no handler set on queue {self._name}")
        try:
            self._on_loop(
                handler.handle(message),
                bound_s=self._delivery_bound_s(),
                count_attempt=True,
                interrupt_on_shutdown=True,
            )
        except _DeliveryStuck:
            LOGGER.error("handler on queue %s was still running at the backstop", self._name)
            self._notify_failed(payload, JobTimeLimitExceeded())

    def _delivery_bound_s(self) -> float:
        """The time limit, plus a grace no longer than the limit and no longer than 60 s."""
        limit_s = self._time_limit_ms / 1000
        return limit_s + min(_BACKSTOP_GRACE_S, limit_s)

    def _is_last_retry(self) -> bool:
        current = CurrentMessage.get_current_message()
        if current is None:
            return True
        retries = int(current.options.get("retries", 0))
        return retries >= self._max_retries

    def _notify_malformed(self, payload: object) -> None:
        handler = self._handler
        if handler is None:
            return
        try:
            self._on_loop(
                handler.on_malformed(payload),
                bound_s=self._time_limit_ms / 1000,
                count_attempt=True,
            )
        except Exception:
            LOGGER.exception("on_malformed hook failed on queue %s", self._name)

    def _notify_failed(self, payload: object, exc: BaseException) -> None:
        handler = self._handler
        if handler is None:
            return
        try:
            message = self._model.model_validate(payload)
        except ValidationError:
            self._notify_malformed(payload)
            return
        try:
            self._on_loop(
                handler.on_failed(message, exc),
                bound_s=self._time_limit_ms / 1000,
                count_attempt=True,
            )
        except Exception:
            LOGGER.exception("on_failed hook failed on queue %s", self._name)


class DramatiqJobSubmitter(JobSubmitter[BaseModel]):
    """Sends to a queue that another process consumes.

    That process owns retries and the time limit. This one registers no actor,
    so it cannot be started as a consumer.
    """

    def __init__(self, *, name: str, broker: Broker) -> None:
        _require_queue_name(name)
        self._name = name
        self._broker = broker
        broker.declare_queue(name)

    @classmethod
    def from_redis(
        cls,
        url: str,
        *,
        password: SecretStr | None = None,
        name: str,
        timeout_s: float = _DEFAULT_REDIS_TIMEOUT_S,
        namespace: str = _DEFAULT_BROKER_NAMESPACE,
    ) -> "DramatiqJobSubmitter":
        """A submitter backed by Redis. The broker stays inside this object.

        password is for a url that holds none.
        """
        return cls(
            name=name,
            broker=_create_redis_broker(
                url,
                password=password,
                timeout_s=timeout_s,
                namespace=namespace,
                maintenance_chance=0,
            ),
        )

    async def submit(self, message: BaseModel) -> None:
        await asyncio.to_thread(self._submit, message)

    async def ping(self, timeout_s: float) -> bool:
        """Return True when the underlying Redis broker responds to PING within timeout_s."""
        if not isinstance(self._broker, RedisBroker):
            return False
        client = self._broker.client

        def _ping() -> bool:
            try:
                return bool(client.ping())
            except redis.RedisError:
                return False

        try:
            return await asyncio.wait_for(asyncio.to_thread(_ping), timeout=timeout_s)
        except TimeoutError:
            return False

    def close(self) -> None:
        """Close the underlying Dramatiq broker and its Redis connection pool."""
        _close_broker(self._broker)

    def _submit(self, message: BaseModel) -> None:
        payload = message.model_dump(mode="json")
        # The consumer registers an actor whose name is the queue name.
        envelope: dramatiq.Message[None] = dramatiq.Message(
            queue_name=self._name,
            actor_name=self._name,
            args=(payload,),
            kwargs={},
            options={},
        )
        try:
            self._broker.enqueue(envelope)
        except redis.RedisError as exc:
            raise JobQueueError(f"could not enqueue on queue {self._name!r}") from exc


def _close_broker(broker: Broker) -> None:
    """Close broker and disconnect RedisBroker's underlying client and connection pool."""
    try:
        broker.close()
    finally:
        if isinstance(broker, RedisBroker):
            client = broker.client
            try:
                client.close()
            finally:
                client.connection_pool.disconnect()


def _require_queue_name(name: str) -> None:
    if not _QUEUE_NAME_RE.fullmatch(name):
        raise JobQueueConfigError(
            "queue name must start with a letter or underscore, "
            "followed by letters, digits, dots, dashes, or underscores"
        )


def _create_redis_broker(
    url: str,
    *,
    password: SecretStr | None = None,
    timeout_s: float = _DEFAULT_REDIS_TIMEOUT_S,
    namespace: str = _DEFAULT_BROKER_NAMESPACE,
    heartbeat_timeout_ms: int = _DEFAULT_HEARTBEAT_TIMEOUT_MS,
    maintenance_chance: int = _DEFAULT_MAINTENANCE_CHANCE,
) -> RedisBroker:
    """The Redis broker for one queue. `from_redis` builds a new one on each call.

    password is for a url that holds none. In redis-py, a password in url has priority.
    """
    if timeout_s <= 0:
        raise JobQueueConfigError("timeout_s must be > 0")
    if heartbeat_timeout_ms <= 0:
        raise JobQueueConfigError("heartbeat_timeout_ms must be > 0")
    if not 0 <= maintenance_chance <= MAINTENANCE_SCALE:
        raise JobQueueConfigError(f"maintenance_chance must be between 0 and {MAINTENANCE_SCALE}")
    try:
        client = redis.Redis.from_url(
            url,
            password=password.get_secret_value() if password is not None else None,
            socket_timeout=timeout_s,
            socket_connect_timeout=timeout_s,
        )
    except ValueError as exc:
        # The ValueError text can hold part of the URL: a password with an
        # unescaped "/", "#" or "?" ends up in redis-py's port error.
        raise JobQueueConfigError("invalid Redis URL") from exc
    return RedisBroker(  # type: ignore[no-untyped-call]
        client=client,
        namespace=namespace,
        heartbeat_timeout=heartbeat_timeout_ms,
        maintenance_chance=maintenance_chance,
    )


def _ensure_current_message(broker: Broker) -> None:
    if any(isinstance(middleware, CurrentMessage) for middleware in broker.middleware):
        return
    broker.add_middleware(CurrentMessage())


def _option_int(options: Mapping[str, object], key: str) -> int | None:
    value = options.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _validation_summary(exc: ValidationError) -> str:
    """Field paths and error types only: rejected values never reach the logs."""
    return "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['type']}"
        for error in exc.errors(include_url=False, include_input=False)
    )
