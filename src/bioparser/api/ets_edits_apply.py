"""Sync ETS edit preparation against a stored extraction artifact."""

from __future__ import annotations

from bioparser.api.extraction_artifact import LoadedExtractionEts
from bioparser.db import job_ets_edits as job_ets_edit_queries
from bioparser.ets.edits import (
    CellEdit,
    StoredEdit,
    apply_job_edits,
    normalize_cell_edits,
    project_stored_edits,
    sanitize_cell_edit,
)


def prepare_patch_ets_edits(
    loaded: LoadedExtractionEts,
    ops: list[tuple[int, str, str | None]],
    existing: list[StoredEdit],
) -> list[CellEdit]:
    """Normalize edits against ``loaded``, dry-run merge, return batch to persist."""
    strict = [
        sanitize_cell_edit(CellEdit(observation_index=index, column=column, value=value))
        for index, column, value in ops
    ]
    batch = normalize_cell_edits(strict, loaded.extractor_rows)
    checked = job_ets_edit_queries.validate_edits(
        batch,
        row_count=loaded.row_count,
    )
    for _edit, error in checked:
        if error is not None:
            raise ValueError(error)
    projected = project_stored_edits(existing, batch)
    apply_job_edits(loaded.extractor_rows, projected)
    return batch