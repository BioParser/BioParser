"""Load a job's stored extraction artifact and map it for ETS when handlers need rows."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Literal, NoReturn

from pydantic import ValidationError

from bioparser.ets.adapter import to_ets_rows
from bioparser.ets.models import EtsRow
from bioparser.extract.models import ExtractionArtifact
from bioparser.logging_config import error_fields
from bioparser.storage import (
    ArtifactNotFoundError,
    ArtifactStorage,
    StorageError,
    StoragePayloadError,
)

from .errors import (
    ARTIFACT_INVALID,
    ARTIFACT_NOT_AVAILABLE,
    STORAGE_UNAVAILABLE,
    http_error,
)

LOGGER = logging.getLogger(__name__)

type _MissingExtractionRef = Literal["not_available", "invalid_on_done_job"]


class InvalidExtractionArtifact(Exception):
    """The stored extraction artifact does not validate or map to ETS."""


class ExtractionArtifactLoadError(Exception):
    """The extraction artifact could not be read from storage."""


class ExtractionArtifactRefNotAvailable(ExtractionArtifactLoadError):
    """The job has no extraction artifact ref yet."""


class ExtractionArtifactRefMissingOnDoneJob(ExtractionArtifactLoadError):
    """A done job is missing its extraction artifact ref."""


class ExtractionArtifactStorageInvalid(ExtractionArtifactLoadError):
    """Stored bytes are missing or unusable at the ref."""


class ExtractionArtifactStorageUnavailable(ExtractionArtifactLoadError):
    """Storage could not be reached for the extraction artifact."""


@dataclass(frozen=True, slots=True)
class LoadedExtractionEts:
    """One parsed artifact and its extractor baseline rows for edit merging."""

    artifact: ExtractionArtifact
    extractor_rows: list[EtsRow]

    @property
    def row_count(self) -> int:
        return len(self.artifact.observations)


def _log_invalid_artifact(exc: ValueError, job_id: object) -> None:
    extra: dict[str, object] = {"job_id": str(job_id), "artifact": "extraction"}
    extra.update(error_fields(exc))
    if isinstance(exc, ValidationError):
        errors = exc.errors(include_input=False)
        extra["invalid_field_count"] = len(errors)
        extra["invalid_fields"] = [
            ".".join(str(part) for part in error["loc"]) for error in errors[:20]
        ]
    LOGGER.error("job artifact missing or invalid", extra=extra)


def raise_invalid_extraction_artifact(exc: ValueError, job_id: object) -> NoReturn:
    """Log and raise after a mapping step fails on a parsed artifact."""
    _log_invalid_artifact(exc, job_id)
    raise InvalidExtractionArtifact from exc


def parse_job_extraction_ets(payload: bytes) -> LoadedExtractionEts:
    """Parse ``payload`` once and map rows. Propagates validation errors to the caller."""
    artifact = ExtractionArtifact.model_validate_json(payload)
    return LoadedExtractionEts(artifact, to_ets_rows(artifact))


def parse_job_extraction_ets_or_raise(payload: bytes, job_id: object) -> LoadedExtractionEts:
    """Parse ``payload`` once and map extractor baseline :class:`EtsRow` list."""
    try:
        return parse_job_extraction_ets(payload)
    except ValueError as exc:
        raise_invalid_extraction_artifact(exc, job_id)


async def _retrieve_job_extraction_artifact(
    storage: ArtifactStorage,
    ref: str | None,
    job_id: object,
    *,
    missing_ref: _MissingExtractionRef,
) -> bytes:
    if ref is None:
        if missing_ref == "invalid_on_done_job":
            LOGGER.error("done job has no extraction artifact", extra={"job_id": str(job_id)})
            raise ExtractionArtifactRefMissingOnDoneJob()
        raise ExtractionArtifactRefNotAvailable()
    log_fields = {"job_id": str(job_id), "artifact": "extraction"}
    try:
        return await storage.retrieve(ref)
    except (ArtifactNotFoundError, StoragePayloadError) as exc:
        LOGGER.error("job artifact missing or invalid", extra=log_fields | error_fields(exc))
        raise ExtractionArtifactStorageInvalid() from exc
    except StorageError as exc:
        LOGGER.warning("job artifact read failed", extra=log_fields | error_fields(exc))
        raise ExtractionArtifactStorageUnavailable() from exc


async def retrieve_job_extraction_artifact_when_available(
    storage: ArtifactStorage,
    ref: str | None,
    job_id: object,
) -> bytes:
    """Read extraction bytes for ``GET .../artifacts/extraction`` (409 when no ref yet)."""
    return await _retrieve_job_extraction_artifact(
        storage, ref, job_id, missing_ref="not_available"
    )


async def retrieve_job_extraction_artifact_for_done_job(
    storage: ArtifactStorage,
    ref: str | None,
    job_id: object,
) -> bytes:
    """Read extraction bytes after the route has confirmed the job is done."""
    return await _retrieve_job_extraction_artifact(
        storage, ref, job_id, missing_ref="invalid_on_done_job"
    )


async def load_job_extraction_ets_for_done_job(
    storage: ArtifactStorage,
    ref: str | None,
    job_id: object,
) -> LoadedExtractionEts:
    """Retrieve once, then parse and map baseline ETS rows off the event loop."""
    payload = await retrieve_job_extraction_artifact_for_done_job(storage, ref, job_id)
    return await asyncio.to_thread(parse_job_extraction_ets_or_raise, payload, job_id)


def raise_http_for_extraction_artifact_error(exc: BaseException) -> NoReturn:
    """Map shared load errors to HTTP responses for extraction artifact routes."""
    if isinstance(exc, ExtractionArtifactRefNotAvailable):
        raise http_error(409, ARTIFACT_NOT_AVAILABLE) from exc
    if isinstance(exc, ExtractionArtifactRefMissingOnDoneJob):
        raise http_error(500, ARTIFACT_INVALID) from exc
    if isinstance(exc, InvalidExtractionArtifact):
        raise http_error(500, ARTIFACT_INVALID) from exc
    if isinstance(exc, ExtractionArtifactStorageInvalid):
        raise http_error(500, ARTIFACT_INVALID) from exc
    if isinstance(exc, ExtractionArtifactStorageUnavailable):
        raise http_error(503, STORAGE_UNAVAILABLE) from exc
    raise exc
