"""Prepare and validate curator ETS edits against a loaded extraction artifact."""

from __future__ import annotations

import asyncio
from typing import NoReturn

from bioparser.api.extraction_artifact import LoadedExtractionEts
from bioparser.ets.edits import (
    CellEdit,
    StoredEdit,
    apply_job_edits,
    editable_column,
    normalize_cell_edits,
    project_stored_edits,
    sanitize_cell_edit,
    storage_column_name,
    validate_cell_edits,
    validate_new_cell_values,
)

from .errors import INVALID_ETS_EDIT, http_error


class InvalidEtsEdit(Exception):
    """Curator edit batch failed normalization or validation."""


def _normalize_and_validate_batch(
    loaded: LoadedExtractionEts,
    edits: list[CellEdit],
) -> list[CellEdit]:
    """Sync: sanitize, normalize against extractor rows, and validate batch values."""
    try:
        strict = [sanitize_cell_edit(edit) for edit in edits]
        batch = normalize_cell_edits(strict, loaded.extractor_rows)
        validate_cell_edits(batch, row_count=loaded.row_count)
        validate_new_cell_values(batch, already_sanitized=True)
        return batch
    except ValueError as exc:
        raise InvalidEtsEdit(str(exc)) from exc


async def normalize_patch_ets_edits(
    loaded: LoadedExtractionEts,
    edits: list[CellEdit],
) -> list[CellEdit]:
    """Run CPU-bound batch normalization and validation off the event loop before opening a DB tx."""
    return await asyncio.to_thread(_normalize_and_validate_batch, loaded, edits)


def verify_projected_ets_edits(
    loaded: LoadedExtractionEts,
    existing: list[StoredEdit],
    batch: list[CellEdit],
    *,
    batch_sanitized: bool = False,
) -> None:
    """Fast dry-run merge over only the touched rows so the DB lock is held minimally.

    When ``batch_sanitized`` is true (after ``normalize_patch_ets_edits``), cells
    supplied by ``batch`` are not re-normalized while any pre-existing stored
    edits from Postgres remain validated identically to ``GET /ets``.
    """
    if not batch:
        return
    touched = {edit.observation_index for edit in batch}
    relevant_existing = [e for e in existing if e.observation_index in touched]
    projected = project_stored_edits(relevant_existing, batch)
    try:
        subset_rows = [loaded.extractor_rows[idx] for idx in sorted(touched)]
        index_map = {orig: new for new, orig in enumerate(sorted(touched))}
        remapped = [
            StoredEdit(index_map[e.observation_index], e.column, e.value) for e in projected
        ]
        sanitized_keys: set[tuple[int, str]] | None = None
        if batch_sanitized:
            sanitized_keys = {
                (index_map[e.observation_index], storage_column_name(e.column))
                for e in batch
                if e.value is not None and editable_column(e.column) is not None
            }
        apply_job_edits(subset_rows, remapped, sanitized_keys=sanitized_keys)
    except ValueError as exc:
        raise InvalidEtsEdit(str(exc)) from exc


async def verify_projected_ets_edits_async(
    loaded: LoadedExtractionEts,
    existing: list[StoredEdit],
    batch: list[CellEdit],
    *,
    batch_sanitized: bool = False,
) -> None:
    """Offload touched-row dry-run projection off the event loop."""
    if not batch:
        return
    await asyncio.to_thread(
        verify_projected_ets_edits,
        loaded,
        existing,
        batch,
        batch_sanitized=batch_sanitized,
    )


def raise_http_for_invalid_ets_edit(exc: InvalidEtsEdit) -> NoReturn:
    """Map edit normalization or validation failures to HTTP 422."""
    detail = INVALID_ETS_EDIT.model_copy(update={"message": str(exc)})
    raise http_error(422, detail) from exc
