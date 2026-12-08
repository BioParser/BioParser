"""Curator ETS cell overrides per job."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Integer, Text, Uuid, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.orm import Mapped, mapped_column

from bioparser.db.base import Base
from bioparser.db.jobs import Job
from bioparser.ets.edits import CellEdit, StoredEdit, editable_column, storage_column_name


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


async def list_for_job(connection: AsyncConnection, job_id: UUID) -> list[StoredEdit]:
    rows = (
        await connection.execute(
            select(
                JobEtsEdit.observation_index,
                JobEtsEdit.column,
                JobEtsEdit.value,
            )
            .where(JobEtsEdit.job_id == job_id)
            .order_by(JobEtsEdit.observation_index, JobEtsEdit.column)
        )
    ).all()
    return [
        StoredEdit(
            observation_index=int(row.observation_index),
            column=str(row.column),
            value=str(row.value),
        )
        for row in rows
    ]


def validate_edits(
    edits: list[CellEdit],
    *,
    row_count: int,
) -> list[tuple[CellEdit, str | None]]:
    """Return each edit with an error message, or None when valid."""
    checked: list[tuple[CellEdit, str | None]] = []
    for edit in edits:
        if edit.observation_index < 0 or edit.observation_index >= row_count:
            checked.append((edit, "observation_index out of range"))
            continue
        field = editable_column(edit.column)
        if field is None:
            checked.append((edit, "column is not editable"))
            continue
        if edit.action == "set":
            if edit.value is None:
                checked.append((edit, "set requires value"))
                continue
        elif edit.action in ("clear", "revert") and edit.value is not None:
            checked.append((edit, f"{edit.action} must not include value"))
            continue
        checked.append((edit, None))
    return checked


async def apply_edits(
    connection: AsyncConnection,
    job_id: UUID,
    edits: list[CellEdit],
) -> None:
    for edit in edits:
        column = storage_column_name(edit.column)
        key = {
            "job_id": job_id,
            "observation_index": edit.observation_index,
            "column": column,
        }
        if edit.action == "revert":
            await connection.execute(
                delete(JobEtsEdit).where(
                    JobEtsEdit.job_id == job_id,
                    JobEtsEdit.observation_index == edit.observation_index,
                    JobEtsEdit.column == column,
                )
            )
            continue
        value = "" if edit.action == "clear" else (edit.value or "")
        stmt = (
            pg_insert(JobEtsEdit)
            .values(**key, value=value)
            .on_conflict_do_update(
                index_elements=["job_id", "observation_index", "column"],
                set_={"value": value},
            )
        )
        await connection.execute(stmt)


# Ensure FK target exists for Alembic autogenerate parity with migration.
_ = Job
