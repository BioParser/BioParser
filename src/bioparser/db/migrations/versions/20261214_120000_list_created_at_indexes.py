"""Add created_at DESC indexes for active jobs and documents list queries.

Revision ID: 20261214_120000
Revises: 20261207_150000
Create Date: 2026-12-14 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261214_120000"
down_revision: str | None = "20261207_150000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "jobs_active_created_at_idx",
        "jobs",
        [sa.text("created_at DESC"), sa.text("job_id DESC")],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "documents_created_at_idx",
        "documents",
        [sa.text("created_at DESC"), sa.text("checksum DESC")],
    )


def downgrade() -> None:
    op.drop_index("documents_created_at_idx", table_name="documents")
    op.drop_index("jobs_active_created_at_idx", table_name="jobs")
