"""Curator ETS cell overrides per job."""

from __future__ import annotations

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Integer, Text, Uuid, delete, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.orm import Mapped, mapped_column

from bioparser.db.base import Base
from bioparser.db.jobs import Job
from bioparser.ets.edits import CellEdit, StoredEdit, storage_column_name


class JobEtsEdit(Base):
    __tablename__ = "job_ets_edits"
    __table_args__ = (
        CheckConstraint("observation_index >= 0", name="job_ets_edits_observation_index_check"),
    )

    job_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("jobs.job_id", ondelete="CASCADE"), primary_key=True
    )
    observation_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    column: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)


async def list_for_job(
    connection: AsyncConnection,
    job_id: UUID,
    *,
    observation_indices: Collection[int] | None = None,
) -> list[StoredEdit]:
    stmt = select(
        JobEtsEdit.observation_index,
        JobEtsEdit.column,
        JobEtsEdit.value,
    ).where(JobEtsEdit.job_id == job_id)
    if observation_indices is not None:
        indices = tuple(observation_indices)
        if not indices:
            return []
        stmt = stmt.where(JobEtsEdit.observation_index.in_(indices))
    stmt = stmt.order_by(JobEtsEdit.observation_index, JobEtsEdit.column)
    rows = (await connection.execute(stmt)).all()
    return [
        StoredEdit(
            observation_index=int(row.observation_index),
            column=str(row.column),
            value=str(row.value),
        )
        for row in rows
    ]


async def apply_edits(
    connection: AsyncConnection,
    job_id: UUID,
    edits: list[CellEdit],
) -> None:
    if not edits:
        return
    # Coalesce repeated edits to the same (observation_index, column) in batch order
    # so a single batched DELETE and a single batched INSERT ... ON CONFLICT suffice.
    final_by_key: dict[tuple[int, str], str | None] = {}
    for edit in edits:
        column = storage_column_name(edit.column)
        final_by_key[(edit.observation_index, column)] = edit.value

    delete_keys = [key for key, value in final_by_key.items() if value is None]
    upsert_rows = [
        {
            "job_id": job_id,
            "observation_index": obs_index,
            "column": column,
            "value": value,
        }
        for (obs_index, column), value in final_by_key.items()
        if value is not None
    ]

    if delete_keys:
        await connection.execute(
            delete(JobEtsEdit).where(
                JobEtsEdit.job_id == job_id,
                tuple_(JobEtsEdit.observation_index, JobEtsEdit.column).in_(delete_keys),
            )
        )

    if upsert_rows:
        stmt = pg_insert(JobEtsEdit).values(upsert_rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=["job_id", "observation_index", "column"],
            set_={"value": stmt.excluded.value},
        )
        await connection.execute(stmt)


# Ensure FK target exists for Alembic autogenerate parity with migration.
_ = Job
