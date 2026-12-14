import asyncio
import hashlib
import os
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path
from uuid import UUID

import httpx2
import pytest
from conftest import TEST_API_KEY
from httpx2 import ASGITransport
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection

from bioparser.api.app import app
from bioparser.db import documents as document_queries
from bioparser.db import engine as database
from bioparser.db import jobs as job_queries
from bioparser.db.engine import sync_database_url
from bioparser.db.migrate import upgrade
from bioparser.extractor_names import DEFAULT_EXTRACTOR_NAME
from bioparser.jobs import JobState
from bioparser.jobs.queue import ParseJobMessage
from bioparser.jobs.queue.dramatiq import DramatiqJobConsumer, DramatiqJobSubmitter
from bioparser.jobs.queue.dramatiq.redis_queue import _create_redis_broker
from bioparser.parser import ParserArtifact
from bioparser.parser.models import ParserInfo
from bioparser.parser_names import DEFAULT_PARSER_NAME
from bioparser.storage import ArtifactMetadata, FileSystemArtifactStorage

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

TEST_REDIS_URL = os.environ.get("BIOPARSER_TEST_REDIS_URL", "redis://localhost:6379/15")
MINIMAL_PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Recorder:
    def __init__(self) -> None:
        self.received: list[ParseJobMessage] = []

    async def handle(self, message: ParseJobMessage) -> None:
        self.received.append(message)

    async def on_malformed(self, payload: object) -> None:
        pytest.fail(f"queue produced a malformed payload: {payload!r}")

    async def on_failed(self, message: ParseJobMessage, exc: BaseException) -> None:
        pytest.fail(f"queue delivery failed for {message.job_id}: {exc}")

    async def aopen(self) -> None:
        return

    async def aclose(self) -> None:
        return


def _create_database(admin_url: str, name: str) -> None:
    from sqlalchemy import create_engine, text

    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine.dispose()


def _drop_database(admin_url: str, name: str) -> None:
    from sqlalchemy import create_engine, text

    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.execute(
            text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :name"),
            {"name": name},
        )
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    engine.dispose()


@pytest.fixture
async def redis_api_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncGenerator[tuple[DramatiqJobConsumer[ParseJobMessage], FileSystemArtifactStorage]]:
    # The queue stays on Redis. Job rows go to a throwaway Postgres database.
    raw = os.environ.get("BIOPARSER_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("BIOPARSER_TEST_DATABASE_URL is not set")
    probe = Redis.from_url(TEST_REDIS_URL)
    try:
        await probe.ping()
    except Exception as exc:  # noqa: BLE001 - any connection failure means "skip"
        await probe.aclose()
        pytest.skip(f"no Redis available at {TEST_REDIS_URL}: {exc}")
    await probe.aclose()

    unique_id = uuid.uuid4().hex
    broker_namespace = f"bioparser-test-api-{unique_id}"
    queue_name = f"parse_{unique_id}"
    admin_url = (
        make_url(sync_database_url(raw))
        .set(database="postgres")
        .render_as_string(hide_password=False)
    )
    name = f"api_{unique_id}"
    _create_database(admin_url, name)
    bare = (
        make_url(raw)
        .set(database=name)
        .set(drivername="postgresql")
        .render_as_string(hide_password=False)
    )
    upgrade(bare)
    await database.open(bare)

    broker = _create_redis_broker(TEST_REDIS_URL, namespace=broker_namespace)
    # The route only sends. This consumer drains the same broker afterwards.
    parse_queue = DramatiqJobConsumer(
        name=queue_name,
        model=ParseJobMessage,
        broker=broker,
        worker_timeout_ms=50,
    )
    submitter = DramatiqJobSubmitter(name=queue_name, broker=broker)
    artifact_storage = FileSystemArtifactStorage(tmp_path / "artifacts")

    # ASGITransport does not run the production lifespan here, so inject the
    # queue and storage the routes still read from app.state. Job queries are
    # the process-wide pool opened above.
    monkeypatch.setattr(app.state, "parse_queue", submitter, raising=False)
    monkeypatch.setattr(app.state, "artifact_storage", artifact_storage, raising=False)

    try:
        yield parse_queue, artifact_storage
    finally:
        broker.flush_all()
        broker.client.delete(broker_namespace)
        broker.client.close()
        await database.aclose()
        _drop_database(admin_url, name)


async def test_redis_backed_submission_and_polling(
    redis_api_dependencies: tuple[DramatiqJobConsumer[ParseJobMessage], FileSystemArtifactStorage],
) -> None:
    """Submit and poll through Postgres job rows and a real Redis queue."""
    parse_queue, artifact_storage = redis_api_dependencies

    async with httpx2.AsyncClient(
        transport=ASGITransport(app),
        base_url="http://test",
        headers={"X-API-Key": TEST_API_KEY},
    ) as client:
        uploaded = await client.post(
            "/api/documents",
            files={"file": ("sample.pdf", MINIMAL_PDF, "application/pdf")},
        )
        assert uploaded.status_code == 201
        checksum = uploaded.json()["checksum"]
        response = await client.post(f"/api/documents/{checksum}/jobs", json={})

        assert response.status_code == 202
        submission = response.json()
        job_id = submission["job_id"]
        assert submission == {"job_id": job_id, "status": "queued"}
        document_checksum = hashlib.sha256(MINIMAL_PDF).hexdigest()

        parsed_job_id = UUID(job_id)
        async with database.transaction() as connection:
            queued = await job_queries.get(connection, parsed_job_id)
        assert queued is not None
        assert queued.created_at.tzinfo is not None
        assert queued == JobState(
            job_id=parsed_job_id,
            status="queued",
            parser=DEFAULT_PARSER_NAME,
            extractor=DEFAULT_EXTRACTOR_NAME,
            document_checksum=document_checksum,
            created_at=queued.created_at,
        )
        assert await artifact_storage.retrieve(f"pdf/{queued.document_checksum}") == MINIMAL_PDF

        poll = await client.get(f"/api/jobs/{job_id}")
        assert poll.status_code == 200
        assert poll.json() == {
            "job_id": job_id,
            "status": "queued",
            "waiting_for": None,
            "waiting_since": None,
        }

        # Drain the real Redis-backed Dramatiq queue to verify the serialized
        # message contract, rather than inspecting an in-memory fake.
        recorder = _Recorder()
        await asyncio.to_thread(parse_queue.consume, recorder, until_empty=True)
        assert recorder.received == [
            ParseJobMessage(
                job_id=queued.job_id,
            )
        ]

        # Worker execution is outside this issue, so simulate only its state
        # transitions through the real store and verify the public mappings.
        async with database.transaction() as connection:
            assert (
                await job_queries.claim(
                    connection,
                    queued.job_id,
                    status="parsing",
                    from_statuses=("queued", "parsing"),
                    max_claims=2,
                )
                == "claimed"
            )
        poll = await client.get(f"/api/jobs/{job_id}")
        assert poll.status_code == 200
        assert poll.json() == {
            "job_id": job_id,
            "status": "parsing",
            "waiting_for": None,
            "waiting_since": None,
        }

        output_artifact_ref = f"art-result-{job_id}"

        await artifact_storage.store(
            ParserArtifact(
                schema_version="1",
                checksum=hashlib.sha256(MINIMAL_PDF).hexdigest(),
                parser=ParserInfo(name="test", version="1", configuration={}),
                pages=[],
            )
            .model_dump_json()
            .encode(),
            ArtifactMetadata(
                artifact_path=output_artifact_ref,
                media_type="application/json",
            ),
        )
        async with database.transaction() as connection:
            assert await job_queries.record_parsed(connection, queued.job_id, output_artifact_ref)
        poll = await client.get(f"/api/jobs/{job_id}")
        assert poll.status_code == 200
        # The status names no storage path
        assert poll.json() == {
            "job_id": job_id,
            "status": "parsed",
            "waiting_for": None,
            "waiting_since": None,
        }

        artifact = await client.get(f"/api/jobs/{job_id}/artifacts/parser")
        assert artifact.status_code == 200
        assert artifact.content == await artifact_storage.retrieve(output_artifact_ref)


async def test_same_pdf_can_be_submitted_twice(
    redis_api_dependencies: tuple[DramatiqJobConsumer[ParseJobMessage], FileSystemArtifactStorage],
) -> None:
    parse_queue, artifact_storage = redis_api_dependencies

    async with httpx2.AsyncClient(
        transport=ASGITransport(app),
        base_url="http://test",
        headers={"X-API-Key": TEST_API_KEY},
    ) as client:
        uploaded = await client.post(
            "/api/documents",
            files={"file": ("sample.pdf", MINIMAL_PDF, "application/pdf")},
        )
        assert uploaded.status_code == 201
        checksum = uploaded.json()["checksum"]
        responses = [
            await client.post(f"/api/documents/{checksum}/jobs", json={}) for _ in range(2)
        ]

    assert [response.status_code for response in responses] == [202, 202]
    job_ids = [UUID(response.json()["job_id"]) for response in responses]
    assert job_ids[0] != job_ids[1]

    states = []
    async with database.transaction() as connection:
        for job_id in job_ids:
            states.append(await job_queries.get(connection, job_id))
    assert all(state is not None for state in states)
    checksums = {state.document_checksum for state in states if state is not None}
    assert checksums == {hashlib.sha256(MINIMAL_PDF).hexdigest()}
    assert await artifact_storage.retrieve(f"pdf/{checksums.pop()}") == MINIMAL_PDF

    recorder = _Recorder()
    await asyncio.to_thread(parse_queue.consume, recorder, until_empty=True)
    assert {message.job_id for message in recorder.received} == set(job_ids)


class _QueueMustNotBeUsed:
    async def submit(self, message: ParseJobMessage) -> None:
        raise AssertionError(f"job {message.job_id} was enqueued after the insert failed")


@pytest.fixture
async def postgres_api(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncGenerator[FileSystemArtifactStorage]:
    """A throwaway Postgres database and filesystem storage, with no queue."""
    raw = os.environ.get("BIOPARSER_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("BIOPARSER_TEST_DATABASE_URL is not set")
    unique_id = uuid.uuid4().hex
    admin_url = (
        make_url(sync_database_url(raw))
        .set(database="postgres")
        .render_as_string(hide_password=False)
    )
    name = f"api_{unique_id}"
    _create_database(admin_url, name)
    bare = (
        make_url(raw)
        .set(database=name)
        .set(drivername="postgresql")
        .render_as_string(hide_password=False)
    )
    try:
        upgrade(bare)
        await database.open(bare)
        artifact_storage = FileSystemArtifactStorage(tmp_path / "artifacts")
        monkeypatch.setattr(app.state, "parse_queue", _QueueMustNotBeUsed(), raising=False)
        monkeypatch.setattr(app.state, "artifact_storage", artifact_storage, raising=False)
        yield artifact_storage
    finally:
        await database.aclose()
        _drop_database(admin_url, name)


async def test_a_failed_job_insert_rolls_back_the_new_document(
    postgres_api: FileSystemArtifactStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The new document row shares the job insert's transaction.

    The job insert fails on the connection the route passed in. A document insert
    that had committed on its own would still be there afterwards.
    """

    async def fail_create(connection: AsyncConnection, state: JobState) -> JobState:
        await connection.execute(text("SELECT 1/0"))
        return state

    monkeypatch.setattr(job_queries, "create", fail_create)
    checksum = hashlib.sha256(MINIMAL_PDF).hexdigest()

    async with httpx2.AsyncClient(
        transport=ASGITransport(app),
        base_url="http://test",
        headers={"X-API-Key": TEST_API_KEY},
    ) as client:
        response = await client.post(
            "/api/extractions",
            files={"file": ("paper.pdf", MINIMAL_PDF, "application/pdf")},
        )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "database_unavailable"
    # Once Postgres confirms the rolled-back document row does not exist, the newly
    # uploaded orphan PDF blob is cleaned up rather than leaked on disk.
    assert not await postgres_api.exists(f"pdf/{checksum}")
    async with database.transaction() as connection:
        assert await document_queries.get(connection, checksum) is None
        assert await job_queries.list_jobs(connection) == []


async def test_dead_worker_unacked_message_is_reclaimed_promptly() -> None:
    """A surviving worker reclaims a crashed worker's unacked message right after heartbeat_timeout."""
    probe = Redis.from_url(TEST_REDIS_URL)
    try:
        await probe.ping()
    except Exception as exc:  # noqa: BLE001 - any connection failure means "skip"
        await probe.aclose()
        pytest.skip(f"no Redis available at {TEST_REDIS_URL}: {exc}")
    await probe.aclose()

    unique_id = uuid.uuid4().hex
    namespace = f"bioparser-test-recovery-{unique_id}"
    queue_name = f"parse_{unique_id}"
    dead_broker = _create_redis_broker(
        TEST_REDIS_URL,
        namespace=namespace,
        heartbeat_timeout_ms=200,
    )
    live_broker = _create_redis_broker(
        TEST_REDIS_URL,
        namespace=namespace,
        heartbeat_timeout_ms=200,
    )
    try:
        submitter = DramatiqJobSubmitter(name=queue_name, broker=dead_broker)
        expected = ParseJobMessage(job_id=uuid.uuid4())
        await submitter.submit(expected)

        # Simulate a worker crashing after fetching the message into its private __acks__ set.
        fetched = await asyncio.to_thread(dead_broker.do_fetch, queue_name, 1)
        assert len(fetched) == 1
        assert (
            dead_broker.client.scard(f"{namespace}:__acks__.{dead_broker.broker_id}.{queue_name}")
            == 1
        )

        # Wait for the dead worker's heartbeat to expire, then start a replacement consumer.
        await asyncio.sleep(0.3)
        consumer = DramatiqJobConsumer(
            name=queue_name,
            model=ParseJobMessage,
            broker=live_broker,
            worker_timeout_ms=50,
        )
        recorder = _Recorder()
        await asyncio.to_thread(consumer.consume, recorder, until_empty=True)
        assert recorder.received == [expected]
    finally:
        live_broker.flush_all()
        live_broker.client.delete(
            f"{namespace}:__heartbeats__",
            f"{namespace}:__acks__.{dead_broker.broker_id}.{queue_name}",
            f"{namespace}:__acks__.{live_broker.broker_id}.{queue_name}",
        )
        dead_broker.close()
        live_broker.close()
