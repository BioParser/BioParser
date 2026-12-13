from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from bioparser.ets.edits import (
    MAX_EDIT_COLUMN_LENGTH,
    MAX_EDIT_VALUE_LENGTH,
    MAX_PATCH_ETS_EDITS,
)
from bioparser.ets.models import EtsRow
from bioparser.extractor_names import DEFAULT_EXTRACTOR_NAME, ExtractorName
from bioparser.hashing import Sha256Hex
from bioparser.jobs import SafeError
from bioparser.jobs.state import CancelledStage, FailedStage, WaitingService
from bioparser.parser_names import DEFAULT_PARSER_NAME, ParserName

from .errors import TITLE_TOO_LONG, http_error
from .uploads import MAX_RAW_TITLE_LENGTH


class JobRecord(BaseModel):
    """Fields a `detail=full` body adds.

    The stage times are null until the stage reaches them, and on jobs created before
    they were recorded. A retried stage keeps the start of its latest attempt, so the
    parse time and the extraction time count only the attempt that succeeded. The
    total time is ``finished_at - created_at``.
    """

    created_at: AwareDatetime
    display_name: str | None
    title: str | None
    parser: str
    extractor: str
    document_checksum: str
    parsing_started_at: AwareDatetime | None = Field(
        description="When the latest parse attempt started"
    )
    parsed_at: AwareDatetime | None = Field(description="When the parse finished")
    extracting_started_at: AwareDatetime | None = Field(
        description="When the latest extraction attempt started"
    )
    finished_at: AwareDatetime | None = Field(
        description="When the job became done, failed or cancelled"
    )


class HealthResponse(BaseModel):
    status: Literal["ok"]

    model_config = ConfigDict(json_schema_extra={"examples": [{"status": "ok"}]})


class UploadLimitsResponse(BaseModel):
    max_upload_bytes: int = Field(description="Largest PDF the API accepts, in bytes")

    model_config = ConfigDict(json_schema_extra={"examples": [{"max_upload_bytes": 20971520}]})


class ReadinessResponse(BaseModel):
    status: Literal["ready"]

    model_config = ConfigDict(json_schema_extra={"examples": [{"status": "ready"}]})


class ReadinessUnavailableDetail(BaseModel):
    status: Literal["not ready"]
    unavailable: list[str]


class ReadinessUnavailableResponse(BaseModel):
    detail: ReadinessUnavailableDetail

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "detail": {
                        "status": "not ready",
                        "unavailable": ["redis", "postgres"],
                    }
                }
            ]
        }
    )


class AcceptedJobResponse(BaseModel):
    """The 202 body from queueing a job. A later read carries the stored record."""

    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    status: Literal["queued"]


class JobResponse(BaseModel):
    """One job. Its ETS rows are on ``GET /api/jobs/{job_id}/ets``.

    ``waiting_for`` names the service the job is waiting for, and ``waiting_since``
    is when that wait began. Both are null unless the stage deferred the job.
    """

    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    status: Literal["queued", "parsing", "parsed", "extracting", "done"]
    waiting_for: WaitingService | None
    waiting_since: AwareDatetime | None


class JobFullResponse(JobResponse, JobRecord):
    """One job with the stored record."""


class FailedJobResponse(BaseModel):
    """A failed job. ``failed_stage`` is the status the job had when it failed."""

    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    status: Literal["failed"]
    error: SafeError
    failed_stage: FailedStage


class FailedJobFullResponse(FailedJobResponse, JobRecord):
    """A failed job with the stored record beside the error."""


class CancelledJobResponse(BaseModel):
    """A cancelled job. ``cancelled_stage`` is the status the job had when it was cancelled."""

    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    status: Literal["cancelled"]
    cancelled_stage: CancelledStage


class CancelledJobFullResponse(CancelledJobResponse, JobRecord):
    """A cancelled job with the stored record."""


class EtsRowsResponse(BaseModel):
    """The ETS dataset metadata and rows for one done job, in observation order."""

    model_config = ConfigDict(extra="forbid")

    bibliographicCitation: str | None = Field(
        description=(
            "Article citation from the extraction artifact, or null when the "
            "extractor did not set one. The string is not grounded."
        )
    )
    author: str = Field(min_length=1)
    rows: list[EtsRow]


class JobEtsEditOp(BaseModel):
    """One curator change to a single ETS cell on an existing row.

    ``value`` is ``null`` to drop a stored override. Any string, including empty,
    upserts the override.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    observation_index: int = Field(ge=0)
    column: str = Field(min_length=1, max_length=MAX_EDIT_COLUMN_LENGTH)
    value: str | None = Field(max_length=MAX_EDIT_VALUE_LENGTH)


class PatchJobEtsEditsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    edits: list[JobEtsEditOp] = Field(min_length=1, max_length=MAX_PATCH_ETS_EDITS)


class PatchJobEtsEditsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    applied: int = Field(ge=0)


JobStatusResponse = (
    JobResponse
    | JobFullResponse
    | FailedJobResponse
    | FailedJobFullResponse
    | CancelledJobResponse
    | CancelledJobFullResponse
)
JobStatusFullResponse = JobFullResponse | FailedJobFullResponse | CancelledJobFullResponse
# The body of a cancel: the short job, or the stored record too for `?detail=full`.
CancelJobResponse = CancelledJobResponse | CancelledJobFullResponse


class DocumentMetadataResponse(BaseModel):
    checksum: Sha256Hex
    display_name: str | None = None
    upload_time: datetime
    size_bytes: int
    title: str | None = None
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "checksum": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                    "display_name": "sample.pdf",
                    "upload_time": "2026-10-26T12:00:00Z",
                    "size_bytes": 1048576,
                    "title": "Example paper",
                }
            ]
        }
    )


class UpdateDocumentRequest(BaseModel):
    """Set or clear the title shared by all jobs of a document."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    title: str | None = Field(
        description="Document title; null or blank clears it",
        json_schema_extra={"maxLength": MAX_RAW_TITLE_LENGTH},
    )

    @field_validator("title")
    @classmethod
    def _bound_raw_title_length(cls, value: str | None) -> str | None:
        # Checked in Python rather than pydantic-core max_length so lone surrogates
        # (which sanitize_title strips) do not crash Starlette's JSON error renderer.
        if value is not None and len(value) > MAX_RAW_TITLE_LENGTH:
            raise http_error(422, TITLE_TOO_LONG)
        return value


class CreateJobRequest(BaseModel):
    # A Literal, so the OpenAPI schema lists the parser names and the frontend's
    # generated types do too.
    parser: ParserName = Field(default=DEFAULT_PARSER_NAME, description="Parser backend name")
    extractor: ExtractorName = Field(
        default=DEFAULT_EXTRACTOR_NAME, description="Extractor backend name"
    )

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "parser": "mineru",
                    "extractor": "default",
                }
            ]
        },
    )
