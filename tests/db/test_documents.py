"""Document query coverage. The Postgres tests need BIOPARSER_TEST_DATABASE_URL."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from bioparser.db import documents as document_queries
from bioparser.db import engine as db_engine
from bioparser.db.documents import (
    Document,
    DocumentRecord,
    _row_to_document_record,
)
from bioparser.db.engine import sync_database_url
from bioparser.db.migrate import upgrade

CHECKSUM = "ab" * 32
OTHER_CHECKSUM = "cd" * 32


def test_row_to_document_record() -> None:
    now = datetime.now(UTC)
    row = {
        "checksum": "a" * 64,
        "display_name": "sample.pdf",
        "size_bytes": 1024,
        "created_at": now,
        "title": "Example paper",
    }
    record = _row_to_document_record(row)
    assert record.checksum == "a" * 64
    assert record.display_name == "sample.pdf"
    assert record.size_bytes == 1024
    assert record.created_at == now
    assert record.title == "Example paper"


def test_document_model_tablename() -> None:
    assert Document.__tablename__ == "documents"
    assert len(Document.__table__.columns) == 5
    assert Document.__table__.c.checksum.primary_key is True


def test_document_record_frozen() -> None:
    record = DocumentRecord(
        checksum="b" * 64,
        display_name=None,
        title=None,
        size_bytes=500,
        created_at=datetime.now(UTC),
    )
    with pytest.raises(ValidationError):
        record.checksum = "c" * 64


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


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
    name = f"docs_{uuid.uuid4().hex}"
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
async def test_create_stores_title_for_a_new_checksum(database: str) -> None:
    del database
    async with db_engine.transaction() as connection:
        doc, created = await document_queries.create(
            connection,
            checksum=CHECKSUM,
            display_name="paper.pdf",
            size_bytes=128,
            title="Darwin's paper",
        )
        fetched = await document_queries.get(connection, CHECKSUM)

    assert created is True
    assert doc.checksum == CHECKSUM
    assert doc.display_name == "paper.pdf"
    assert doc.title == "Darwin's paper"
    assert doc.size_bytes == 128
    assert fetched == doc


@pytest.mark.integration
@pytest.mark.anyio
async def test_create_with_title_replaces_stored_title_and_keeps_filename(database: str) -> None:
    del database
    async with db_engine.transaction() as connection:
        original, first_created = await document_queries.create(
            connection,
            checksum=CHECKSUM,
            display_name="original.pdf",
            size_bytes=256,
            title="Initial title",
        )
        updated, second_created = await document_queries.create(
            connection,
            checksum=CHECKSUM,
            display_name="reupload.pdf",
            size_bytes=999,
            title="Replacement title",
        )
        fetched = await document_queries.get(connection, CHECKSUM)

    assert first_created is True
    assert second_created is False
    assert updated.display_name == original.display_name == "original.pdf"
    assert updated.size_bytes == original.size_bytes == 256
    assert updated.title == "Replacement title"
    assert fetched == updated


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.parametrize("empty_title", [None, ""])
async def test_create_with_empty_title_keeps_stored_title(
    database: str, empty_title: str | None
) -> None:
    del database
    async with db_engine.transaction() as connection:
        await document_queries.create(
            connection,
            checksum=CHECKSUM,
            display_name="paper.pdf",
            size_bytes=128,
            title="Stored title",
        )
        doc, created = await document_queries.create(
            connection,
            checksum=CHECKSUM,
            display_name="other.pdf",
            size_bytes=256,
            title=empty_title,
        )
        fetched = await document_queries.get(connection, CHECKSUM)

    assert created is False
    assert doc.title == "Stored title"
    assert doc.display_name == "paper.pdf"
    assert fetched == doc


@pytest.mark.integration
@pytest.mark.anyio
async def test_update_title_sets_replaces_clears_and_returns_none_when_missing(
    database: str,
) -> None:
    del database
    async with db_engine.transaction() as connection:
        missing = await document_queries.update_title(connection, OTHER_CHECKSUM, "Missing")
        await document_queries.create(
            connection,
            checksum=CHECKSUM,
            display_name="paper.pdf",
            size_bytes=128,
        )
        named = await document_queries.update_title(connection, CHECKSUM, "First title")
        renamed = await document_queries.update_title(connection, CHECKSUM, "Second title")
        cleared = await document_queries.update_title(connection, CHECKSUM, None)
        fetched = await document_queries.get(connection, CHECKSUM)

    assert missing is None
    assert named is not None and named.title == "First title"
    assert renamed is not None and renamed.title == "Second title"
    assert cleared is not None and cleared.title is None
    assert cleared.display_name == "paper.pdf"
    assert fetched == cleared
