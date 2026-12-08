"""Curator overrides of ETS cells on done jobs.

Revision ID: 20261207_150000
Revises: 20261203_120000
Create Date: 2026-12-07 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261207_150000"
down_revision: str | None = "20261207_120000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "job_ets_edits",
        sa.Column(
            "job_id", sa.Uuid(), sa.ForeignKey("jobs.job_id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("observation_index", sa.Integer(), nullable=False),
        sa.Column("column", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("job_id", "observation_index", "column", name="job_ets_edits_pkey"),
        sa.CheckConstraint("observation_index >= 0", name="job_ets_edits_observation_index_check"),
    )


def downgrade() -> None:
    op.drop_table("job_ets_edits")
