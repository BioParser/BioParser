import asyncio
import hashlib
import json
import logging
import tempfile
import threading
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any
from uuid import UUID

import pytest
from dramatiq.brokers.stub import StubBroker
from dramatiq.middleware.time_limit import TimeLimit
from fake_mineru_http import failed_task, fake_mineru
from stubs import MemoryStorage, StubJobs, bind_jobs, clear_jobs

from bioparser.artifact_paths import (
    ARTIFACT_PATH_MAX_SEGMENT_LENGTH,
    PARSE_RESULT_PATH_MAX_LENGTH,
    parse_result_path,
    pdf_path,
)
from bioparser.db import jobs as job_queries
from bioparser.db.engine import DatabaseError, DatabaseUnavailableError
from bioparser.jobs.queue import JobDeferralExpired, JobDeferred, JobTimeLimitExceeded
from bioparser.jobs.queue.dramatiq import DramatiqJobConsumer, DramatiqJobSubmitter
from bioparser.jobs.queue.messages import ParseJobMessage
from bioparser.jobs.state import CorruptJobStateError, JobNotFoundError, JobState
from bioparser.logging_config import setup_logging
from bioparser.parser.backend.factory import get_parser
from bioparser.parser.errors import (
    ParserBackendUnavailableError,
    ParserProcessError,
    ParserTimeoutError,
    UnsupportedDocumentError,
)
from bioparser.parser.models import (
    PARSER_ARTIFACT_SCHEMA_VERSION,
    BlockKind,
    BlockRole,
    ContentBlock,
    Page,
    ParserArtifact,
    ParserInfo,
    TextContent,
)
from bioparser.parser.protocol import PdfParser
from bioparser.parser_names import PARSER_VERSIONS
from bioparser.services.mineru.client import MinerUClient
from bioparser.worker.parse.before_claim import mineru_before_claim
from bioparser.worker.parse.config import DEFAULT_PARSE_MAX_RETRIES
from bioparser.worker.parse.handler import ParseJobHandler

JOB_ID = UUID("3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34")
PDF_BYTES = b"%PDF-1.4"
PDF_CHECKSUM = hashlib.sha256(PDF_BYTES).hexdigest()
RESULT_PATH = parse_result_path(PDF_CHECKSUM, ["mineru", PARSER_VERSIONS["mineru"], "standard"])
CREATED_AT = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _stub_job_queries(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    bind_jobs(monkeypatch)
    yield
    clear_jobs()


async def _mineru_up(_base_url: str) -> bool:
    return True


@pytest.fixture(autouse=True)
def _mineru_ready_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(MinerUClient, "ping", _mineru_up)


def _storage() -> MemoryStorage:
    return MemoryStorage({pdf_path(PDF_CHECKSUM): PDF_BYTES})


class RecordingParser:
    def __init__(
        self,
        artifact: ParserArtifact,
        *,
        error: BaseException | None = None,
        segments: list[str] | Callable[[JobState], list[str]] | None = None,
    ) -> None:
        self.artifact = artifact
        self.error = error
        self._segments = segments
        self.paths: list[bytes] = []

    def artifact_path_segments(self, job: JobState) -> list[str]:
        if callable(self._segments):
            return self._segments(job)
        if self._segments is not None:
            return list(self._segments)
        return [job.parser, PARSER_VERSIONS[job.parser], "standard"]

    async def parse(self, path: Path) -> ParserArtifact:
        self.paths.append(path.read_bytes())
        if self.error is not None:
            raise self.error
        return self.artifact


def _artifact() -> ParserArtifact:
    return ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="a" * 64,
        parser=ParserInfo(name="mineru", version="1", configuration={}),
        pages=[
            Page(
                page_number=1,
                width=100.0,
                height=100.0,
                blocks=[
                    ContentBlock(
                        block_id="b0",
                        order=0,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        content=TextContent(text="Hello"),
                    )
                ],
            )
        ],
    )


def _queued() -> JobState:
    return JobState(
        job_id=JOB_ID,
        status="queued",
        parser="mineru",
        extractor="default",
        document_checksum=PDF_CHECKSUM,
        created_at=CREATED_AT,
    )


def _message(**overrides: object) -> ParseJobMessage:
    data: dict[str, object] = {
        "job_id": str(JOB_ID),
    }
    data.update(overrides)
    return ParseJobMessage.model_validate(data)


def _handler(
    jobs: StubJobs,
    storage: MemoryStorage,
    parser: RecordingParser,
    *,
    factory: Callable[[str], PdfParser] | None = None,
    max_claims: int = DEFAULT_PARSE_MAX_RETRIES + 1,
    enqueue: Callable[[UUID], Awaitable[None]] | None = None,
) -> ParseJobHandler:
    def _factory(name: str) -> PdfParser:
        if name != "mineru":
            raise ParserBackendUnavailableError(name)
        return parser

    return ParseJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        parser_factory=factory or _factory,
        max_claims=max_claims,
        enqueue_extraction=enqueue,
        before_claim=mineru_before_claim("http://mineru:8000"),
    )


def test_success_stores_artifact_and_marks_parsed() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    parser = RecordingParser(_artifact())
    handler = _handler(jobs, storage, parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert parser.paths == [b"%PDF-1.4"]
    assert jobs.state is not None
    assert jobs.state.status == "parsed"
    assert jobs.state.parse_result_ref == RESULT_PATH
    assert jobs.state.claims("parsing") == 1
    stored = asyncio.run(storage.retrieve(RESULT_PATH))
    restored = ParserArtifact.model_validate_json(stored)
    assert restored == _artifact()
    assert storage.metadata[RESULT_PATH].created_by == "parser-worker"


def _stage_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == "bioparser.worker.stage"]


def test_a_parse_logs_its_start_and_its_duration(caplog: pytest.LogCaptureFixture) -> None:
    jobs = StubJobs(_queued())
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    with caplog.at_level(logging.INFO, logger="bioparser.worker.stage"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    started, finished = _stage_records(caplog)
    assert (started.getMessage(), started.stage) == ("stage started", "parsing")  # type: ignore[attr-defined]
    assert (finished.getMessage(), finished.stage) == ("stage finished", "parsing")  # type: ignore[attr-defined]
    assert finished.duration_ms >= 0  # type: ignore[attr-defined]
    assert all(record.levelno == logging.INFO for record in (started, finished))


def test_a_failed_parse_logs_its_error_code_and_no_finish(
    caplog: pytest.LogCaptureFixture,
) -> None:
    jobs = StubJobs(_queued())
    parser = RecordingParser(_artifact(), error=UnsupportedDocumentError("empty"))
    handler = _handler(jobs, _storage(), parser)
    with caplog.at_level(logging.INFO, logger="bioparser.worker.stage"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    messages = [record.getMessage() for record in _stage_records(caplog)]
    assert messages == ["stage started", "stage failed. Marked the job failed (invalid_pdf)"]
    failed = _stage_records(caplog)[-1]
    assert (failed.levelno, failed.stage, failed.error_code) == (  # type: ignore[attr-defined]
        logging.ERROR,
        "parsing",
        "invalid_pdf",
    )


def test_a_failed_parse_of_a_cancelled_job_logs_no_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    jobs = StubJobs(_queued())

    class CancelThenFail(RecordingParser):
        async def parse(self, path: Path) -> ParserArtifact:
            assert jobs.state is not None
            await jobs.cancel_unfinished(None, jobs.state.job_id)
            raise UnsupportedDocumentError("empty")

    handler = _handler(jobs, _storage(), CancelThenFail(_artifact()))
    with caplog.at_level(logging.INFO, logger="bioparser.worker.stage"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None and jobs.state.status == "cancelled"
    last = _stage_records(caplog)[-1]
    assert (last.getMessage(), last.levelno) == (
        "stage failed. Not marking the job failed (invalid_pdf)",
        logging.INFO,
    )
    assert last.error_code == "invalid_pdf"  # type: ignore[attr-defined]


def test_a_start_at_the_claim_cap_logs_its_error_code(caplog: pytest.LogCaptureFixture) -> None:
    jobs = StubJobs(_queued())
    parser = RecordingParser(_artifact(), error=RuntimeError("backend blip"))
    handler = _handler(jobs, _storage(), parser, max_claims=1)
    with pytest.raises(RuntimeError, match="backend blip"):
        asyncio.run(handler.handle(_message()))
    parser.error = None
    with caplog.at_level(logging.INFO, logger="bioparser.worker.stage"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    errors = [record for record in _stage_records(caplog) if record.levelno == logging.ERROR]
    assert [record.getMessage() for record in errors] == [
        "parsing was already claimed 1 times. Marked the job failed (retries_exhausted)"
    ]
    assert (errors[0].stage, errors[0].error_code) == (  # type: ignore[attr-defined]
        "parsing",
        "retries_exhausted",
    )


def test_a_skipped_delivery_logs_no_stage_start(caplog: pytest.LogCaptureFixture) -> None:
    jobs = StubJobs(_queued())
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    with caplog.at_level(logging.INFO, logger="bioparser.worker.stage"):
        asyncio.run(handler.handle(_message()))
        caplog.clear()
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert [record.getMessage() for record in _stage_records(caplog)] == [
        "status is already 'parsed'. Skipping this delivery"
    ]


async def _record(woken: list[UUID], job_id: UUID) -> None:
    woken.append(job_id)


def test_success_wakes_the_extractor_and_a_duplicate_wakes_it_again() -> None:
    jobs = StubJobs(_queued())
    woken: list[UUID] = []
    handler = _handler(
        jobs,
        _storage(),
        RecordingParser(_artifact()),
        enqueue=lambda job_id: _record(woken, job_id),
    )
    message = _message()
    asyncio.run(handler.handle(message))
    asyncio.run(handler.handle(message))
    asyncio.run(handler.aclose())

    assert woken == [JOB_ID, JOB_ID]
    assert jobs.state is not None
    assert jobs.state.status == "parsed"


def test_a_lost_wake_up_is_sent_again_on_the_next_delivery() -> None:
    jobs = StubJobs(_queued())
    calls = 0

    async def _enqueue(job_id: UUID) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("queue down")

    handler = _handler(jobs, _storage(), RecordingParser(_artifact()), enqueue=_enqueue)
    message = _message()
    with pytest.raises(RuntimeError, match="queue down"):
        asyncio.run(handler.handle(message))
    assert jobs.state is not None
    assert jobs.state.status == "parsed"

    asyncio.run(handler.handle(message))
    asyncio.run(handler.aclose())
    assert calls == 2
    assert jobs.state.status == "parsed"


def test_duplicate_delivery_does_not_parse_again() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    parser = RecordingParser(_artifact())
    handler = _handler(jobs, storage, parser)
    message = _message()
    asyncio.run(handler.handle(message))
    stored = asyncio.run(storage.retrieve(RESULT_PATH))
    asyncio.run(handler.handle(message))
    asyncio.run(handler.aclose())

    assert parser.paths == [b"%PDF-1.4"]
    assert storage.stores == 1
    assert asyncio.run(storage.retrieve(RESULT_PATH)) == stored
    assert jobs.state is not None
    assert jobs.state.status == "parsed"


def test_claim_is_counted_and_a_further_start_stops_at_the_cap() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    parser = RecordingParser(_artifact(), error=RuntimeError("backend blip"))
    handler = _handler(jobs, storage, parser, max_claims=1)
    with pytest.raises(RuntimeError, match="backend blip"):
        asyncio.run(handler.handle(_message()))
    assert jobs.state is not None
    assert jobs.state.claims("parsing") == 1

    parser.error = None
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert len(parser.paths) == 1
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "retries_exhausted"
    assert jobs.state.failed_stage == "parsing"
    assert jobs.state.claims("parsing") == 1


def test_retry_after_parser_error_can_succeed() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    parser = RecordingParser(_artifact(), error=RuntimeError("backend blip"))
    handler = _handler(jobs, storage, parser)
    message = _message()
    with pytest.raises(RuntimeError, match="backend blip"):
        asyncio.run(handler.handle(message))
    assert jobs.state is not None
    assert jobs.state.status == "parsing"

    parser.error = None
    asyncio.run(handler.handle(message))
    asyncio.run(handler.aclose())
    assert jobs.state.status == "parsed"  # type: ignore[comparison-overlap]
    assert jobs.state.claims("parsing") == 2
    assert len(parser.paths) == 2


def test_parser_comes_from_job_state() -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    seen: list[str] = []

    def _factory(name: str) -> PdfParser:
        seen.append(name)
        raise ParserBackendUnavailableError(name)

    handler = ParseJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        parser_factory=_factory,
        max_claims=DEFAULT_PARSE_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert seen == ["mineru"]
    assert jobs.state is not None
    assert jobs.state.error_code == "parse_failed"


def test_malformed_message_fails_the_job() -> None:
    jobs = StubJobs(_queued())
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    asyncio.run(handler.on_malformed({"job_id": str(JOB_ID), "extra": "nope"}))
    asyncio.run(handler.aclose())
    assert jobs.state is not None
    assert jobs.state.error_code == "internal_error"


def test_unsupported_document_is_invalid_pdf() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    parser = RecordingParser(_artifact(), error=UnsupportedDocumentError("empty"))
    handler = _handler(jobs, storage, parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.error_code == "invalid_pdf"


def test_missing_input_fails_without_retry() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    storage.payloads.clear()
    parser = RecordingParser(_artifact())
    handler = _handler(jobs, storage, parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.error_code == "internal_error"
    assert parser.paths == []


def test_parser_without_a_version_is_internal_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bioparser.parser.backend.mineru.parser.PARSER_VERSIONS", {})
    jobs = StubJobs(_queued())
    parser = get_parser("mineru")
    handler = _handler(
        jobs,
        _storage(),
        RecordingParser(_artifact()),
        factory=lambda _name: parser,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_parser_returning_empty_segments_is_internal_error() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    parser = RecordingParser(_artifact(), segments=[])
    handler = _handler(jobs, storage, parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert parser.paths == []
    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_postgres_unreachable_defers_without_claiming() -> None:
    jobs = StubJobs(_queued())
    jobs.get_error = DatabaseUnavailableError("Postgres query failed: OperationalError")
    parser = RecordingParser(_artifact())
    handler = _handler(jobs, _storage(), parser)
    with pytest.raises(JobDeferred, match="Postgres is not reachable"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "queued"
    assert jobs.state.claims("parsing") == 0
    assert jobs.state.waiting_for is None
    assert "job_state.record_waiting" not in jobs.events
    assert parser.paths == []


def test_postgres_defer_does_not_run_extract_wake_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    jobs = StubJobs(_queued())
    jobs.get_error = DatabaseUnavailableError("Postgres query failed: OperationalError")
    woken: list[UUID] = []

    async def enqueue(job_id: UUID) -> None:
        woken.append(job_id)

    handler = _handler(
        jobs,
        _storage(),
        RecordingParser(_artifact()),
        enqueue=enqueue,
    )
    with (
        caplog.at_level(logging.ERROR, logger="bioparser.worker.parse.handler"),
        pytest.raises(JobDeferred, match="Postgres is not reachable"),
    ):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert woken == []
    assert "extract message was not sent" not in caplog.text


def test_postgres_unreachable_on_claim_defers_without_claiming() -> None:
    jobs = StubJobs(_queued())
    jobs.claim_error = DatabaseUnavailableError("Postgres query failed: TimeoutError")
    parser = RecordingParser(_artifact())
    handler = _handler(jobs, _storage(), parser)
    with pytest.raises(JobDeferred, match="Postgres is not reachable"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "queued"
    assert jobs.state.claims("parsing") == 0
    assert jobs.state.waiting_for is None
    assert "job_state.record_waiting" not in jobs.events
    assert parser.paths == []


def test_database_error_without_outage_is_not_deferred() -> None:
    jobs = StubJobs(_queued())
    jobs.get_error = DatabaseError("Postgres query failed: IntegrityError")
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    with pytest.raises(DatabaseError):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())


async def _mineru_down(_base_url: str) -> bool:
    return False


def test_mineru_down_defers_before_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    parser = RecordingParser(_artifact())
    monkeypatch.setattr(MinerUClient, "ping", _mineru_down)

    def factory(name: str) -> PdfParser:
        return parser

    handler = ParseJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        parser_factory=factory,
        max_claims=DEFAULT_PARSE_MAX_RETRIES + 1,
        before_claim=mineru_before_claim("http://mineru:8000"),
    )
    with pytest.raises(JobDeferred, match="mineru-api is not answering"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "queued"
    assert jobs.state.claims("parsing") == 0
    assert parser.paths == []


def _defer_with_mineru_down(jobs: StubJobs) -> None:
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    with pytest.raises(JobDeferred, match="mineru-api is not answering"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())


@pytest.mark.parametrize("status", ["queued", "parsing"])
def test_a_mineru_deferral_records_the_wait(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru", status=status))
    monkeypatch.setattr(MinerUClient, "ping", _mineru_down)
    _defer_with_mineru_down(jobs)

    assert jobs.state is not None
    assert jobs.state.status == status
    assert jobs.state.claims("parsing") == 0
    assert jobs.state.waiting_for == "parser"
    assert jobs.state.waiting_since == jobs.now


def test_a_second_mineru_deferral_keeps_the_start_of_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    monkeypatch.setattr(MinerUClient, "ping", _mineru_down)
    _defer_with_mineru_down(jobs)
    first = jobs.now
    jobs.now = first.replace(hour=9, minute=19)
    _defer_with_mineru_down(jobs)

    assert jobs.state is not None
    assert jobs.state.waiting_for == "parser"
    assert jobs.state.waiting_since == first


def test_a_claim_ends_the_wait() -> None:
    since = datetime(2026, 11, 21, 8, 49, tzinfo=UTC)
    jobs = StubJobs(_queued().with_changes(waiting_for="parser", waiting_since=since))
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "parsed"
    assert jobs.state.waiting_for is None
    assert jobs.state.waiting_since is None


def test_an_expired_wait_fails_the_job_and_ends_the_wait() -> None:
    since = datetime(2026, 11, 21, 8, 49, tzinfo=UTC)
    jobs = StubJobs(
        _queued().with_changes(parser="mineru", waiting_for="parser", waiting_since=since)
    )
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    asyncio.run(handler.on_failed(_message(), JobDeferralExpired()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.waiting_for is None
    assert jobs.state.waiting_since is None


def test_the_wait_is_not_recorded_on_a_job_that_moved_on() -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))

    async def moved_on_then_down(state: JobState) -> None:
        # Another delivery parsed the job between the load and this check.
        jobs.states[str(state.job_id)] = state.with_changes(
            status="parsed", parse_result_ref=RESULT_PATH, parsing_claims=1
        )
        raise JobDeferred("mineru-api is not answering")

    handler = ParseJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        parser_factory=lambda _name: RecordingParser(_artifact()),
        max_claims=DEFAULT_PARSE_MAX_RETRIES + 1,
        before_claim=moved_on_then_down,
    )
    with pytest.raises(JobDeferred):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert "job_state.record_waiting" in jobs.events
    assert jobs.state is not None
    assert jobs.state.status == "parsed"
    assert jobs.state.waiting_for is None


def test_the_deferral_stands_when_the_wait_cannot_be_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    jobs.waiting_error = DatabaseUnavailableError("Postgres query failed: OperationalError")
    monkeypatch.setattr(MinerUClient, "ping", _mineru_down)
    _defer_with_mineru_down(jobs)

    assert jobs.state is not None
    assert jobs.state.status == "queued"
    assert jobs.state.waiting_for is None


def _handler_with_check(
    jobs: StubJobs, check: Callable[[JobState], Awaitable[None]]
) -> ParseJobHandler:
    return ParseJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        parser_factory=lambda _name: RecordingParser(_artifact()),
        max_claims=DEFAULT_PARSE_MAX_RETRIES + 1,
        before_claim=check,
    )


async def _check_raises(_state: JobState) -> None:
    raise RuntimeError("the MinerU check broke")


@pytest.mark.parametrize("status", ["queued", "parsing"])
def test_a_retry_before_the_claim_ends_the_wait(status: str) -> None:
    since = datetime(2026, 11, 21, 8, 49, tzinfo=UTC)
    jobs = StubJobs(
        _queued().with_changes(
            parser="mineru", status=status, waiting_for="parser", waiting_since=since
        )
    )
    handler = _handler_with_check(jobs, _check_raises)
    with pytest.raises(RuntimeError, match="the MinerU check broke"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == status
    assert jobs.state.claims("parsing") == 0
    assert jobs.state.waiting_for is None
    assert jobs.state.waiting_since is None


def _cancel_once_started(handler: ParseJobHandler, started: asyncio.Event) -> asyncio.Task[None]:
    """Cancel the delivery the way the queue's time limit does, once it is stuck."""

    async def run() -> asyncio.Task[None]:
        task = asyncio.create_task(handler.handle(_message()))
        await started.wait()
        task.cancel()
        await task
        return task

    task = asyncio.run(run())
    asyncio.run(handler.aclose())
    return task


def test_a_check_cancelled_at_the_time_limit_is_one_timeout_and_ends_the_wait() -> None:
    since = datetime(2026, 11, 21, 8, 49, tzinfo=UTC)
    jobs = StubJobs(
        _queued().with_changes(parser="mineru", waiting_for="parser", waiting_since=since)
    )
    started = asyncio.Event()

    async def hanging(_state: JobState) -> None:
        started.set()
        await asyncio.Event().wait()

    task = _cancel_once_started(_handler_with_check(jobs, hanging), started)

    assert task.cancelling() == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "timeout"
    assert jobs.state.failed_stage == "queued"
    assert jobs.state.claims("parsing") == 0
    # The failure write clears the wait. It is not a retry, so there is no separate clear.
    assert jobs.state.waiting_for is None
    assert jobs.state.waiting_since is None
    assert "job_state.clear_waiting" not in jobs.events


@pytest.mark.parametrize("query", ["get", "claim"])
def test_a_load_or_claim_cancelled_at_the_time_limit_is_one_timeout(
    monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    jobs = StubJobs(_queued())
    started = asyncio.Event()

    async def hanging(*_args: object, **_kwargs: object) -> None:
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(job_queries, query, hanging)
    task = _cancel_once_started(_handler(jobs, _storage(), RecordingParser(_artifact())), started)

    assert task.cancelling() == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "timeout"
    assert jobs.state.failed_stage == "queued"


def test_the_deferral_after_a_retry_starts_a_new_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    monkeypatch.setattr(MinerUClient, "ping", _mineru_down)
    _defer_with_mineru_down(jobs)
    handler = _handler_with_check(jobs, _check_raises)
    with pytest.raises(RuntimeError):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())
    later = jobs.now.replace(hour=9, minute=19)
    jobs.now = later
    _defer_with_mineru_down(jobs)

    assert jobs.state is not None
    assert jobs.state.waiting_for == "parser"
    assert jobs.state.waiting_since == later


def test_a_retry_with_no_wait_writes_nothing() -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    handler = _handler_with_check(jobs, _check_raises)
    with pytest.raises(RuntimeError):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert "job_state.clear_waiting" not in jobs.events


def test_the_retry_error_stands_when_the_wait_cannot_be_cleared() -> None:
    since = datetime(2026, 11, 21, 8, 49, tzinfo=UTC)
    jobs = StubJobs(
        _queued().with_changes(parser="mineru", waiting_for="parser", waiting_since=since)
    )
    jobs.clear_waiting_error = DatabaseUnavailableError("Postgres query failed: OperationalError")
    handler = _handler_with_check(jobs, _check_raises)
    with pytest.raises(RuntimeError, match="the MinerU check broke"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert "job_state.clear_waiting" in jobs.events
    assert jobs.state is not None
    assert jobs.state.waiting_since == since


def test_unavailable_parser_fails_without_retry() -> None:
    jobs = StubJobs(_queued())

    def broken(_name: str) -> PdfParser:
        raise ParserBackendUnavailableError("nope")

    parser = RecordingParser(_artifact())
    handler = _handler(jobs, _storage(), parser, factory=broken)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert parser.paths == []
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "parse_failed"


def _mineru_handler(url: str) -> ParseJobHandler:
    """A handler that parses through the real MinerU client and parser."""
    return ParseJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        parser_factory=lambda name: get_parser(name, timeout_s=5.0, mineru_base_url=url),
        max_claims=DEFAULT_PARSE_MAX_RETRIES + 1,
        before_claim=mineru_before_claim(url),
    )


def test_a_mineru_failure_is_retried_not_failed_as_invalid_pdf() -> None:
    """MinerU's catch-all parse_failed, through the real client, is not a judged document."""
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    with fake_mineru(failed_task("parse_failed")) as mineru:
        handler = _mineru_handler(mineru.url)
        with pytest.raises(ParserProcessError, match="parse_failed"):
            asyncio.run(handler.handle(_message()))
        asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "parsing"


def test_a_pdf_mineru_judged_unreadable_fails_as_invalid_pdf_without_retry() -> None:
    """MinerU 4.2 names a corrupted or encrypted PDF; the same PDF would fail the same way."""
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    with fake_mineru(failed_task("file_encrypted")) as mineru:
        handler = _mineru_handler(mineru.url)
        asyncio.run(handler.handle(_message()))
        asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "invalid_pdf"


@pytest.mark.parametrize("error", [ParserTimeoutError("too slow"), asyncio.CancelledError()])
def test_parser_timeout_fails_with_timeout_without_retry(error: BaseException) -> None:
    """Both the parser's own limit and the queue's cancellation at its time limit end the job as a timeout."""

    class _SlowParser:
        def artifact_path_segments(self, job: JobState) -> list[str]:
            return ["mineru", "1"]

        async def parse(self, path: Path) -> ParserArtifact:
            raise error

    jobs = StubJobs(_queued())
    handler = _handler(
        jobs, _storage(), RecordingParser(_artifact()), factory=lambda _name: _SlowParser()
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "timeout"


def test_a_cancelled_stage_clears_the_request_before_recording_timeout() -> None:
    """The failure write runs after the swallowed cancellation is cleared."""
    started = asyncio.Event()

    class _HangingParser:
        def artifact_path_segments(self, job: JobState) -> list[str]:
            return ["mineru", "1"]

        async def parse(self, path: Path) -> ParserArtifact:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("the cancellation never reached the parser")

    jobs = StubJobs(_queued())
    handler = _handler(
        jobs, _storage(), RecordingParser(_artifact()), factory=lambda _name: _HangingParser()
    )

    async def run() -> asyncio.Task[None]:
        task = asyncio.create_task(handler.handle(_message()))
        await started.wait()
        task.cancel()
        await task
        return task

    task = asyncio.run(run())
    asyncio.run(handler.aclose())

    assert task.cancelling() == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "timeout"


def test_invalid_existing_artifact_fails_the_job() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    invalid = b'{"old":true}'
    storage.payloads[RESULT_PATH] = invalid
    parser = RecordingParser(_artifact())
    handler = _handler(jobs, storage, parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert parser.paths == []
    assert storage.stores == 0
    assert asyncio.run(storage.retrieve(RESULT_PATH)) == invalid
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_different_valid_artifact_is_reused_without_parsing() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    stored = _artifact().model_copy(update={"checksum": "b" * 64}).model_dump_json().encode()
    storage.payloads[RESULT_PATH] = stored
    parser = RecordingParser(_artifact())
    handler = _handler(jobs, storage, parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert parser.paths == []
    assert storage.stores == 0
    assert asyncio.run(storage.retrieve(RESULT_PATH)) == stored
    assert jobs.state is not None
    assert jobs.state.status == "parsed"
    assert jobs.state.parse_result_ref == RESULT_PATH


def test_identical_existing_artifact_is_reused() -> None:
    jobs = StubJobs(_queued().with_changes(status="parsing"))
    storage = _storage()
    payload = _artifact().model_dump_json().encode()
    storage.payloads[RESULT_PATH] = payload
    parser = RecordingParser(_artifact())
    handler = _handler(jobs, storage, parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "parsed"
    assert jobs.state.parse_result_ref == RESULT_PATH


def test_missing_job_state_is_retried() -> None:
    jobs = StubJobs(None)
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    with pytest.raises(JobNotFoundError):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())


class CorruptJobs(StubJobs):
    async def get(self, connection: object, job_id: object) -> JobState | None:
        raise CorruptJobStateError(str(job_id))


def test_corrupt_state_is_dropped_without_retry() -> None:
    handler = _handler(CorruptJobs(None), _storage(), RecordingParser(_artifact()))
    asyncio.run(
        handler.handle(_message())
    )  # returns instead of raising, so the queue does not retry
    asyncio.run(handler.aclose())


def test_on_failed_tolerates_corrupt_state() -> None:
    handler = _handler(CorruptJobs(None), _storage(), RecordingParser(_artifact()))
    asyncio.run(handler.on_failed(_message(), RuntimeError("late")))
    asyncio.run(handler.aclose())


def test_on_failed_records_timeout(capsys: pytest.CaptureFixture[str]) -> None:
    setup_logging("INFO")
    jobs = StubJobs(_queued().with_changes(status="parsing"))
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    asyncio.run(handler.on_failed(_message(), JobTimeLimitExceeded()))
    asyncio.run(handler.aclose())
    assert jobs.state is not None
    assert jobs.state.error_code == "timeout"
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert any("Marked the job failed (timeout)" in r["msg"] for r in records)


def test_on_failed_does_not_reopen_a_finished_job(capsys: pytest.CaptureFixture[str]) -> None:
    setup_logging("INFO")
    finished = _queued().with_changes(
        status="parsed", parse_result_ref="7c2e1d3b-8e55-4f2b-ad4c-3a9f6b1e7d22"
    )
    jobs = StubJobs(finished)
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    asyncio.run(handler.on_failed(_message(), RuntimeError("late")))
    asyncio.run(handler.aclose())
    assert jobs.state == finished
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert any("Not marking the job failed (retries_exhausted)" in r["msg"] for r in records)
    assert not any("Marked the job failed" in r["msg"] for r in records)


@pytest.mark.parametrize("status", ["parsed", "extracting", "done"])
def test_job_past_the_parse_stage_is_left_alone(status: str) -> None:
    fields: dict[str, object] = {
        "status": status,
        "parse_result_ref": "7c2e1d3b-8e55-4f2b-ad4c-3a9f6b1e7d22",
    }
    if status == "done":
        fields["extract_result_ref"] = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
    later = _queued().with_changes(**fields)
    jobs = StubJobs(later)
    parser = RecordingParser(_artifact())
    handler = _handler(jobs, _storage(), parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())
    assert parser.paths == []
    assert jobs.state == later


def test_malformed_message_with_non_string_job_id_is_ignored() -> None:
    jobs = StubJobs(_queued())
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    asyncio.run(handler.on_malformed({"job_id": 12345}))  # must not raise
    asyncio.run(handler.aclose())
    assert jobs.state == _queued()


def test_killed_parser_process_is_retried_not_failed_as_invalid_pdf() -> None:
    jobs = StubJobs(_queued())
    parser = RecordingParser(_artifact(), error=ParserProcessError("killed by signal 9"))
    handler = _handler(jobs, _storage(), parser)
    with pytest.raises(ParserProcessError):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "parsing"


def test_records_logged_while_a_job_runs_carry_its_job_id(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class _LoggingParser:
        def artifact_path_segments(self, job: JobState) -> list[str]:
            return ["mineru", "1"]

        async def parse(self, path: Path) -> ParserArtifact:
            logging.getLogger("bioparser.parser.test").info("parsing")
            return _artifact()

    setup_logging("INFO")
    handler = _handler(
        StubJobs(_queued()),
        _storage(),
        RecordingParser(_artifact()),
        factory=lambda _name: _LoggingParser(),
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    records = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    [parsing] = [r for r in records if r["msg"] == "parsing"]
    assert parsing["job_id"] == str(JOB_ID)


# The handler behind the real queue: delivery, retries and the time limit are Dramatiq's.


def _consume(handler: ParseJobHandler, *, max_retries: int, time_limit_ms: int = 60_000) -> None:
    """Submit the job and run it to the end through a real queue on an in-memory broker."""
    broker = StubBroker(fail_fast_default=False)
    try:
        (time_limit,) = [m for m in broker.middleware if isinstance(m, TimeLimit)]
        time_limit.manager.interval = 0.05  # type: ignore[union-attr]
        queue = DramatiqJobConsumer(
            name="parse",
            model=ParseJobMessage,
            broker=broker,
            max_retries=max_retries,
            min_backoff_ms=1,
            time_limit_ms=time_limit_ms,
            worker_timeout_ms=50,
        )
        asyncio.run(DramatiqJobSubmitter(name="parse", broker=broker).submit(_message()))
        queue.consume(handler, until_empty=True)
    finally:
        asyncio.run(handler.aclose())
        broker.flush_all()
        broker.close()


def test_exhausted_wake_retries_try_once_more_when_the_job_is_parsed() -> None:
    jobs = StubJobs(_queued())
    calls: list[UUID] = []

    async def _enqueue(job_id: UUID) -> None:
        calls.append(job_id)
        raise RuntimeError("queue down")

    handler = _handler(jobs, _storage(), RecordingParser(_artifact()), enqueue=_enqueue)
    _consume(handler, max_retries=1)

    assert jobs.state is not None
    assert jobs.state.status == "parsed"
    assert jobs.state.error_code is None
    # Two deliveries, then on_failed sends the wake-up that those deliveries could not.
    assert calls == [JOB_ID, JOB_ID, JOB_ID]


def test_a_job_runs_from_the_queue_to_parsed() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    parser = RecordingParser(_artifact())

    _consume(_handler(jobs, storage, parser), max_retries=3)

    assert jobs.state is not None
    assert jobs.state.status == "parsed"
    assert len(parser.paths) == 1
    assert storage.stores == 1


def test_a_failing_parse_is_retried_then_fails_the_job() -> None:
    jobs = StubJobs(_queued())
    parser = RecordingParser(_artifact(), error=RuntimeError("boom"))

    _consume(_handler(jobs, _storage(), parser, max_claims=3), max_retries=2)

    assert len(parser.paths) == 3
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "retries_exhausted"
    assert jobs.state.failed_stage == "parsing"


def test_claim_cap_stops_retries_that_the_queue_would_still_allow() -> None:
    """A job started max_claims times is not parsed again, even with retries left."""
    jobs = StubJobs(_queued())
    parser = RecordingParser(_artifact(), error=RuntimeError("boom"))

    _consume(_handler(jobs, _storage(), parser, max_claims=2), max_retries=5)

    assert len(parser.paths) == 2
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "retries_exhausted"
    assert jobs.state.failed_stage == "parsing"


def test_an_expired_mineru_deferral_records_the_stage() -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    asyncio.run(handler.on_failed(_message(), JobDeferralExpired()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "deferral_expired"
    assert jobs.state.failed_stage == "queued"


def test_an_expired_postgres_deferral_uses_the_same_code() -> None:
    jobs = StubJobs(_queued().with_changes(status="parsing", parsing_claims=1))
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    asyncio.run(handler.on_failed(_message(), JobDeferralExpired()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.error_code == "deferral_expired"
    assert jobs.state.failed_stage == "parsing"


def test_queue_time_limit_fails_the_job_as_timeout_without_retry() -> None:
    class _HangingParser:
        calls = 0

        def artifact_path_segments(self, job: JobState) -> list[str]:
            return ["mineru", "1"]

        async def parse(self, path: Path) -> ParserArtifact:
            _HangingParser.calls += 1
            await asyncio.sleep(30)
            raise AssertionError("the time limit never interrupted the parse")

    jobs = StubJobs(_queued())
    handler = _handler(
        jobs, _storage(), RecordingParser(_artifact()), factory=lambda _name: _HangingParser()
    )

    _consume(handler, max_retries=3, time_limit_ms=200)

    assert _HangingParser.calls == 1
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "timeout"


def test_second_job_with_the_same_pdf_reuses_the_artifact() -> None:
    storage = _storage()
    parser = RecordingParser(_artifact())
    first = StubJobs(_queued())
    handler = _handler(first, storage, parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    other_id = UUID("9d0c6a52-1b7e-4c3f-a2d8-5e6f7a8b9c01")
    second = StubJobs(_queued().with_changes(job_id=other_id))
    handler = _handler(second, storage, parser)
    asyncio.run(handler.handle(_message(job_id=str(other_id))))
    asyncio.run(handler.aclose())

    assert parser.paths == [PDF_BYTES]  # parsed once
    assert second.state is not None
    assert second.state.status == "parsed"
    assert second.state.parse_result_ref == RESULT_PATH


def test_the_mineru_result_path_has_the_tier_as_its_last_segment() -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    mineru_version = PARSER_VERSIONS["mineru"]
    parser = RecordingParser(_artifact(), segments=["mineru", mineru_version, "standard"])
    handler = ParseJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        parser_factory=lambda _name: parser,
        max_claims=DEFAULT_PARSE_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.parse_result_ref == (
        f"pdf/{PDF_CHECKSUM}/parsed/mineru/{mineru_version}/standard"
    )


def test_each_backend_gets_its_own_result_path() -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    storage = _storage()
    mineru_version = PARSER_VERSIONS["mineru"]
    parser = RecordingParser(_artifact(), segments=["mineru", mineru_version, "basic"])
    handler = _handler(jobs, storage, parser, factory=lambda _name: parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.parse_result_ref == parse_result_path(
        PDF_CHECKSUM, ["mineru", mineru_version, "basic"]
    )


def test_too_long_parser_configuration_is_hashed_on_the_path() -> None:
    segments = ["mineru", PARSER_VERSIONS["mineru"], "a" * 100, "b" * 100]
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    storage = _storage()
    parser = RecordingParser(_artifact(), segments=segments)
    handler = _handler(jobs, storage, parser, factory=lambda _name: parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.parse_result_ref == parse_result_path(PDF_CHECKSUM, segments)
    assert len(jobs.state.parse_result_ref) <= PARSE_RESULT_PATH_MAX_LENGTH


@pytest.mark.parametrize(
    "bad_segments",
    [
        ["mineru", PARSER_VERSIONS["mineru"], "x" * (ARTIFACT_PATH_MAX_SEGMENT_LENGTH + 1)],
        ["mineru", PARSER_VERSIONS["mineru"], "bad segment", "a" * 100, "b" * 100],
    ],
)
def test_overlong_or_illegal_parser_segment_with_long_siblings_is_internal_error(
    bad_segments: list[str],
) -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    storage = _storage()
    parser = RecordingParser(_artifact(), segments=bad_segments)
    handler = _handler(jobs, storage, parser, factory=lambda _name: parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert parser.paths == []
    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_short_illegal_parser_configuration_is_internal_error() -> None:
    jobs = StubJobs(_queued().with_changes(parser="mineru"))
    storage = _storage()
    parser = RecordingParser(
        _artifact(), segments=["mineru", PARSER_VERSIONS["mineru"], "bad segment"]
    )
    handler = _handler(jobs, storage, parser, factory=lambda _name: parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert parser.paths == []
    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_job_scoped_parser_segments_avoid_reusing_previous_job_artifact() -> None:
    storage = _storage()
    mineru_version = PARSER_VERSIONS["mineru"]
    parser = RecordingParser(
        _artifact(),
        segments=lambda job: ["mineru", mineru_version, "standard", str(job.job_id)],
    )
    first = StubJobs(_queued())
    handler = _handler(first, storage, parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    other_id = UUID("9d0c6a52-1b7e-4c3f-a2d8-5e6f7a8b9c01")
    second = StubJobs(_queued().with_changes(job_id=other_id))
    handler = _handler(second, storage, parser)
    asyncio.run(handler.handle(_message(job_id=str(other_id))))
    asyncio.run(handler.aclose())

    assert len(parser.paths) == 2
    assert first.state is not None and second.state is not None
    assert first.state.parse_result_ref == parse_result_path(
        PDF_CHECKSUM, ["mineru", mineru_version, "standard", str(JOB_ID)]
    )
    assert second.state.parse_result_ref == parse_result_path(
        PDF_CHECKSUM, ["mineru", mineru_version, "standard", str(other_id)]
    )


def test_the_parser_reads_a_closed_temp_file_that_is_removed_afterwards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows refuses to open a file by name while another handle has it open (#219)."""
    handles: list[Any] = []
    named_temporary_file = tempfile.NamedTemporaryFile

    def recording(*args: Any, **kwargs: Any) -> Any:
        handle = named_temporary_file(*args, **kwargs)
        handles.append(handle)
        return handle

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", recording)
    seen: list[tuple[bool, Path]] = []

    class _ClosedFileParser(RecordingParser):
        async def parse(self, path: Path) -> ParserArtifact:
            seen.append((handles[-1].closed, path))
            return await super().parse(path)

    jobs = StubJobs(_queued())
    parser = _ClosedFileParser(_artifact())
    handler = _handler(jobs, _storage(), parser)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert [closed for closed, _ in seen] == [True]  # our handle is closed during the parse
    assert parser.paths == [PDF_BYTES]  # the parser still read the whole PDF
    assert not seen[0][1].exists()  # and the file is gone afterwards
    assert jobs.state is not None
    assert jobs.state.status == "parsed"


# --- a cancelled job ---------------------------------------------------------


class CancellingParser(RecordingParser):
    """Cancels the job while the parse runs, as a curator would from the job page."""

    def __init__(self, jobs: StubJobs, *, error: BaseException | None = None) -> None:
        super().__init__(_artifact(), error=error)
        self.jobs = jobs

    async def parse(self, path: Path) -> ParserArtifact:
        assert await self.jobs.cancel_unfinished(None, JOB_ID) == "cancelled"
        return await super().parse(path)


def test_a_delivery_for_a_cancelled_job_is_skipped(caplog: pytest.LogCaptureFixture) -> None:
    jobs = StubJobs(_queued().with_changes(status="cancelled", cancelled_stage="queued"))
    parser = RecordingParser(_artifact())
    woken: list[UUID] = []

    async def enqueue(job_id: UUID) -> None:
        woken.append(job_id)

    handler = _handler(jobs, _storage(), parser, enqueue=enqueue)
    with caplog.at_level(logging.INFO, logger="bioparser.worker.stage"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert parser.paths == []
    assert woken == []
    assert jobs.state is not None
    assert jobs.state.status == "cancelled"
    assert jobs.state.claims("parsing") == 0
    assert "status is already 'cancelled'. Skipping this delivery" in caplog.text
    assert all(record.levelno == logging.INFO for record in caplog.records)


def test_a_parse_that_ends_after_a_cancel_is_stored_but_not_recorded() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    woken: list[UUID] = []

    async def enqueue(job_id: UUID) -> None:
        woken.append(job_id)

    handler = _handler(jobs, storage, CancellingParser(jobs), enqueue=enqueue)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "cancelled"
    assert jobs.state.cancelled_stage == "parsing"
    assert jobs.state.parse_result_ref is None
    assert woken == []
    # Running the job again reuses this parse.
    assert RESULT_PATH in storage.payloads


def test_an_error_after_a_cancel_is_retried_once_then_skipped_without_failing() -> None:
    jobs = StubJobs(_queued())
    parser = CancellingParser(jobs, error=ParserProcessError("killed by signal 9"))
    _consume(_handler(jobs, _storage(), parser), max_retries=3)

    assert len(parser.paths) == 1
    assert jobs.state is not None
    assert jobs.state.status == "cancelled"
    assert jobs.state.error_code is None
    assert "job_state.mark_failed" not in jobs.events


def test_giving_up_on_a_cancelled_job_does_not_mark_it_failed() -> None:
    jobs = StubJobs(_queued().with_changes(status="cancelled", cancelled_stage="parsing"))
    handler = _handler(jobs, _storage(), RecordingParser(_artifact()))
    asyncio.run(handler.on_failed(_message(), JobDeferralExpired()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "cancelled"
    assert jobs.state.error_code is None


def test_worker_shutdown_requeues_in_flight_parse_without_marking_it_failed() -> None:
    jobs = StubJobs(_queued())
    storage = _storage()
    started = Event()
    cancelled = Event()
    woken: list[UUID] = []

    class _SlowParser(RecordingParser):
        async def parse(self, path: Path) -> ParserArtifact:
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return await super().parse(path)

    async def enqueue(job_id: UUID) -> None:
        woken.append(job_id)

    broker = StubBroker(fail_fast_default=False)
    try:
        queue = DramatiqJobConsumer(
            name="parse",
            model=ParseJobMessage,
            broker=broker,
            max_retries=0,
            worker_timeout_ms=50,
            shutdown_grace_s=0.1,
        )
        submitter = DramatiqJobSubmitter(name="parse", broker=broker)
        asyncio.run(submitter.submit(_message()))

        stop = Event()

        def stop_once_started() -> None:
            started.wait(5)
            stop.set()

        threading.Thread(target=stop_once_started, daemon=True).start()
        queue.consume(
            _handler(jobs, storage, _SlowParser(_artifact()), enqueue=enqueue, max_claims=1),
            stop=stop,
        )

        assert cancelled.is_set()
        assert woken == []
        assert jobs.state is not None
        assert jobs.state.status == "parsing"
        assert jobs.state.parsing_claims == 0
        assert jobs.state.error_code is None

        # A replacement worker picks up the requeued message and completes the parse
        # even with max_claims=1 because graceful shutdown released the claim.
        queue.consume(
            _handler(jobs, storage, RecordingParser(_artifact()), enqueue=enqueue, max_claims=1),
            until_empty=True,
        )
        final_state = jobs.state
        assert final_state is not None
        assert final_state.status == "parsed"
        assert final_state.parsing_claims == 1
        assert woken == [JOB_ID]
    finally:
        broker.flush_all()
        broker.close()
