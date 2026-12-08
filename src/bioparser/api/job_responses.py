"""Build the public job bodies. Routes stay in ``app``."""

import asyncio
import logging
import weakref
from typing import Any, NoReturn, cast
from uuid import UUID

from fastapi import Request
from pydantic import ValidationError

from bioparser.artifact_paths import ets_edits_path
from bioparser.ets.adapter import EtsResult, to_ets
from bioparser.ets.edits import (
    ETS_EDITS_SCHEMA_VERSION,
    EditableEtsColumn,
    EtsEditError,
    EtsEditsArtifact,
    apply_ets_edits,
    merge_ets_edits,
    validate_patch_values,
)
from bioparser.extract.models import ExtractionArtifact
from bioparser.jobs import JobState, SafeError
from bioparser.jobs.state import CancelledStage, FailedStage
from bioparser.logging_config import error_fields
from bioparser.storage import (
    ArtifactMetadata,
    ArtifactNotFoundError,
    ArtifactStorage,
    CreationInfo,
    StorageError,
    StoragePayloadError,
)

from .errors import (
    ARTIFACT_INVALID,
    STORAGE_UNAVAILABLE,
    ErrorDetail,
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
    UpdateEtsRowsRequest,
)

LOGGER = logging.getLogger(__name__)
# Serializes concurrent PATCH read-modify-write cycles for the same job within this process.
# WeakValueDictionary drops each lock once no request is holding it.
# Assumes single-replica API deployments (replicas: 1); scaling past 1 replica would require
# a cross-process lock or optimistic concurrency check on the edits artifact.
_JOB_EDIT_LOCKS: weakref.WeakValueDictionary[UUID, asyncio.Lock] = weakref.WeakValueDictionary()


def _job_edit_lock(job_id: UUID) -> asyncio.Lock:
    lock = _JOB_EDIT_LOCKS.get(job_id)
    if lock is None:
        lock = asyncio.Lock()
        _JOB_EDIT_LOCKS[job_id] = lock
    return lock


class _InvalidArtifact(Exception):
    """The stored extraction artifact does not validate."""


def _raise_invalid(exc: ValueError, job_id: object, *, artifact: str = "extraction") -> NoReturn:
    """Log a mapping failure without its values, then mark the artifact invalid."""
    extra: dict[str, object] = {"job_id": str(job_id), "artifact": artifact}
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


def _load_base_and_edits(
    payload: bytes,
    edits_payload: bytes | None,
    bibliographic_citation: str,
    job_id: object,
) -> tuple[EtsResult, EtsEditsArtifact]:
    """Decode the stored extraction artifact and optional edits overlay."""
    try:
        artifact = ExtractionArtifact.model_validate_json(payload)
        base = to_ets(artifact, bibliographic_citation=bibliographic_citation)
    except ValueError as exc:
        _raise_invalid(exc, job_id, artifact="extraction")
    try:
        edits = (
            EtsEditsArtifact.model_validate_json(edits_payload)
            if edits_payload is not None
            else EtsEditsArtifact()
        )
    except ValueError as exc:
        _raise_invalid(exc, job_id, artifact="ets-edits")
    return base, edits


def _ets_result(
    payload: bytes,
    edits_payload: bytes | None,
    bibliographic_citation: str,
    job_id: object,
) -> EtsResult:
    """Map one stored extraction artifact and optional edits overlay into ETS rows."""
    base, edits = _load_base_and_edits(payload, edits_payload, bibliographic_citation, job_id)
    try:
        return apply_ets_edits(base, edits)
    except ValueError as exc:
        _raise_invalid(exc, job_id, artifact="ets-edits")


def _to_response(result: EtsResult) -> EtsRowsResponse:
    return EtsRowsResponse(
        bibliographicCitation=result.bibliographicCitation,
        author=result.author,
        rows=result.rows,
    )


async def _retrieve_optional_edits(storage: ArtifactStorage, job_id: UUID) -> bytes | None:
    edits_ref = ets_edits_path(job_id)
    try:
        return await storage.retrieve(edits_ref)
    except ArtifactNotFoundError:
        # Distinguish "no edits stored yet" from "metadata exists but blob is missing/corrupt"
        # so a damaged edits artifact fails with 500 instead of silently wiping saved edits.
        if await storage.exists(edits_ref):
            raise
        return None


async def job_ets_rows(request: Request, state: JobState) -> EtsRowsResponse:
    """The ETS rows of a done job, with any persisted curator edits applied."""
    ref = state.extract_result_ref
    if ref is None:
        LOGGER.error("done job has no extraction artifact", extra={"job_id": str(state.job_id)})
        raise http_error(500, ARTIFACT_INVALID)
    artifact_label = "extraction"
    storage = cast(ArtifactStorage, request.app.state.artifact_storage)
    try:
        payload = await storage.retrieve(ref)
        artifact_label = "ets-edits"
        edits_payload = await _retrieve_optional_edits(storage, state.job_id)
        effective = await asyncio.to_thread(
            _ets_result, payload, edits_payload, state.document_checksum, state.job_id
        )
        return _to_response(effective)
    except (ArtifactNotFoundError, StoragePayloadError) as exc:
        log_fields = {"job_id": str(state.job_id), "artifact": artifact_label}
        LOGGER.error("job artifact missing or invalid", extra=log_fields | error_fields(exc))
        raise http_error(500, ARTIFACT_INVALID) from exc
    except _InvalidArtifact as exc:
        raise http_error(500, ARTIFACT_INVALID) from exc
    except StorageError as exc:
        log_fields = {"job_id": str(state.job_id), "artifact": artifact_label}
        LOGGER.warning("job artifact read failed", extra=log_fields | error_fields(exc))
        raise http_error(503, STORAGE_UNAVAILABLE) from exc


def _merge_and_apply(
    payload: bytes,
    edits_payload: bytes | None,
    bibliographic_citation: str,
    job_id: object,
    patches: list[tuple[int, dict[EditableEtsColumn, str | None]]],
) -> tuple[bytes | None, EtsResult]:
    base, existing = _load_base_and_edits(payload, edits_payload, bibliographic_citation, job_id)
    merged = merge_ets_edits(base, existing, patches)
    effective = apply_ets_edits(base, merged)
    # Skip writing an empty edits file if nothing changed and no edits file exists yet.
    if merged == existing and (edits_payload is not None or not merged.rows):
        return None, effective
    return merged.model_dump_json().encode("utf-8"), effective


async def update_job_ets_rows(
    request: Request,
    state: JobState,
    body: UpdateEtsRowsRequest,
) -> EtsRowsResponse:
    """Persist curator edits for a done job and return the updated ETS rows."""
    ref = state.extract_result_ref
    if ref is None:
        LOGGER.error("done job has no extraction artifact", extra={"job_id": str(state.job_id)})
        raise http_error(500, ARTIFACT_INVALID)

    patches = [(patch.row_index, patch.fields) for patch in body.edits]
    try:
        validate_patch_values(patches)
    except EtsEditError as exc:
        raise http_error(422, ErrorDetail(code="invalid_ets_edit", message=str(exc))) from None

    storage = cast(ArtifactStorage, request.app.state.artifact_storage)
    edits_ref = ets_edits_path(state.job_id)

    async with _job_edit_lock(state.job_id):
        artifact_label = "extraction"
        try:
            payload = await storage.retrieve(ref)
            artifact_label = "ets-edits"
            edits_payload = await _retrieve_optional_edits(storage, state.job_id)
            serialized, effective = await asyncio.to_thread(
                _merge_and_apply,
                payload,
                edits_payload,
                state.document_checksum,
                state.job_id,
                patches,
            )
            if serialized is not None:
                metadata = ArtifactMetadata(
                    artifact_path=edits_ref,
                    media_type="application/json",
                    content_schema_version=ETS_EDITS_SCHEMA_VERSION,
                    creation_info=CreationInfo(created_by="api"),
                )
                await storage.replace(serialized, metadata)
            return _to_response(effective)
        except EtsEditError as exc:
            raise http_error(422, ErrorDetail(code="invalid_ets_edit", message=str(exc))) from None
        except (ArtifactNotFoundError, StoragePayloadError) as exc:
            log_fields = {"job_id": str(state.job_id), "artifact": artifact_label}
            LOGGER.error("job artifact missing or invalid", extra=log_fields | error_fields(exc))
            raise http_error(500, ARTIFACT_INVALID) from exc
        except _InvalidArtifact as exc:
            raise http_error(500, ARTIFACT_INVALID) from exc
        except StorageError as exc:
            log_fields = {"job_id": str(state.job_id), "artifact": artifact_label}
            LOGGER.warning("job ets edits write failed", extra=log_fields | error_fields(exc))
            raise http_error(503, STORAGE_UNAVAILABLE) from exc
