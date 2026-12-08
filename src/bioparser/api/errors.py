from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel

ErrorCode = Literal[
    "missing_file",
    "empty_file",
    "invalid_pdf",
    "unsupported_content_type",
    "invalid_content_length",
    "job_not_found",
    "job_not_finished",
    "job_already_finished",
    "invalid_job_id",
    "content_too_large",
    "storage_unavailable",
    "artifact_invalid",
    "job_state_unreadable",
    "database_unavailable",
    "queue_unavailable",
    "artifact_not_available",
    "unauthorized",
    "document_not_found",
    "invalid_checksum",
    "invalid_ets_edit",
    "title_too_long",
]


class ErrorDetail(BaseModel):
    code: ErrorCode
    message: str


class ErrorResponse(BaseModel):
    detail: ErrorDetail


MISSING_FILE = ErrorDetail(code="missing_file", message="No file part in the request")
EMPTY_FILE = ErrorDetail(code="empty_file", message="Uploaded file is empty")
INVALID_PDF = ErrorDetail(code="invalid_pdf", message="File does not look like a PDF")
INVALID_CONTENT_LENGTH = ErrorDetail(
    code="invalid_content_length",
    message="Content-Length header must be a non-negative integer",
)
UNSUPPORTED_CONTENT_TYPE = ErrorDetail(
    code="unsupported_content_type",
    message="Only application/pdf uploads are accepted",
)
JOB_NOT_FOUND = ErrorDetail(code="job_not_found", message="Job not found")
JOB_NOT_FINISHED = ErrorDetail(
    code="job_not_finished",
    message=(
        "Only a done, failed or cancelled job can be deleted. "
        "GET /api/jobs/{job_id} shows the job status"
    ),
)
JOB_ALREADY_FINISHED = ErrorDetail(
    code="job_already_finished",
    message=(
        "The job is already done, failed or cancelled, so it cannot be cancelled. "
        "GET /api/jobs/{job_id} shows the job status"
    ),
)
INVALID_JOB_ID = ErrorDetail(code="invalid_job_id", message="job_id must be a version 4 UUID")
CONTENT_TOO_LARGE = ErrorDetail(
    code="content_too_large",
    message="Content Too Large",
)
UNAUTHORIZED = ErrorDetail(
    code="unauthorized",
    message="Invalid or missing API key",
)
DOCUMENT_NOT_FOUND = ErrorDetail(
    code="document_not_found",
    message="Document not found",
)
INVALID_CHECKSUM = ErrorDetail(
    code="invalid_checksum",
    message="checksum must be a 64-character lowercase SHA-256 hex digest",
)
INVALID_ETS_EDIT = ErrorDetail(
    code="invalid_ets_edit",
    message="Invalid ETS field edit",
)
TITLE_TOO_LONG = ErrorDetail(
    code="title_too_long",
    message="Title must be at most 500 characters",
)

STORAGE_UNAVAILABLE = ErrorDetail(
    code="storage_unavailable",
    message="Artifact storage is unavailable",
)
ARTIFACT_INVALID = ErrorDetail(
    code="artifact_invalid",
    message="Stored artifact is missing or invalid",
)
JOB_STATE_UNREADABLE = ErrorDetail(
    code="job_state_unreadable",
    message="Stored job state is unreadable",
)

DATABASE_UNAVAILABLE = ErrorDetail(
    code="database_unavailable",
    message="Database is unavailable",
)

QUEUE_UNAVAILABLE = ErrorDetail(code="queue_unavailable", message="Parse queue is unavailable")

ARTIFACT_NOT_AVAILABLE = ErrorDetail(
    code="artifact_not_available",
    message="The job has no such artifact. GET /api/jobs/{job_id} shows the job status",
)


def http_error(
    status_code: int,
    detail: ErrorDetail,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    return HTTPException(status_code=status_code, detail=detail.model_dump(), headers=headers)


def error_response(*details: ErrorDetail) -> dict[str, object]:
    examples = {
        detail.code: {
            "summary": detail.message,
            "value": ErrorResponse(detail=detail).model_dump(),
        }
        for detail in details
    }
    return {
        "model": ErrorResponse,
        "content": {"application/json": {"examples": examples}},
    }
