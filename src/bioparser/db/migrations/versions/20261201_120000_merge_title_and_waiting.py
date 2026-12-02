"""Merge the document title and job waiting migrations.

Revision ID: 20261201_120000
Revises: 20261128_150000, 20261128_120000
Create Date: 2026-12-01 12:00:00
"""

from collections.abc import Sequence

revision: str = "20261201_120000"
down_revision: str | Sequence[str] | None = ("20261128_150000", "20261128_120000")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Both parent migrations supply the schema changes."""


def downgrade() -> None:
    """Keep both parent revisions when removing the merge point."""
