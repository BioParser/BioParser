"""Build the public job bodies. Routes stay in ``app``."""

import asyncio
import logging
from typing import Any, NoReturn, cast

from fastapi import Request
from pydantic import ValidationError

from bioparser.ets.adapter import to_ets_dataset
from bioparser.ets.edits import StoredEdit, apply_job_edits
from bioparser.ets.models import ets_row_from_canonical
from bioparser.extract.models import ExtractionArtifact
from bioparser.jobs import JobState, SafeError
from bioparser.jobs.state import CancelledStage, FailedStage
from bioparser.logging_config import error_fields
from bioparser.storage import (
    ArtifactNotFoundError,
    ArtifactStorage,
    StorageError,
    StoragePayloadError,
)

from .errors import (
    ARTIFACT_INVALID,
    STORAGE_UNAVAILABLE,
    http_error,
)
from .schema import (
    CancelledJobFullResponse,
    CancelledJobResponse,
    EtsRowsResponse,
    FailedJobFullResponse,
    FailedJobResponse,
    JobFullResponse,
    JobResponse,
    JobStatusFullResponse,
    JobStatusResponse,
)

LOGGER = logging.getLogger(__name__)


class _InvalidArtifact(Exception):
    """The stored extraction artifact does not validate."""


def _raise_invalid(exc: ValueError, job_id: object) -> NoReturn:
    """Log a mapping failure without its values, then mark the artifact invalid."""
    extra: dict[str, object] = {"job_id": str(job_id), "artifact": "extraction"}
    extra.update(error_fields(exc))
    if isinstance(exc, ValidationError):
        errors = exc.errors(include_input=False)
        extra["invalid_field_count"] = len(errors)
        extra["invalid_fields"] = [
            ".".join(str(part) for part in error["loc"]) for error in errors[:20]
        ]
    LOGGER.error("job artifact missing or invalid", extra=extra)
    raise _InvalidArtifact from exc


def _record(state: JobState, display_name: str | None, title: str | None) -> dict[str, Any]:
    """The stored record. No storage paths."""
    return {
        "job_id": state.job_id,
        "created_at": state.created_at,
        "display_name": display_name,
        "title": title,
        "parser": state.parser,
        "extractor": state.extractor,
        "document_checksum": state.document_checksum,
        "parsing_started_at": state.parsing_started_at,
        "parsed_at": state.parsed_at,
        "extracting_started_at": state.extracting_started_at,
        "finished_at": state.finished_at,
    }


def _waiting(state: JobState) -> dict[str, Any]:
    return {"waiting_for": state.waiting_for, "waiting_since": state.waiting_since}


def _error(state: JobState) -> SafeError:
    if state.error_code is None:
        raise ValueError("Failed job is missing error_code")
    return SafeError(code=state.error_code)


def _failed_stage(state: JobState) -> FailedStage:
    stage = state.failed_stage
    if stage is None:
        raise ValueError("Failed job is missing failed_stage")
    return stage


def _cancelled_stage(state: JobState) -> CancelledStage:
    if state.status != "cancelled":
        raise ValueError(f"Job is {state.status}, not cancelled")
    stage = state.cancelled_stage
    if stage is None:
        raise ValueError("Cancelled job is missing cancelled_stage")
    return stage


def job_body(state: JobState) -> JobStatusResponse:
    """The public status. No record fields, and no ETS rows."""
    if state.status == "failed":
        return FailedJobResponse(
            job_id=state.job_id,
            status="failed",
            error=_error(state),
            failed_stage=_failed_stage(state),
        )
    if state.status == "cancelled":
        return cancelled_body(state)
    return JobResponse(job_id=state.job_id, status=state.status, **_waiting(state))


def job_body_full(
    state: JobState, display_name: str | None, title: str | None
) -> JobStatusFullResponse:
    """The public status with the stored record. Still no ETS rows."""
    if state.status == "failed":
        return FailedJobFullResponse(
            status="failed",
            error=_error(state),
            failed_stage=_failed_stage(state),
            **_record(state, display_name, title),
        )
    if state.status == "cancelled":
        return cancelled_body_full(state, display_name, title)
    return JobFullResponse(
        status=state.status, **_waiting(state), **_record(state, display_name, title)
    )


def cancelled_body(state: JobState) -> CancelledJobResponse:
    """A cancelled job as `job_body` returns it. Any other status is a `ValueError`."""
    return CancelledJobResponse(
        job_id=state.job_id, status="cancelled", cancelled_stage=_cancelled_stage(state)
    )


def cancelled_body_full(
    state: JobState, display_name: str | None, title: str | None
) -> CancelledJobFullResponse:
    """A cancelled job as `job_body_full` returns it. Any other status is a `ValueError`."""
    return CancelledJobFullResponse(
        status="cancelled",
        cancelled_stage=_cancelled_stage(state),
        **_record(state, display_name, title),
    )


def _ets_rows(
    payload: bytes,
    bibliographic_citation: str,
    job_id: object,
    edits: list[StoredEdit],
) -> EtsRowsResponse:
    """Map one stored artifact into the public ETS body."""
    try:
        artifact = ExtractionArtifact.model_validate_json(payload)
        result = to_ets_dataset(artifact, bibliographic_citation=bibliographic_citation)
        ets_rows = [ets_row_from_canonical(row) for row in result.rows]
        rows = apply_job_edits(ets_rows, edits)
    except ValueError as exc:
        _raise_invalid(exc, job_id)
    return EtsRowsResponse(
        bibliographicCitation=result.bibliographicCitation,
        author=result.author,
        rows=rows,
    )


async def job_ets_rows(
    request: Request,
    state: JobState,
    edits: list[StoredEdit],
) -> EtsRowsResponse:
    """The ETS rows of a done job. A missing or invalid artifact is a safe 500."""
    ref = state.extract_result_ref
    if ref is None:
        LOGGER.error("done job has no extraction artifact", extra={"job_id": str(state.job_id)})
        raise http_error(500, ARTIFACT_INVALID)
    log_fields = {"job_id": str(state.job_id), "artifact": "extraction"}
    storage = cast(ArtifactStorage, request.app.state.artifact_storage)
    try:
        payload = await storage.retrieve(ref)
        return await asyncio.to_thread(
            _ets_rows, payload, state.document_checksum, state.job_id, edits
        )
    except (ArtifactNotFoundError, StoragePayloadError) as exc:
        LOGGER.error("job artifact missing or invalid", extra=log_fields | error_fields(exc))
        raise http_error(500, ARTIFACT_INVALID) from exc
    except _InvalidArtifact as exc:
        raise http_error(500, ARTIFACT_INVALID) from exc
    except StorageError as exc:
        LOGGER.warning("job artifact read failed", extra=log_fields | error_fields(exc))
        raise http_error(503, STORAGE_UNAVAILABLE) from exc
