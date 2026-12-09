"""Prepare and validate curator ETS edits against a loaded extraction artifact."""

from __future__ import annotations

import asyncio
from typing import NoReturn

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

from .errors import INVALID_ETS_EDIT, http_error


class InvalidEtsEdit(Exception):
    """Curator edit batch failed normalization or validation."""


def _prepare_patch_ets_edits(
    loaded: LoadedExtractionEts,
    edits: list[CellEdit],
    existing: list[StoredEdit],
) -> list[CellEdit]:
    """Sync: normalize edits against ``loaded``, dry-run merge, return batch to persist."""
    try:
        strict = [sanitize_cell_edit(edit) for edit in edits]
        batch = normalize_cell_edits(strict, loaded.extractor_rows)
        checked = job_ets_edit_queries.validate_edits(
            batch,
            row_count=loaded.row_count,
        )
        for _edit, error in checked:
            if error is not None:
                raise InvalidEtsEdit(error)
        projected = project_stored_edits(existing, batch)
        apply_job_edits(loaded.extractor_rows, projected)
        return batch
    except ValueError as exc:
        raise InvalidEtsEdit(str(exc)) from exc


async def prepare_patch_ets_edits(
    loaded: LoadedExtractionEts,
    edits: list[CellEdit],
    existing: list[StoredEdit],
) -> list[CellEdit]:
    """Validate the edit batch against ``loaded`` off the event loop."""
    return await asyncio.to_thread(_prepare_patch_ets_edits, loaded, edits, existing)


def raise_http_for_invalid_ets_edit(exc: InvalidEtsEdit) -> NoReturn:
    """Map edit normalization or validation failures to HTTP 422."""
    detail = INVALID_ETS_EDIT.model_copy(update={"message": str(exc)})
    raise http_error(422, detail) from exc