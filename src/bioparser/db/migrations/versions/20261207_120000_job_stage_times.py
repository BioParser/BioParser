"""Record when each stage of a job started and ended.

Revision ID: 20261207_120000
Revises: 20261203_120000
Create Date: 2026-12-07 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261207_120000"
down_revision: str | None = "20261203_120000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Column, then the check that keeps it from being set before the status that writes it.
_STAGE_TIMES = {
    "parsing_started_at": "parsing_started_at IS NULL OR status <> 'queued'",
    "parsed_at": "parsed_at IS NULL OR status NOT IN ('queued', 'parsing')",
    "extracting_started_at": (
        "extracting_started_at IS NULL OR status NOT IN ('queued', 'parsing', 'parsed')"
    ),
    "finished_at": "finished_at IS NULL OR status IN ('done', 'failed', 'cancelled')",
}


def upgrade() -> None:
    """Add the four stage times, empty on every existing row.

    There is no backfill: `updated_at` changes on every write, so it cannot say when
    a stage ended. Older jobs show no stage times.
    """
    for column, check in _STAGE_TIMES.items():
        op.add_column("jobs", sa.Column(column, sa.DateTime(timezone=True), nullable=True))
        op.create_check_constraint(f"jobs_{column}_check", "jobs", check)


def downgrade() -> None:
    """Drop the stage times. Nothing else depends on them."""
    for column in reversed(_STAGE_TIMES):
        op.drop_constraint(f"jobs_{column}_check", "jobs", type_="check")
        op.drop_column("jobs", column)
