"""Shared claim and failure handling for one queue stage.

The queue runs every handler call on one event loop, so the stage awaits its
database calls directly. What the stage does
after it has claimed the job, and where it records the outcome, is the
subclass's `run`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol
from uuid import UUID

from pydantic import SecretStr

from bioparser.db import engine as database
from bioparser.db import jobs as job_queries
from bioparser.db.engine import DatabaseUnavailableError
from bioparser.jobs import (
    CorruptJobStateError,
    JobNotFoundError,
    JobState,
    JobStatus,
    SafeErrorCode,
)
from bioparser.jobs.queue import (
    JobDeferralExpired,
    JobDeferred,
    JobTimeLimitExceeded,
    is_shutdown_cancellation,
)
from bioparser.jobs.state import WAITING_STATUSES, WaitingService
from bioparser.logging_config import log_context, stopwatch

LOGGER = logging.getLogger(__name__)


class JobMessage(Protocol):
    """A queue message that names one stored job."""

    job_id: UUID


class PermanentJobFailure(Exception):
    """A job error that must be recorded and not retried."""

    def __init__(self, code: SafeErrorCode) -> None:
        self.code = code
        super().__init__(code)


class StageJobHandler[T: JobMessage]:
    """Claim one stage, then let the subclass finish the job.

    A status outside `owned` is left unchanged. A `PermanentJobFailure`
    from `run` is recorded as a safe error. Cancellation by the queue time
    limit, anywhere from the load to the end of `run`, is recorded as
    `timeout` and is not retried. That failure also clears a recorded wait.
    Any other exception is retried.
    `before_claim` may raise `JobDeferred` before the claim. The queue sends the
    message again later without using a retry, and gives up at a deadline. That
    deferral records that the job is waiting for `waiting_for`, the stage's
    service. A deferral because Postgres is not reachable records nothing.
    Any other result drops that outage's clock, so a retry of this message
    starts a new hour if it has to defer. Any other error from `before_claim`
    clears the recorded wait for the same reason, so the next deferral starts a
    new `waiting_since` with that hour. A claim or a failure clears it on every
    other path.
    `on_failed` then marks the job failed when its status allows it.
    """

    def __init__(
        self,
        *,
        database_url: str,
        database_password: SecretStr | None = None,
        owned: frozenset[JobStatus],
        claim_status: JobStatus,
        max_claims: int,
        waiting_for: WaitingService,
        before_claim: Callable[[JobState], Awaitable[None]] | None = None,
    ) -> None:
        if not owned <= WAITING_STATUSES[waiting_for]:
            raise ValueError(f"a stage owning {sorted(owned)} cannot wait for the {waiting_for}")
        self._waiting_for: WaitingService = waiting_for
        self._database_url = database_url
        self._database_password = database_password
        self._owned = owned
        self._claim_status = claim_status
        self._max_claims = max_claims
        self._before_claim = before_claim

    async def aopen(self) -> None:
        await database.open(self._database_url, password=self._database_password)

    async def aclose(self) -> None:
        await database.aclose()

    async def handle(self, message: T) -> None:
        with log_context(job_id=str(message.job_id)):
            await self._handle(message.job_id)

    async def on_malformed(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        try:
            job_id = UUID(payload["job_id"])
        except (KeyError, TypeError, ValueError, AttributeError):
            # UUID() raises AttributeError, not TypeError, for a non-string such as an int.
            return
        with log_context(job_id=str(job_id)):
            recorded = await self._mark_failed(job_id, "internal_error")
            fields = {"stage": self._claim_status, "error_code": "internal_error"}
            if recorded:
                LOGGER.error(
                    "queue message is malformed and can never be processed. "
                    "Marked the job failed (internal_error)",
                    extra=fields,
                )
            else:
                LOGGER.info(
                    "queue message is malformed and can never be processed. "
                    "Not marking the job failed (internal_error)",
                    extra=fields,
                )

    async def on_failed(self, message: T, exc: BaseException) -> None:
        code = _give_up_code(exc)
        with log_context(job_id=str(message.job_id)):
            recorded = await self._mark_failed(message.job_id, code)
            fields = {"stage": self._claim_status, "error_code": code}
            if recorded:
                LOGGER.error(
                    f"giving up after {type(exc).__name__}. Marked the job failed ({code})",
                    extra=fields,
                )
            else:
                LOGGER.info(
                    f"giving up after {type(exc).__name__}. Not marking the job failed ({code})",
                    extra=fields,
                )

    async def run(self, state: JobState) -> None:
        """Do the stage's work. The claim is already stored.

        `state` was read before the claim. The claim changes the status and that
        stage's count. A later write sets only the columns for its outcome.
        """
        raise NotImplementedError

    async def _handle(self, job_id: UUID) -> None:
        try:
            try:
                await self._load_claim_and_run(job_id)
            except asyncio.CancelledError as exc:
                if is_shutdown_cancellation():
                    LOGGER.info("stage interrupted by worker shutdown; message will be requeued")
                    raise
                # The queue's time limit cancelled this attempt. The same attempt
                # would run out of time again, so it is not retried. Clear the
                # request so a later await on this task is not still cancelled.
                LOGGER.error("stage was cancelled at the time limit")
                task = asyncio.current_task()
                if task is not None:
                    task.uncancel()
                raise PermanentJobFailure("timeout") from exc
        except PermanentJobFailure as exc:
            # mark_failed also clears a recorded wait. It records nothing when the job moved
            # on, for example after a cancel: then the job panels count no failed stage.
            recorded = await self._mark_failed(job_id, exc.code)
            fields = {"stage": self._claim_status, "error_code": exc.code}
            if recorded:
                LOGGER.error(f"stage failed. Marked the job failed ({exc.code})", extra=fields)
            else:
                LOGGER.info(f"stage failed. Not marking the job failed ({exc.code})", extra=fields)

    async def _load_claim_and_run(self, job_id: UUID) -> None:
        try:
            async with database.transaction() as connection:
                state = await job_queries.get(connection, job_id)
            if state is None:
                raise JobNotFoundError(f"no stored state for job {job_id}. Message will be retried")
            if state.status not in self._owned:
                LOGGER.info(f"status is already {state.status!r}. Skipping this delivery")
                return
        except CorruptJobStateError:
            LOGGER.error(
                "stored job state is unreadable. Dropping the message without retry, "
                "the job stays in its stored status"
            )
            return
        except DatabaseUnavailableError as exc:
            LOGGER.warning("Postgres is not reachable: %s", exc)
            raise JobDeferred("Postgres is not reachable") from exc
        if self._before_claim is not None:
            try:
                await self._before_claim(state)
            except JobDeferred:
                await self._record_waiting(state.job_id)
                raise
            except Exception:
                # The queue retries this message and drops its outage clock, so the
                # wait is over too.
                if state.waiting_for is not None:
                    await self._clear_waiting(state.job_id)
                raise
        if not await self._mark_running(state):
            return
        # One line when the stage starts and one when it ends, for the job panels in
        # Grafana. A failure logs its own line with error_code.
        LOGGER.info("stage started", extra={"stage": self._claim_status})
        elapsed_ms = stopwatch()
        try:
            await self.run(state)
        except asyncio.CancelledError:
            if is_shutdown_cancellation():
                await self._release_claim(state.job_id)
            raise
        LOGGER.info(
            "stage finished", extra={"stage": self._claim_status, "duration_ms": elapsed_ms()}
        )

    async def _mark_running(self, state: JobState) -> bool:
        claim = self._claim_status
        try:
            async with database.transaction() as connection:
                outcome = await job_queries.claim(
                    connection,
                    state.job_id,
                    status=claim,
                    from_statuses=self._owned,
                    max_claims=self._max_claims,
                )
        except DatabaseUnavailableError as exc:
            LOGGER.warning("Postgres is not reachable: %s", exc)
            raise JobDeferred("Postgres is not reachable") from exc
        if outcome == "claimed":
            return True
        if outcome == "exhausted":
            LOGGER.error(
                f"{claim} was already claimed {self._max_claims} times. "
                "Marked the job failed (retries_exhausted)",
                extra={"stage": claim, "error_code": "retries_exhausted"},
            )
            return False
        if outcome == "missing":
            LOGGER.info(f"no stored job state exists. Skipping this delivery before {claim}")
            return False
        LOGGER.info(f"job moved on before this delivery could start {claim}. Skipping")
        return False

    async def _release_claim(self, job_id: UUID) -> None:
        """Best-effort claim release on graceful shutdown so restarts do not burn retries."""
        task = asyncio.current_task()
        if task is not None:
            task.uncancel()
        try:
            async with asyncio.timeout(2.0):
                async with database.transaction() as connection:
                    released = await job_queries.release_claim(
                        connection, job_id, status=self._claim_status
                    )
            if released:
                LOGGER.info("released %s claim during worker shutdown", self._claim_status)
        except Exception as exc:  # noqa: BLE001 - shutdown requeue must still proceed
            LOGGER.warning(
                "could not release %s claim during worker shutdown (%s)",
                self._claim_status,
                type(exc).__name__,
            )

    async def _record_waiting(self, job_id: UUID) -> None:
        """Record the wait. The deferral goes ahead even if the write cannot be made."""
        try:
            async with database.transaction() as connection:
                wrote = await job_queries.record_waiting(
                    connection, job_id, self._waiting_for, from_statuses=self._owned
                )
        except DatabaseUnavailableError as exc:
            LOGGER.warning("Postgres is not reachable. Not recording the wait: %s", exc)
            return
        if wrote:
            LOGGER.info(f"recorded that the job is waiting for the {self._waiting_for}")

    async def _clear_waiting(self, job_id: UUID) -> None:
        """Clear a recorded wait before a retry. The delivery's own error stands."""
        try:
            async with database.transaction() as connection:
                cleared = await job_queries.clear_waiting(
                    connection, job_id, from_statuses=self._owned
                )
        except Exception as exc:  # noqa: BLE001 - the clear must not replace the delivery's error
            LOGGER.warning(f"could not clear the wait before the retry ({type(exc).__name__})")
            return
        if cleared:
            LOGGER.info(f"cleared the wait for the {self._waiting_for} before the retry")

    async def _mark_failed(self, job_id: UUID, code: SafeErrorCode) -> bool:
        """Record `failed` when this stage still owns the job. True when the write lands."""
        async with database.transaction() as connection:
            outcome = await job_queries.mark_failed(
                connection, job_id, code, from_statuses=self._owned
            )
        if outcome == "recorded":
            return True
        if outcome == "not_allowed":
            LOGGER.error("job cannot be marked failed.")
            return False
        if outcome == "missing":
            LOGGER.info(f"no stored job state exists. Not marking it failed ({code})")
            return False
        LOGGER.info(f"job already finished or moved on. Not marking it failed ({code})")
        return False


def _give_up_code(exc: BaseException) -> SafeErrorCode:
    """The safe code for a queue that will not send this message again."""
    if isinstance(exc, JobTimeLimitExceeded):
        return "timeout"
    if isinstance(exc, JobDeferralExpired):
        return "deferral_expired"
    return "retries_exhausted"
