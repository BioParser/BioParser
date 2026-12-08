"""Job query coverage. The Postgres tests need BIOPARSER_TEST_DATABASE_URL."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import get_args

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import create_async_engine

from bioparser.db import documents as document_queries
from bioparser.db import engine as db_engine
from bioparser.db import jobs as job_queries
from bioparser.db.engine import (
    DatabaseError,
    DatabaseUnavailableError,
    async_database_url,
    sync_database_url,
)
from bioparser.db.migrate import upgrade
from bioparser.jobs import JOB_STATE_SCHEMA_VERSION, CorruptJobStateError, JobState, JobStatus

CREATED_AT = datetime(2026, 1, 1, tzinfo=UTC)
CHECKSUM = "ab" * 32


def test_async_url_selects_asyncpg() -> None:
    url = "postgresql://bioparser:s3cret@postgres:5432/bioparser"
    assert (
        async_database_url(url) == "postgresql+asyncpg://bioparser:s3cret@postgres:5432/bioparser"
    )


def test_async_url_rewrites_the_sync_driver() -> None:
    url = "postgresql+psycopg://bioparser@postgres/bioparser"
    assert async_database_url(url) == "postgresql+asyncpg://bioparser@postgres/bioparser"


def test_async_url_keeps_asyncpg() -> None:
    url = "postgresql+asyncpg://bioparser@postgres/bioparser"
    assert async_database_url(url) == url


def test_async_url_rejects_another_scheme() -> None:
    with pytest.raises(ValueError, match="postgresql"):
        async_database_url("redis://localhost/0")


@pytest.mark.anyio
async def test_open_keeps_the_same_url_and_rejects_a_different_one() -> None:
    await db_engine.aclose()
    await db_engine.open("postgresql://bioparser@127.0.0.1:1/one")
    try:
        await db_engine.open("postgres://bioparser@127.0.0.1:1/one")
        with pytest.raises(RuntimeError, match="different URL"):
            await db_engine.open("postgresql://bioparser@127.0.0.1:1/two")
    finally:
        await db_engine.aclose()


@pytest.mark.anyio
async def test_open_sets_a_separate_password_and_hides_it() -> None:
    url = "postgresql://bioparser_app@127.0.0.1:1/one"
    await db_engine.aclose()
    await db_engine.open(url, password=SecretStr("pool-pass"))
    try:
        engine = db_engine.require()
        assert engine.url.password == "pool-pass"
        assert "pool-pass" not in repr(engine) + str(engine.url)
        await db_engine.open(url, password=SecretStr("pool-pass"))
        with pytest.raises(RuntimeError, match="different URL"):
            await db_engine.open(url, password=SecretStr("rotated-pass"))
    finally:
        await db_engine.aclose()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _queued(job_id: uuid.UUID, **overrides: object) -> JobState:
    fields: dict[str, object] = {
        "job_id": job_id,
        "status": "queued",
        "parser": "mineru",
        "extractor": "default",
        "document_checksum": CHECKSUM,
        "created_at": CREATED_AT,
    }
    fields.update(overrides)
    return JobState.model_validate(fields)


async def _create(state: JobState) -> JobState:
    async with db_engine.transaction() as connection:
        await document_queries.create(
            connection,
            checksum=state.document_checksum,
            display_name=None,
            size_bytes=0,
        )
        return await job_queries.create(connection, state)


async def _get(job_id: uuid.UUID) -> JobState | None:
    async with db_engine.transaction() as connection:
        return await job_queries.get(connection, job_id)


async def _deleted_at(job_id: uuid.UUID) -> datetime | None:
    """The stored deleted_at. The row must exist."""
    async with db_engine.transaction() as connection:
        deleted_at: datetime | None = (
            await connection.execute(
                text("SELECT deleted_at FROM jobs WHERE job_id = :job_id"), {"job_id": job_id}
            )
        ).scalar_one()
        return deleted_at


def _create_database(admin_url: str, name: str) -> None:
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine.dispose()


def _drop_database(admin_url: str, name: str) -> None:
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.execute(
            text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :name"),
            {"name": name},
        )
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    engine.dispose()


@pytest.fixture
async def database() -> AsyncIterator[str]:
    raw = os.environ.get("BIOPARSER_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("BIOPARSER_TEST_DATABASE_URL is not set")
    admin_url = (
        make_url(sync_database_url(raw))
        .set(database="postgres")
        .render_as_string(hide_password=False)
    )
    name = f"jobs_{uuid.uuid4().hex}"
    _create_database(admin_url, name)
    bare = (
        make_url(raw)
        .set(database=name)
        .set(drivername="postgresql")
        .render_as_string(hide_password=False)
    )
    try:
        upgrade(bare)
        await db_engine.open(bare)
        yield bare
    finally:
        await db_engine.aclose()
        _drop_database(admin_url, name)


@pytest.mark.integration
@pytest.mark.anyio
async def test_create_then_get_round_trips(database: str) -> None:
    state = _queued(uuid.uuid4())
    created = await _create(state)

    assert created.created_at != state.created_at
    assert await _get(state.job_id) == created


@pytest.mark.integration
@pytest.mark.anyio
async def test_get_unknown_job_returns_none(database: str) -> None:
    assert await _get(uuid.uuid4()) is None


@pytest.mark.integration
@pytest.mark.anyio
async def test_create_rejects_duplicate_job_id(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)

    with pytest.raises(DatabaseError, match="Postgres query failed"):
        await _create(state)


@pytest.mark.integration
@pytest.mark.anyio
async def test_create_rejects_a_checksum_with_no_document(database: str) -> None:
    state = _queued(uuid.uuid4(), document_checksum="11" * 32)
    with pytest.raises(DatabaseError, match="Postgres query failed"):
        async with db_engine.transaction() as connection:
            await job_queries.create(connection, state)


@pytest.mark.integration
@pytest.mark.anyio
async def test_job_reads_join_the_document_including_a_missing_name(database: str) -> None:
    named_checksum = "ab" * 32
    unnamed_checksum = "cd" * 32
    named = _queued(uuid.uuid4(), document_checksum=named_checksum)
    unnamed = _queued(uuid.uuid4(), document_checksum=unnamed_checksum)
    async with db_engine.transaction() as connection:
        await document_queries.create(
            connection,
            checksum=named_checksum,
            display_name="paper.pdf",
            size_bytes=4,
        )
        await document_queries.create(
            connection,
            checksum=unnamed_checksum,
            display_name=None,
            size_bytes=0,
        )
        await job_queries.create(connection, named)
        await job_queries.create(connection, unnamed)

    async with db_engine.transaction() as connection:
        loaded_rows = await job_queries.list_jobs(connection, job_id=named.job_id)
        missing_rows = await job_queries.list_jobs(connection, job_id=unnamed.job_id)
        listed = await job_queries.list_jobs(connection)
        named_jobs = await job_queries.list_jobs_for_document(connection, named_checksum)
        absent = await job_queries.list_jobs_for_document(connection, "ef" * 32)

    assert len(loaded_rows) == 1
    loaded_state, loaded_name, loaded_title = loaded_rows[0]
    assert loaded_state.document_checksum == named_checksum
    assert loaded_name == "paper.pdf"
    assert loaded_title is None
    assert len(missing_rows) == 1
    assert missing_rows[0][1] is None
    names = {state.job_id: name for state, name, _title in listed}
    assert names[named.job_id] == "paper.pdf"
    assert names[unnamed.job_id] is None
    assert named_jobs is not None
    assert [state.job_id for state, _name, _title in named_jobs] == [named.job_id]
    assert absent is None


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_document_with_no_jobs_lists_nothing(database: str) -> None:
    checksum = "ef" * 32
    async with db_engine.transaction() as connection:
        await document_queries.create(
            connection,
            checksum=checksum,
            display_name="empty.pdf",
            size_bytes=1,
        )
        jobs = await job_queries.list_jobs_for_document(connection, checksum)
    assert jobs == []


@pytest.mark.integration
@pytest.mark.anyio
async def test_claim_counts_a_start_and_record_parsed_keeps_the_count(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    artifact = str(uuid.uuid4())

    async with db_engine.transaction() as connection:
        assert not await job_queries.record_parsed(connection, state.job_id, artifact)
        assert (
            await job_queries.claim(
                connection,
                state.job_id,
                status="parsing",
                from_statuses=("queued", "parsing"),
                max_claims=2,
            )
            == "claimed"
        )
        assert await job_queries.record_parsed(connection, state.job_id, artifact)

    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.status == "parsed"
    assert stored.parse_result_ref == artifact
    assert stored.parsing_claims == 1


@pytest.mark.integration
@pytest.mark.anyio
async def test_claim_at_the_cap_marks_the_job_failed(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)

    async with db_engine.transaction() as connection:
        assert (
            await job_queries.claim(
                connection,
                state.job_id,
                status="parsing",
                from_statuses=("queued", "parsing"),
                max_claims=1,
            )
            == "claimed"
        )
    async with db_engine.transaction() as connection:
        assert (
            await job_queries.claim(
                connection,
                state.job_id,
                status="parsing",
                from_statuses=("queued", "parsing"),
                max_claims=1,
            )
            == "exhausted"
        )

    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error_code == "retries_exhausted"
    assert stored.failed_stage == "parsing"
    assert stored.parsing_claims == 1


@pytest.mark.integration
@pytest.mark.anyio
async def test_claim_at_the_cap_fails_a_parsed_job_that_already_used_its_claims(
    database: str,
) -> None:
    state = _queued(uuid.uuid4(), status="parsed", parse_result_ref=str(uuid.uuid4()))
    await _create(state)
    engine = create_engine(sync_database_url(database))
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE jobs SET extracting_claims = 1 WHERE job_id = :job_id"),
            {"job_id": state.job_id},
        )
    engine.dispose()

    async with db_engine.transaction() as connection:
        assert (
            await job_queries.claim(
                connection,
                state.job_id,
                status="extracting",
                from_statuses=("parsed", "extracting"),
                max_claims=1,
            )
            == "exhausted"
        )

    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error_code == "retries_exhausted"
    assert stored.failed_stage == "parsed"
    assert stored.extracting_claims == 1


@pytest.mark.integration
@pytest.mark.anyio
async def test_record_parsed_leaves_a_later_stage_unchanged(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    async with db_engine.transaction() as connection:
        await job_queries.claim(
            connection,
            state.job_id,
            status="parsing",
            from_statuses=("queued", "parsing"),
            max_claims=2,
        )
        await job_queries.record_parsed(connection, state.job_id, str(uuid.uuid4()))
        assert not await job_queries.record_parsed(connection, state.job_id, str(uuid.uuid4()))
        assert (
            await job_queries.mark_failed(
                connection, state.job_id, "deferral_expired", from_statuses=("parsed", "extracting")
            )
            == "recorded"
        )

    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error_code == "deferral_expired"
    assert stored.failed_stage == "parsed"


@pytest.mark.integration
@pytest.mark.anyio
async def test_record_done_and_mark_failed_follow_the_stage(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    parse_ref = str(uuid.uuid4())
    extract_ref = str(uuid.uuid4())
    async with db_engine.transaction() as connection:
        await job_queries.claim(
            connection,
            state.job_id,
            status="parsing",
            from_statuses=("queued", "parsing"),
            max_claims=2,
        )
        await job_queries.record_parsed(connection, state.job_id, parse_ref)
        assert not await job_queries.record_done(connection, state.job_id, extract_ref)
        assert (
            await job_queries.claim(
                connection,
                state.job_id,
                status="extracting",
                from_statuses=("parsed", "extracting"),
                max_claims=2,
            )
            == "claimed"
        )
        assert await job_queries.record_done(connection, state.job_id, extract_ref)
        assert (
            await job_queries.mark_failed(
                connection,
                state.job_id,
                "timeout",
                from_statuses=("queued", "parsing", "extracting"),
            )
            == "skipped"
        )

    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.status == "done"
    assert stored.extract_result_ref == extract_ref
    assert stored.parsing_claims == 1
    assert stored.extracting_claims == 1


@pytest.mark.integration
@pytest.mark.anyio
async def test_mark_failed_skips_a_missing_job(database: str) -> None:
    async with db_engine.transaction() as connection:
        missing = uuid.uuid4()
        assert (
            await job_queries.mark_failed(
                connection, missing, "internal_error", from_statuses=("queued",)
            )
            == "missing"
        )
        assert (
            await job_queries.claim(
                connection,
                missing,
                status="parsing",
                from_statuses=("queued", "parsing"),
                max_claims=1,
            )
            == "missing"
        )


# What each status needs on a stored job besides its id: refs and error
_STATUS_FIELDS: dict[str, dict[str, object]] = {
    "queued": {},
    "parsing": {},
    "parsed": {"parse_result_ref": "parsed"},
    "extracting": {"parse_result_ref": "parsed"},
    "done": {"parse_result_ref": "parsed", "extract_result_ref": "extracted"},
    "failed": {"error_code": "invalid_pdf", "failed_stage": "parsing"},
    "cancelled": {"parse_result_ref": "parsed", "cancelled_stage": "parsed"},
}


@pytest.mark.integration
@pytest.mark.anyio
async def test_delete_finished_removes_only_a_finished_job(database: str) -> None:
    states = {
        status: _queued(uuid.uuid4(), status=status, **fields)
        for status, fields in _STATUS_FIELDS.items()
    }
    for state in states.values():
        await _create(state)

    async with db_engine.transaction() as connection:
        outcomes = {
            status: await job_queries.delete_finished(connection, state.job_id)
            for status, state in states.items()
        }
        missing = await job_queries.delete_finished(connection, uuid.uuid4())
        document = await document_queries.get(connection, CHECKSUM)
        remaining = await job_queries.list_jobs_for_document(connection, CHECKSUM)

    assert outcomes == {
        "queued": "not_finished",
        "parsing": "not_finished",
        "parsed": "not_finished",
        "extracting": "not_finished",
        "done": "deleted",
        "failed": "deleted",
        "cancelled": "deleted",
    }
    assert missing == "missing"
    assert document is not None
    assert remaining is not None
    assert {state.status for state, _name, _title in remaining} == {
        "queued",
        "parsing",
        "parsed",
        "extracting",
    }
    # A soft delete: the rows stay, marked deleted, and the active jobs are not marked.
    for status, state in states.items():
        deleted_at = await _deleted_at(state.job_id)
        assert (deleted_at is not None) == (status in ("done", "failed", "cancelled")), status


async def _cancel(job_id: uuid.UUID) -> str:
    async with db_engine.transaction() as connection:
        return await job_queries.cancel_unfinished(connection, job_id)


@pytest.mark.integration
@pytest.mark.anyio
async def test_cancel_stops_every_unfinished_job_and_refuses_a_finished_one(
    database: str,
) -> None:
    states = {
        status: _queued(uuid.uuid4(), status=status, **fields)
        for status, fields in _STATUS_FIELDS.items()
    }
    for state in states.values():
        await _create(state)

    outcomes = {status: await _cancel(state.job_id) for status, state in states.items()}

    assert outcomes == {
        "queued": "cancelled",
        "parsing": "cancelled",
        "parsed": "cancelled",
        "extracting": "cancelled",
        "done": "finished",
        "failed": "finished",
        "cancelled": "finished",
    }
    for status, state in states.items():
        stored = await _get(state.job_id)
        assert stored is not None
        if status in ("done", "failed", "cancelled"):
            assert stored.status == status
            assert stored.cancelled_stage == state.cancelled_stage
            continue
        assert stored.status == "cancelled"
        assert stored.cancelled_stage == status
        # The parser artifact stays, so running the job again can reuse it.
        assert stored.parse_result_ref == state.parse_result_ref
        assert stored.claims("parsing") == state.parsing_claims


@pytest.mark.integration
@pytest.mark.anyio
async def test_cancel_ends_the_wait(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    await _record_waiting(state.job_id)

    assert await _cancel(state.job_id) == "cancelled"
    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.waiting_for is None
    assert stored.waiting_since is None


@pytest.mark.integration
@pytest.mark.anyio
async def test_cancel_of_a_missing_or_deleted_job_is_missing(database: str) -> None:
    done = _queued(uuid.uuid4(), status="done", **_STATUS_FIELDS["done"])
    await _create(done)
    async with db_engine.transaction() as connection:
        assert await job_queries.delete_finished(connection, done.job_id) == "deleted"

    assert await _cancel(done.job_id) == "missing"
    assert await _cancel(uuid.uuid4()) == "missing"


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_result_recorded_after_a_cancel_is_discarded(database: str) -> None:
    parsing = _queued(uuid.uuid4(), status="parsing", parsing_claims=1)
    extracting = _queued(
        uuid.uuid4(), status="extracting", parse_result_ref="parsed", extracting_claims=1
    )
    await _create(parsing)
    await _create(extracting)

    assert await _cancel(parsing.job_id) == "cancelled"
    assert await _cancel(extracting.job_id) == "cancelled"
    async with db_engine.transaction() as connection:
        assert await job_queries.record_parsed(connection, parsing.job_id, "parsed") is False
        assert await job_queries.record_done(connection, extracting.job_id, "extracted") is False

    stored_parse = await _get(parsing.job_id)
    stored_extract = await _get(extracting.job_id)
    assert stored_parse is not None
    assert stored_extract is not None
    assert (stored_parse.status, stored_parse.parse_result_ref) == ("cancelled", None)
    assert (stored_extract.status, stored_extract.extract_result_ref) == ("cancelled", None)


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_cancel_after_done_is_refused_and_keeps_the_result(database: str) -> None:
    state = _queued(uuid.uuid4(), status="extracting", parse_result_ref="parsed")
    await _create(state)
    async with db_engine.transaction() as connection:
        assert await job_queries.record_done(connection, state.job_id, "extracted") is True

    assert await _cancel(state.job_id) == "finished"
    stored = await _get(state.job_id)
    assert stored is not None
    assert (stored.status, stored.extract_result_ref) == ("done", "extracted")


async def _record_result(job_id: uuid.UUID, stage: str) -> bool:
    async with db_engine.transaction() as connection:
        if stage == "parsing":
            return await job_queries.record_parsed(connection, job_id, "parsed")
        return await job_queries.record_done(connection, job_id, "extracted")


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.parametrize("stage", ["parsing", "extracting"])
async def test_a_cancel_racing_a_recorded_result_leaves_one_consistent_outcome(
    database: str, stage: str
) -> None:
    import asyncio

    fields: dict[str, object] = {"parse_result_ref": "parsed"} if stage == "extracting" else {}
    for _ in range(20):
        state = _queued(uuid.uuid4(), status=stage, **fields)
        await _create(state)

        cancelled, recorded = await asyncio.gather(
            _cancel(state.job_id), _record_result(state.job_id, stage)
        )
        stored = await _get(state.job_id)
        assert stored is not None
        if stage == "parsing":
            # parsed is not final, so a cancel that comes second still lands.
            assert cancelled == "cancelled"
            assert stored.status == "cancelled"
            assert stored.cancelled_stage == ("parsed" if recorded else "parsing")
            assert (stored.parse_result_ref is not None) is recorded
        else:
            # Exactly one of the two writes lands.
            assert (cancelled == "cancelled") is not recorded
            assert stored.status == ("done" if recorded else "cancelled")


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.parametrize(
    "assignment",
    [
        "status = 'cancelled'",
        "status = 'cancelled', cancelled_stage = 'parsed'",
        "cancelled_stage = 'queued'",
        "status = 'cancelled', cancelled_stage = 'done'",
    ],
)
async def test_the_database_refuses_a_cancel_that_does_not_fit_the_row(
    database: str, assignment: str
) -> None:
    """jobs_cancelled_stage_check holds the rule even for a write that skips cancel_unfinished."""
    state = _queued(uuid.uuid4())
    await _create(state)

    with pytest.raises(DatabaseError):
        async with db_engine.transaction() as connection:
            await connection.execute(
                text(f"UPDATE jobs SET {assignment} WHERE job_id = :job_id"),
                {"job_id": state.job_id},
            )


@pytest.mark.integration
@pytest.mark.anyio
async def test_delete_finished_removes_only_the_given_job(database: str) -> None:
    """Other finished jobs of the same document and of other documents stay."""
    other_checksum = "cd" * 32
    deleted = _queued(uuid.uuid4(), status="done", **_STATUS_FIELDS["done"])
    same_document = _queued(uuid.uuid4(), status="done", **_STATUS_FIELDS["done"])
    other_document = _queued(
        uuid.uuid4(), status="failed", document_checksum=other_checksum, **_STATUS_FIELDS["failed"]
    )
    for state in (deleted, same_document, other_document):
        await _create(state)

    async with db_engine.transaction() as connection:
        assert await job_queries.delete_finished(connection, deleted.job_id) == "deleted"
        listed = await job_queries.list_jobs(connection)

    assert {state.job_id for state, _name, _title in listed} == {
        same_document.job_id,
        other_document.job_id,
    }


@pytest.mark.integration
@pytest.mark.anyio
async def test_delete_finished_checks_the_status_it_deletes(database: str) -> None:
    """A job that moves on after a read is not deleted by a stale decision."""
    state = _queued(uuid.uuid4())
    await _create(state)
    async with db_engine.transaction() as connection:
        await job_queries.claim(
            connection,
            state.job_id,
            status="parsing",
            from_statuses=("queued", "parsing"),
            max_claims=2,
        )
        assert await job_queries.delete_finished(connection, state.job_id) == "not_finished"
        await job_queries.mark_failed(
            connection, state.job_id, "parse_failed", from_statuses=("parsing",)
        )
        assert await job_queries.delete_finished(connection, state.job_id) == "deleted"
    assert await _deleted_at(state.job_id) is not None


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_deleted_job_leaves_the_lists_and_keeps_its_row(database: str) -> None:
    state = _queued(uuid.uuid4(), status="done", **_STATUS_FIELDS["done"])
    await _create(state)

    async with db_engine.transaction() as connection:
        assert await job_queries.delete_finished(connection, state.job_id) == "deleted"
        listed = await job_queries.list_jobs(connection)
        by_id = await job_queries.list_jobs(connection, job_id=state.job_id)
        for_document = await job_queries.list_jobs_for_document(connection, CHECKSUM)
        stored = await job_queries.get(connection, state.job_id)

    assert listed == []
    assert by_id == []
    # The document is still there, with no jobs to list.
    assert for_document == []
    # The workers still read it, and skip it by its status.
    assert stored is not None
    assert stored.status == "done"


@pytest.mark.integration
@pytest.mark.anyio
async def test_deleting_a_deleted_job_is_missing_and_keeps_the_first_time(database: str) -> None:
    state = _queued(uuid.uuid4(), status="failed", **_STATUS_FIELDS["failed"])
    await _create(state)
    async with db_engine.transaction() as connection:
        assert await job_queries.delete_finished(connection, state.job_id) == "deleted"
    first = await _deleted_at(state.job_id)

    async with db_engine.transaction() as connection:
        assert await job_queries.delete_finished(connection, state.job_id) == "missing"

    assert await _deleted_at(state.job_id) == first


@pytest.mark.integration
@pytest.mark.anyio
async def test_the_database_refuses_to_delete_an_active_job(database: str) -> None:
    """jobs_deleted_at_check holds the rule even for a write that skips delete_finished."""
    state = _queued(uuid.uuid4())
    await _create(state)

    with pytest.raises(DatabaseError):
        async with db_engine.transaction() as connection:
            await connection.execute(
                text("UPDATE jobs SET deleted_at = now() WHERE job_id = :job_id"),
                {"job_id": state.job_id},
            )

    assert await _deleted_at(state.job_id) is None


_PARSE_STAGE = ("queued", "parsing")


async def _record_waiting(job_id: uuid.UUID, from_statuses: tuple[str, ...] = _PARSE_STAGE) -> bool:
    async with db_engine.transaction() as connection:
        return await job_queries.record_waiting(
            connection, job_id, "parser", from_statuses=from_statuses
        )


async def _claim_parse(job_id: uuid.UUID, max_claims: int = 2) -> str:
    async with db_engine.transaction() as connection:
        return await job_queries.claim(
            connection,
            job_id,
            status="parsing",
            from_statuses=_PARSE_STAGE,
            max_claims=max_claims,
        )


@pytest.mark.integration
@pytest.mark.anyio
async def test_record_waiting_sets_the_wait_once_and_keeps_its_start(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)

    assert await _record_waiting(state.job_id) is True
    first = await _get(state.job_id)
    assert first is not None
    assert first.status == "queued"
    assert first.waiting_for == "parser"
    assert first.waiting_since is not None
    assert first.parsing_claims == 0

    # The same wait again changes nothing, not even updated_at.
    assert await _record_waiting(state.job_id) is False
    assert await _get(state.job_id) == first


@pytest.mark.integration
@pytest.mark.anyio
async def test_record_waiting_leaves_a_job_that_moved_on(database: str) -> None:
    state = _queued(uuid.uuid4(), status="parsed", parse_result_ref=str(uuid.uuid4()))
    await _create(state)

    assert await _record_waiting(state.job_id) is False
    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.waiting_for is None
    assert stored.waiting_since is None


async def _clear_waiting(job_id: uuid.UUID, from_statuses: tuple[str, ...] = _PARSE_STAGE) -> bool:
    async with db_engine.transaction() as connection:
        return await job_queries.clear_waiting(connection, job_id, from_statuses=from_statuses)


@pytest.mark.integration
@pytest.mark.anyio
async def test_clear_waiting_ends_the_wait_and_the_next_one_starts_again(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    await _record_waiting(state.job_id)
    first = await _get(state.job_id)
    assert first is not None
    assert first.waiting_since is not None

    assert await _clear_waiting(state.job_id) is True
    cleared = await _get(state.job_id)
    assert cleared is not None
    assert cleared.status == "queued"
    assert cleared.parsing_claims == 0
    assert cleared.waiting_for is None
    assert cleared.waiting_since is None

    # A row with no wait is not written again.
    assert await _clear_waiting(state.job_id) is False
    assert await _get(state.job_id) == cleared

    assert await _record_waiting(state.job_id) is True
    second = await _get(state.job_id)
    assert second is not None
    assert second.waiting_since is not None
    assert second.waiting_since > first.waiting_since


@pytest.mark.integration
@pytest.mark.anyio
async def test_clear_waiting_leaves_a_job_outside_the_stage(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    await _record_waiting(state.job_id)

    assert await _clear_waiting(state.job_id, from_statuses=("parsed", "extracting")) is False
    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.waiting_for == "parser"


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_claim_ends_the_wait(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    await _record_waiting(state.job_id)

    assert await _claim_parse(state.job_id) == "claimed"
    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.status == "parsing"
    assert stored.waiting_for is None
    assert stored.waiting_since is None


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_claim_at_the_cap_ends_the_wait(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    assert await _claim_parse(state.job_id, max_claims=1) == "claimed"
    await _record_waiting(state.job_id)

    assert await _claim_parse(state.job_id, max_claims=1) == "exhausted"
    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.waiting_for is None
    assert stored.waiting_since is None


@pytest.mark.integration
@pytest.mark.anyio
async def test_mark_failed_ends_the_wait(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    await _record_waiting(state.job_id)

    async with db_engine.transaction() as connection:
        outcome = await job_queries.mark_failed(
            connection, state.job_id, "deferral_expired", from_statuses=_PARSE_STAGE
        )

    assert outcome == "recorded"
    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.failed_stage == "queued"
    assert stored.waiting_for is None
    assert stored.waiting_since is None


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "assignment"),
    [
        ("queued", "waiting_for = 'extractor', waiting_since = now()"),
        ("parsed", "waiting_for = 'parser', waiting_since = now()"),
        ("queued", "waiting_for = 'parser'"),
        ("queued", "waiting_since = now()"),
        ("queued", "waiting_for = 'vllm', waiting_since = now()"),
    ],
)
async def test_the_database_refuses_a_wait_that_does_not_fit_the_status(
    database: str, status: str, assignment: str
) -> None:
    """jobs_waiting_check holds the rule even for a write that skips record_waiting."""
    fields: dict[str, object] = {"status": status}
    if status == "parsed":
        fields["parse_result_ref"] = str(uuid.uuid4())
    state = _queued(uuid.uuid4(), **fields)
    await _create(state)

    with pytest.raises(DatabaseError):
        async with db_engine.transaction() as connection:
            await connection.execute(
                text(f"UPDATE jobs SET {assignment} WHERE job_id = :job_id"),
                {"job_id": state.job_id},
            )


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_write_does_not_require_a_valid_job_state(database: str) -> None:
    job_id = uuid.uuid4()
    engine = create_engine(sync_database_url(database))
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents (checksum, display_name, size_bytes) "
                "VALUES (:checksum, NULL, 0)"
            ),
            {"checksum": CHECKSUM},
        )
        connection.execute(
            text(
                "INSERT INTO jobs (job_id, schema_version, status, parser, extractor, "
                "document_checksum) "
                "VALUES (:job_id, 1, 'parsing', 'default', 'default', :checksum)"
            ),
            {"job_id": job_id, "checksum": CHECKSUM},
        )
    engine.dispose()

    async with db_engine.transaction() as connection:
        assert await job_queries.record_parsed(connection, job_id, str(uuid.uuid4()))
    with pytest.raises(CorruptJobStateError):
        await _get(job_id)


@pytest.mark.integration
@pytest.mark.anyio
async def test_concurrent_claims_each_count(database: str) -> None:
    import asyncio

    state = _queued(uuid.uuid4())
    await _create(state)

    async def once() -> str:
        async with db_engine.transaction() as connection:
            return await job_queries.claim(
                connection,
                state.job_id,
                status="parsing",
                from_statuses=("queued", "parsing"),
                max_claims=2,
            )

    assert sorted(await asyncio.gather(once(), once())) == ["claimed", "claimed"]
    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.parsing_claims == 2


@pytest.mark.integration
@pytest.mark.anyio
async def test_concurrent_jobs_remain_independent(database: str) -> None:
    import asyncio

    job_ids = [uuid.uuid4() for _ in range(10)]
    for job_id in job_ids:
        await _create(_queued(job_id))

    async def claim_one(job_id: uuid.UUID) -> None:
        async with db_engine.transaction() as connection:
            assert (
                await job_queries.claim(
                    connection,
                    job_id,
                    status="parsing",
                    from_statuses=("queued", "parsing"),
                    max_claims=2,
                )
                == "claimed"
            )

    await asyncio.gather(*(claim_one(job_id) for job_id in job_ids))

    for job_id in job_ids:
        state = await _get(job_id)
        assert state is not None
        assert state.status == "parsing"
        assert state.parsing_claims == 1


@pytest.mark.integration
@pytest.mark.anyio
async def test_list_jobs_loads_a_retired_default_parser(database: str) -> None:
    legacy_id = uuid.uuid4()
    current_id = uuid.uuid4()
    await _create(_queued(current_id))
    parse_ref = str(uuid.uuid4())
    extract_ref = str(uuid.uuid4())
    engine = create_engine(sync_database_url(database))
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO jobs (job_id, schema_version, status, parser, extractor, "
                "document_checksum, parse_result_ref, extract_result_ref) "
                f"VALUES (:job_id, {JOB_STATE_SCHEMA_VERSION}, 'done', 'default', 'default', :checksum, :parse_ref, :extract_ref)"
            ),
            {
                "job_id": legacy_id,
                "checksum": CHECKSUM,
                "parse_ref": parse_ref,
                "extract_ref": extract_ref,
            },
        )
    engine.dispose()

    async with db_engine.transaction() as connection:
        listed = await job_queries.list_jobs(connection)
    by_id = {state.job_id: state for state, _, _ in listed}
    assert current_id in by_id
    assert legacy_id in by_id
    assert by_id[legacy_id].parser == "default"


@pytest.mark.integration
@pytest.mark.anyio
async def test_list_jobs_loads_a_retired_mendel_extractor(database: str) -> None:
    mendel_id = uuid.uuid4()
    current_id = uuid.uuid4()
    await _create(_queued(current_id))
    parse_ref = str(uuid.uuid4())
    extract_ref = str(uuid.uuid4())
    engine = create_engine(sync_database_url(database))
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO jobs (job_id, schema_version, status, parser, extractor, "
                "document_checksum, parse_result_ref, extract_result_ref) "
                f"VALUES (:job_id, {JOB_STATE_SCHEMA_VERSION}, 'done', 'default', 'mendel', :checksum, :parse_ref, :extract_ref)"
            ),
            {
                "job_id": mendel_id,
                "checksum": CHECKSUM,
                "parse_ref": parse_ref,
                "extract_ref": extract_ref,
            },
        )
    engine.dispose()

    async with db_engine.transaction() as connection:
        listed = await job_queries.list_jobs(connection)
    by_id = {state.job_id: state for state, _, _ in listed}
    assert current_id in by_id
    assert mendel_id in by_id
    assert by_id[mendel_id].extractor == "mendel"


@pytest.mark.integration
@pytest.mark.anyio
async def test_corrupt_stored_state_raises(database: str) -> None:
    job_id = uuid.uuid4()
    engine = create_engine(sync_database_url(database))
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents (checksum, display_name, size_bytes) "
                "VALUES (:checksum, NULL, 0)"
            ),
            {"checksum": CHECKSUM},
        )
        connection.execute(
            text(
                "INSERT INTO jobs (job_id, schema_version, status, parser, extractor, "
                "document_checksum) "
                f"VALUES (:job_id, {JOB_STATE_SCHEMA_VERSION}, 'queued', 'unknown-parser', 'default', :checksum)"
            ),
            {"job_id": job_id, "checksum": CHECKSUM},
        )
    engine.dispose()

    with pytest.raises(CorruptJobStateError):
        await _get(job_id)


@pytest.mark.integration
@pytest.mark.anyio
async def test_update_lets_the_database_stamp_updated_at(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    engine = create_engine(sync_database_url(database))
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE jobs DISABLE TRIGGER jobs_set_updated_at"))
        connection.execute(
            text("UPDATE jobs SET updated_at = '2000-01-01 00:00:00+00' WHERE job_id = :job_id"),
            {"job_id": state.job_id},
        )
        connection.execute(text("ALTER TABLE jobs ENABLE TRIGGER jobs_set_updated_at"))
    async with db_engine.transaction() as connection:
        await job_queries.claim(
            connection,
            state.job_id,
            status="parsing",
            from_statuses=("queued", "parsing"),
            max_claims=2,
        )
    with engine.connect() as connection:
        updated_at = connection.execute(
            text("SELECT updated_at FROM jobs WHERE job_id = :job_id"),
            {"job_id": state.job_id},
        ).scalar_one()
    engine.dispose()

    assert isinstance(updated_at, datetime)
    assert updated_at.year > 2000


@pytest.mark.integration
@pytest.mark.anyio
async def test_unreachable_postgres_raises_database_error() -> None:
    await db_engine.aclose()
    await db_engine.open("postgresql://bioparser:s3cret@127.0.0.1:1/bioparser")
    try:
        with pytest.raises(DatabaseUnavailableError) as raised:
            await _create(_queued(uuid.uuid4()))
        assert "s3cret" not in str(raised.value)
    finally:
        await db_engine.aclose()


@pytest.mark.integration
@pytest.mark.anyio
async def test_pool_exhaustion_raises_database_error(database: str) -> None:
    small = create_async_engine(
        db_engine.async_database_url(database), pool_size=1, max_overflow=0, pool_timeout=0.2
    )
    # Swap the pool directly. monkeypatch would put the real pool back after this
    # fixture has already closed whichever pool it found, and the next test would
    # see that pool still open.
    original = db_engine._engine
    db_engine._engine = small
    try:
        async with db_engine.transaction():
            with pytest.raises(DatabaseUnavailableError, match="TimeoutError"):
                await _get(uuid.uuid4())
    finally:
        db_engine._engine = original
        await small.dispose()


def _engine_that_records(events: list[str]) -> object:
    class _Engine:
        @asynccontextmanager
        async def begin(self) -> AsyncIterator[object]:
            try:
                yield object()
                events.append("commit")
            except BaseException:
                events.append("rollback")
                raise
            finally:
                events.append("close")

    return _Engine()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("error", "expected_type"),
    [
        (OSError, DatabaseUnavailableError),
        (TimeoutError, DatabaseUnavailableError),
    ],
)
async def test_transaction_reports_a_driver_error_from_the_body(
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
    expected_type: type[DatabaseError],
) -> None:
    events: list[str] = []
    monkeypatch.setattr(db_engine, "_engine", _engine_that_records(events))
    with pytest.raises(DatabaseError, match=error.__name__) as raised:
        async with db_engine.transaction():
            raise error()
    assert type(raised.value) is expected_type
    assert events == ["rollback", "close"]


def test_database_error_from_driver_treats_invalidated_connection_as_outage() -> None:
    driver_error = OperationalError("connection failed", {}, Exception("disconnect"))
    driver_error.connection_invalidated = True
    raised = db_engine._database_error_from_driver(driver_error)
    assert type(raised) is DatabaseUnavailableError


class _PgError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


@pytest.mark.parametrize(
    ("driver_error", "expected_type"),
    [
        (PoolTimeoutError("pool", None, None), DatabaseUnavailableError),
        (InterfaceError("interface", None, Exception("broken")), DatabaseUnavailableError),
        (ConnectionRefusedError(), DatabaseUnavailableError),
        (TimeoutError(), DatabaseUnavailableError),
        (OperationalError("statement", {}, Exception("deadlock")), DatabaseError),
        (IntegrityError("statement", {}, _PgError("23505")), DatabaseError),
        (DBAPIError("statement", {}, _PgError("57014")), DatabaseError),
        (DBAPIError("statement", {}, _PgError("40001")), DatabaseError),
        (DBAPIError("connect", {}, _PgError("08001")), DatabaseUnavailableError),
    ],
    ids=[
        "pool_timeout",
        "interface",
        "connect_oserror",
        "timeout",
        "operational_statement",
        "integrity",
        "query_canceled_sqlstate",
        "serialization_failure",
        "connection_sqlstate",
    ],
)
def test_database_error_from_driver_classifies_connection_failures(
    driver_error: BaseException,
    expected_type: type[DatabaseError],
) -> None:
    raised = db_engine._database_error_from_driver(driver_error)
    assert type(raised) is expected_type


@pytest.mark.parametrize("sqlstate", ["57P03", "57P01", "08006", "53300"])
def test_a_server_that_does_not_serve_now_is_an_outage(sqlstate: str) -> None:
    error = DBAPIError("connect", {}, _PgError(sqlstate))
    assert type(db_engine._database_error_from_driver(error)) is DatabaseUnavailableError


@pytest.mark.anyio
async def test_transaction_passes_through_an_unrelated_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    monkeypatch.setattr(db_engine, "_engine", _engine_that_records(events))
    with pytest.raises(ValueError, match="not the database"):
        async with db_engine.transaction():
            raise ValueError("not the database")
    assert events == ["rollback", "close"]


def test_job_columns_match_the_job_state_fields() -> None:
    columns = {column.name for column in job_queries.Job.__table__.columns}
    assert columns - {"updated_at", "deleted_at"} == set(JobState.model_fields)


@pytest.mark.integration
@pytest.mark.anyio
async def test_migrated_status_check_accepts_exactly_the_job_statuses(database: str) -> None:
    """The migration lists the statuses by hand. This fails when the code adds one."""
    insert = text(
        "INSERT INTO documents (checksum, display_name, size_bytes) "
        "VALUES (:checksum, NULL, 0) ON CONFLICT (checksum) DO NOTHING"
    )
    job_insert = text(
        "INSERT INTO jobs (job_id, schema_version, status, parser, extractor, document_checksum, "
        "cancelled_stage) "
        "VALUES (:job_id, 2, :status, 'default', 'default', :checksum, :cancelled_stage)"
    )
    engine = create_engine(sync_database_url(database))
    try:
        with engine.begin() as connection:
            connection.execute(insert, {"checksum": CHECKSUM})
        for status in get_args(JobStatus):
            with engine.begin() as connection:
                connection.execute(
                    job_insert,
                    {
                        "job_id": uuid.uuid4(),
                        "status": status,
                        "checksum": CHECKSUM,
                        # A cancelled row must say where it stopped (jobs_cancelled_stage_check).
                        "cancelled_stage": "queued" if status == "cancelled" else None,
                    },
                )
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                job_insert,
                {
                    "job_id": uuid.uuid4(),
                    "status": "not_a_status",
                    "checksum": CHECKSUM,
                    "cancelled_stage": None,
                },
            )
    finally:
        engine.dispose()


@pytest.mark.integration
@pytest.mark.anyio
async def test_release_claim_decrements_only_matching_active_stage(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    assert await _claim_parse(state.job_id, max_claims=1) == "claimed"

    async with db_engine.transaction() as connection:
        # Wrong stage status leaves the claim untouched.
        assert (
            await job_queries.release_claim(connection, state.job_id, status="extracting") is False
        )
        assert await job_queries.release_claim(connection, state.job_id, status="parsing") is True
        # Already at 0: does not go negative.
        assert await job_queries.release_claim(connection, state.job_id, status="parsing") is False

    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.status == "parsing"
    assert stored.parsing_claims == 0
    # Re-claiming with max_claims=1 succeeds instead of marking retries_exhausted.
    assert await _claim_parse(state.job_id, max_claims=1) == "claimed"


# --- stage times -------------------------------------------------------

_PARSE_FROM = ("queued", "parsing")
_EXTRACT_FROM = ("parsed", "extracting")
LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)


async def _claim(job_id: uuid.UUID, status: JobStatus, *, max_claims: int = 3) -> str:
    async with db_engine.transaction() as connection:
        return await job_queries.claim(
            connection,
            job_id,
            status=status,
            from_statuses=_PARSE_FROM if status == "parsing" else _EXTRACT_FROM,
            max_claims=max_claims,
        )


async def _backdate(job_id: uuid.UUID, column: str) -> None:
    """Move one stage time far back, so a later write is told apart from it."""
    async with db_engine.transaction() as connection:
        await connection.execute(
            text(f"UPDATE jobs SET {column} = :at WHERE job_id = :job_id"),
            {"at": LONG_AGO, "job_id": job_id},
        )


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_job_records_each_stage_time_on_its_way_to_done(database: str) -> None:
    created = await _create(_queued(uuid.uuid4()))
    job_id = created.job_id

    assert await _claim(job_id, "parsing") == "claimed"
    async with db_engine.transaction() as connection:
        assert await job_queries.record_parsed(connection, job_id, "parsed")
    parsed = await _get(job_id)
    assert parsed is not None
    assert parsed.extracting_started_at is None
    assert parsed.finished_at is None

    assert await _claim(job_id, "extracting") == "claimed"
    async with db_engine.transaction() as connection:
        assert await job_queries.record_done(connection, job_id, "extracted")

    done = await _get(job_id)
    assert done is not None
    times = [
        done.created_at,
        done.parsing_started_at,
        done.parsed_at,
        done.extracting_started_at,
        done.finished_at,
    ]
    assert None not in times
    assert times == sorted(times)  # type: ignore[type-var]


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "column"),
    [("parsing", "parsing_started_at"), ("extracting", "extracting_started_at")],
)
async def test_a_retried_claim_restarts_its_stage_time(
    database: str, status: JobStatus, column: str
) -> None:
    """Only the attempt that runs last, and so the one that succeeds, is timed."""
    fields = _STATUS_FIELDS["queued" if status == "parsing" else "parsed"]
    state = _queued(uuid.uuid4(), status="queued" if status == "parsing" else "parsed", **fields)
    if status == "extracting":
        state = state.with_changes(parsed_at=CREATED_AT)
    await _create(state)

    assert await _claim(state.job_id, status) == "claimed"
    await _backdate(state.job_id, column)
    assert await _claim(state.job_id, status) == "claimed"

    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.claims(status) == 2
    started = getattr(stored, column)
    assert started is not None
    assert started > LONG_AGO


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_failure_records_when_the_job_ended(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    assert await _claim(state.job_id, "parsing") == "claimed"
    async with db_engine.transaction() as connection:
        outcome = await job_queries.mark_failed(
            connection, state.job_id, "parse_failed", from_statuses=_PARSE_FROM
        )
    assert outcome == "recorded"

    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.parsing_started_at is not None
    assert stored.parsed_at is None
    assert stored.finished_at is not None
    assert stored.finished_at >= stored.parsing_started_at


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_claim_past_the_cap_records_when_the_job_ended(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)
    assert await _claim(state.job_id, "parsing", max_claims=1) == "claimed"
    await _backdate(state.job_id, "parsing_started_at")
    assert await _claim(state.job_id, "parsing", max_claims=1) == "exhausted"

    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.finished_at is not None
    # The refused claim did not start an attempt.
    assert stored.parsing_started_at == LONG_AGO


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_cancel_records_when_the_job_ended(database: str) -> None:
    state = _queued(uuid.uuid4())
    await _create(state)

    assert await _cancel(state.job_id) == "cancelled"
    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.finished_at is not None
    assert stored.parsing_started_at is None


@pytest.mark.integration
@pytest.mark.anyio
async def test_a_skipped_write_leaves_the_stage_times(database: str) -> None:
    """A late result for a cancelled job, or a claim of a finished one, writes no time."""
    state = _queued(uuid.uuid4())
    await _create(state)
    assert await _cancel(state.job_id) == "cancelled"
    await _backdate(state.job_id, "finished_at")

    assert await _claim(state.job_id, "parsing") == "skipped"
    async with db_engine.transaction() as connection:
        assert not await job_queries.record_parsed(connection, state.job_id, "parsed")
        assert await job_queries.cancel_unfinished(connection, state.job_id) == "finished"

    stored = await _get(state.job_id)
    assert stored is not None
    assert stored.parsing_started_at is None
    assert stored.parsed_at is None
    assert stored.finished_at == LONG_AGO


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "column", "check"),
    [
        ("queued", "parsing_started_at", "jobs_parsing_started_at_check"),
        ("parsing", "parsed_at", "jobs_parsed_at_check"),
        ("parsed", "extracting_started_at", "jobs_extracting_started_at_check"),
        ("extracting", "finished_at", "jobs_finished_at_check"),
    ],
)
async def test_the_database_refuses_a_stage_time_before_its_status(
    database: str, status: str, column: str, check: str
) -> None:
    state = _queued(uuid.uuid4(), status=status, **_STATUS_FIELDS[status])
    await _create(state)

    with pytest.raises(DatabaseError) as raised:
        await _backdate(state.job_id, column)
    assert isinstance(raised.value.__cause__, IntegrityError)
    assert check in str(raised.value.__cause__)
