import asyncio
import contextlib
import logging
import os
import socket
import tempfile
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, NamedTuple, cast
from uuid import UUID
from weakref import WeakKeyDictionary

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from bioparser.artifact_paths import pdf_path
from bioparser.db import documents as document_queries
from bioparser.db import engine as database
from bioparser.db import job_ets_edits as job_ets_edit_queries
from bioparser.db import jobs as job_queries
from bioparser.db.documents import DocumentRecord
from bioparser.db.engine import DatabaseError
from bioparser.ets.edits import CellEdit, StoredEdit
from bioparser.extract.models import ExtractionArtifact
from bioparser.extractor_names import DEFAULT_EXTRACTOR_NAME
from bioparser.hashing import Sha256Hex, is_sha256_hex, sha256_bytes
from bioparser.jobs import (
    CorruptJobStateError,
    JobState,
    JobStatus,
)
from bioparser.jobs.queue import (
    JobQueueError,
    ParseJobMessage,
)
from bioparser.jobs.queue.dramatiq import DramatiqJobSubmitter
from bioparser.logging_config import error_fields, setup_logging
from bioparser.parser.models import ParserArtifact
from bioparser.parser_names import DEFAULT_PARSER_NAME
from bioparser.storage import (
    ArtifactAlreadyExistsError,
    ArtifactMetadata,
    ArtifactNotFoundError,
    ArtifactStorage,
    CreationInfo,
    FileSystemArtifactStorage,
    StorageError,
    StoragePayloadError,
)

from . import config
from .auth import ApiKeyMiddleware, require_api_key
from .errors import (
    ARTIFACT_INVALID,
    ARTIFACT_NOT_AVAILABLE,
    CONTENT_TOO_LARGE,
    DATABASE_UNAVAILABLE,
    DOCUMENT_NOT_FOUND,
    EMPTY_FILE,
    INVALID_CHECKSUM,
    INVALID_CONTENT_LENGTH,
    INVALID_ETS_EDIT,
    INVALID_JOB_ID,
    INVALID_PDF,
    JOB_ALREADY_FINISHED,
    JOB_NOT_FINISHED,
    JOB_NOT_FOUND,
    JOB_STATE_UNREADABLE,
    MISSING_FILE,
    QUEUE_UNAVAILABLE,
    STORAGE_UNAVAILABLE,
    TITLE_TOO_LONG,
    UNAUTHORIZED,
    UNSUPPORTED_CONTENT_TYPE,
    error_response,
    http_error,
)
from .ets_edits_apply import (
    InvalidEtsEdit,
    normalize_patch_ets_edits,
    raise_http_for_invalid_ets_edit,
    verify_projected_ets_edits_async,
)
from .extraction_artifact import (
    ExtractionArtifactLoadError,
    InvalidExtractionArtifact,
    load_job_extraction_ets_for_done_job,
    raise_http_for_extraction_artifact_error,
    retrieve_job_extraction_artifact_when_available,
)
from .job_responses import (
    cancelled_body,
    cancelled_body_full,
    job_body,
    job_body_full,
    job_ets_rows,
)
from .middleware import SecurityHeadersMiddleware, TypedRequestBodyLimitMiddleware
from .schema import (
    AcceptedJobResponse,
    CancelJobResponse,
    CreateJobRequest,
    DocumentMetadataResponse,
    EtsRowsResponse,
    HealthResponse,
    JobStatusResponse,
    PatchJobEtsEditsRequest,
    PatchJobEtsEditsResponse,
    ReadinessResponse,
    ReadinessUnavailableResponse,
    UpdateDocumentRequest,
    UploadLimitsResponse,
)
from .ui import add_ui_routes
from .uploads import (
    inline_content_disposition,
    max_body_bytes,
    read_upload,
    require_file,
    sanitize_display_name,
    sanitize_title,
    validate_content_length,
    validate_content_type,
    validate_pdf_content,
)

LOGGER = logging.getLogger(__name__)


class LifespanError(RuntimeError):
    """Startup or shutdown failed."""


@contextlib.asynccontextmanager
async def _failure_logged_redacted(phase: str) -> AsyncIterator[None]:
    try:
        yield
    except Exception as exc:
        LOGGER.critical(
            "lifespan failed", exc_info=True, extra={"phase": phase, **error_fields(exc)}
        )
        raise LifespanError(f"{phase} failed: {type(exc).__name__}") from None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    setup_logging()
    parse_queue: DramatiqJobSubmitter | None = None
    try:
        try:
            settings = config.get_api_settings()
        except ValidationError as exc:
            LOGGER.critical(
                "invalid configuration", extra={"invalid_settings": config.invalid_settings(exc)}
            )
            raise
        async with _failure_logged_redacted("startup"):
            setup_logging(settings.log_level)
            if settings.auth_disabled:
                LOGGER.warning("authentication is disabled (BIOPARSER_AUTH_DISABLED=true)")
            elif not settings.api_key or not settings.api_key.get_secret_value():
                LOGGER.critical(
                    "BIOPARSER_API_KEY must be set when BIOPARSER_AUTH_DISABLED is false"
                )
                raise RuntimeError(
                    "BIOPARSER_API_KEY is required when BIOPARSER_AUTH_DISABLED is false"
                )
            redis_url = str(settings.redis_url)
            redis_timeout = settings.redis_timeout_seconds
            await database.open(str(settings.database_url), password=settings.database_password)
            parse_queue = DramatiqJobSubmitter.from_redis(
                redis_url,
                password=settings.redis_password,
                name=settings.parse_queue_name,
                timeout_s=redis_timeout,
            )
            app.state.parse_queue = parse_queue
            app.state.parse_queue_redis_url = redis_url

            app.state.artifact_storage = FileSystemArtifactStorage(
                root_path=settings.artifact_storage_path
            )
            reset_readiness_cache()

        yield
    finally:
        reset_readiness_cache()
        async with _failure_logged_redacted("shutdown"):
            try:
                if parse_queue is not None:
                    await asyncio.to_thread(parse_queue.close)
            finally:
                await database.aclose()


router = APIRouter()


def create_app() -> FastAPI:
    """Build an isolated FastAPI application instance with all API and UI routes."""
    application = FastAPI(lifespan=lifespan)
    application.add_middleware(
        TypedRequestBodyLimitMiddleware,
        max_body_size=max_body_bytes,
    )
    # Added after body limit so a request without the key gets 401 before the body
    # limit, the form parser or a route reads any of its body.
    application.add_middleware(ApiKeyMiddleware)
    # Added last so every HTTP response (including 401 and 413) gets baseline security headers.
    application.add_middleware(SecurityHeadersMiddleware)
    # Register top-level APIRoutes directly on the application rather than wrapping them
    # in an included-router container, so route-inspection checks see every endpoint.
    application.router.routes.extend(router.routes)
    add_ui_routes(application)
    return application


# Uvicorn imports the app before emitting its first log line; install the default JSON
# handler without reading required production settings at import time.
setup_logging()


async def _validated_upload(request: Request, file: UploadFile | None) -> tuple[UploadFile, bytes]:
    validate_content_length(request.headers.get("content-length"))
    file = require_file(file)
    validate_content_type(file)
    content = await read_upload(file)
    validate_pdf_content(content)
    return file, content


class StoredPdf(NamedTuple):
    checksum: Sha256Hex
    display_name: str | None
    size_bytes: int
    path: str
    created: bool = False


async def _cleanup_orphaned_pdf(storage: ArtifactStorage, stored: StoredPdf) -> None:
    """Remove a newly written PDF artifact after a DB error only if Postgres confirms no row exists."""
    if not stored.created:
        return
    delete_fn = getattr(storage, "delete", None)
    if delete_fn is None:
        return
    try:
        async with database.transaction() as connection:
            existing = await document_queries.get(connection, stored.checksum)
    except DatabaseError as exc:
        # Cannot verify whether a concurrent upload committed this content-addressed PDF;
        # keep the blob rather than risking data loss.
        LOGGER.warning(
            "skipping orphan PDF cleanup while database is unreachable",
            extra={"document_id": stored.checksum, **error_fields(exc)},
        )
        return
    if existing is not None:
        return
    try:
        await delete_fn(stored.path)
    except Exception as exc:  # noqa: BLE001 — cleanup must not mask the DB 503 error
        LOGGER.warning(
            "failed to remove orphaned PDF artifact after DB error",
            extra={"document_id": stored.checksum, **error_fields(exc)},
        )


async def _ensure_pdf_present(
    storage: ArtifactStorage,
    stored: StoredPdf,
    pdf_bytes: bytes,
) -> None:
    """Re-store a content-addressed PDF if another failing upload removed it before we inserted."""
    if stored.created or await storage.exists(stored.path):
        return
    metadata = ArtifactMetadata(
        artifact_path=stored.path,
        media_type="application/pdf",
        creation_info=CreationInfo(created_by="api-upload"),
        size_bytes=stored.size_bytes,
        checksum=stored.checksum,
    )
    try:
        if isinstance(storage, FileSystemArtifactStorage):
            await storage.store(pdf_bytes, metadata, verify_checksum=False)
        else:
            await storage.store(pdf_bytes, metadata)
    except ArtifactAlreadyExistsError:
        pass
    except StorageError as exc:
        LOGGER.error(
            "artifact restore failed",
            extra={"document_id": stored.checksum, **error_fields(exc)},
        )
        raise http_error(503, STORAGE_UNAVAILABLE) from exc


async def _store_pdf(
    storage: ArtifactStorage,
    file: UploadFile,
    pdf_bytes: bytes,
    log_fields: dict[str, str] | None = None,
) -> StoredPdf:
    """Store one PDF under its checksum. An artifact that is already there is kept.

    Hashing runs off the event loop. hashlib releases the GIL, so a thread keeps a file
    of up to max_upload_bytes from blocking other requests.
    """
    checksum = await asyncio.to_thread(sha256_bytes, pdf_bytes)
    path = pdf_path(checksum)
    display_name = sanitize_display_name(file.filename)
    metadata = ArtifactMetadata(
        artifact_path=path,
        media_type="application/pdf",
        creation_info=CreationInfo(created_by="api-upload"),
        size_bytes=len(pdf_bytes),
        checksum=checksum,
    )
    created = False
    try:
        if isinstance(storage, FileSystemArtifactStorage):
            await storage.store(pdf_bytes, metadata, verify_checksum=False)
        else:
            await storage.store(pdf_bytes, metadata)
        created = True
    except ArtifactAlreadyExistsError:
        pass
    except StorageError as exc:
        LOGGER.error(
            "artifact store failed",
            extra={"document_id": checksum, **(log_fields or {}), **error_fields(exc)},
        )
        raise http_error(503, STORAGE_UNAVAILABLE) from exc
    return StoredPdf(
        checksum=checksum,
        display_name=display_name,
        size_bytes=len(pdf_bytes),
        path=path,
        created=created,
    )


async def _insert_document(
    connection: AsyncConnection, stored: StoredPdf, title: str | None = None
) -> tuple[DocumentRecord, bool]:
    """Insert the document for a stored PDF, or return the row that checksum already has."""
    return await document_queries.create(
        connection,
        checksum=stored.checksum,
        display_name=stored.display_name,
        size_bytes=stored.size_bytes,
        title=title,
    )


async def _enqueue_or_mark_failed(request: Request, job_id: UUID, fields: dict[str, str]) -> None:
    """Enqueue the job id. A failed enqueue marks that queued row failed, then returns 503."""
    try:
        await request.app.state.parse_queue.submit(ParseJobMessage(job_id=job_id))
    except JobQueueError as exc:
        LOGGER.error("parse job enqueue failed", extra=fields | error_fields(exc))
        try:
            async with database.transaction() as connection:
                outcome = await job_queries.mark_failed(
                    connection,
                    job_id,
                    "internal_error",
                    from_statuses=("queued",),
                )
        except DatabaseError as mark_error:
            LOGGER.error(
                "queued job remains after the enqueue failed",
                extra=fields | error_fields(mark_error),
            )
        else:
            if outcome != "recorded":
                LOGGER.error("queued job remains after the enqueue failed", extra=fields)
        raise http_error(503, QUEUE_UNAVAILABLE) from exc


def _parse_job_id(job_id: str) -> UUID:
    try:
        parsed_job_id = UUID(job_id)
    except ValueError as exc:
        raise http_error(422, INVALID_JOB_ID) from exc
    if parsed_job_id.version != 4:
        raise http_error(422, INVALID_JOB_ID)
    return parsed_job_id


def _validate_checksum(checksum: str) -> Sha256Hex:
    cleaned = checksum.strip().lower()
    if not is_sha256_hex(cleaned):
        raise http_error(422, INVALID_CHECKSUM)
    return cleaned


def _document_response(doc: DocumentRecord) -> DocumentMetadataResponse:
    return DocumentMetadataResponse(
        checksum=doc.checksum,
        display_name=doc.display_name,
        upload_time=doc.created_at,
        size_bytes=doc.size_bytes,
        title=doc.title,
    )


async def _read_job(request: Request, job_id: UUID) -> tuple[JobState, str | None, str | None]:
    """The stored job joined to its document name, or the route's 404, 500 or 503."""
    try:
        async with database.transaction() as connection:
            rows = await job_queries.list_jobs(connection, job_id=job_id)
    except CorruptJobStateError as exc:
        LOGGER.error("job state unreadable", extra={"job_id": str(job_id), **error_fields(exc)})
        raise http_error(500, JOB_STATE_UNREADABLE) from exc
    except DatabaseError as exc:
        LOGGER.warning("job state read failed", extra={"job_id": str(job_id), **error_fields(exc)})
        raise http_error(503, DATABASE_UNAVAILABLE) from exc
    if not rows:
        raise http_error(404, JOB_NOT_FOUND)
    return rows[0]


# The artifact routes are for the BioParser UI, not part of the core job flow.
_INTERNAL = "internal"
_INTERNAL_NOTE = (
    "For the BioParser UI. The body is the artifact as stored; its shape follows its "
    "`schema_version` and can change."
)
# A job's parser and extraction artifacts never change: each path holds the checksum of the
# input and the producer's version, workers store them write-once, and the job keeps the same ref.
_IMMUTABLE = "private, max-age=31536000, immutable"


def _artifact_responses(model: type[BaseModel], description: str) -> dict[int | str, Any]:
    return {
        200: {"model": model, "description": description, "content": {"application/json": {}}},
        401: error_response(UNAUTHORIZED),
        404: error_response(JOB_NOT_FOUND),
        409: error_response(ARTIFACT_NOT_AVAILABLE),
        422: error_response(INVALID_JOB_ID),
        500: error_response(JOB_STATE_UNREADABLE, ARTIFACT_INVALID),
        503: error_response(DATABASE_UNAVAILABLE, STORAGE_UNAVAILABLE),
    }


async def _stored_artifact(request: Request, job: JobState, ref: str | None, kind: str) -> Response:
    """The artifact at ``ref`` as stored, or 409 when the job has none yet.

    The bytes are loaded through async storage and not parsed: the worker validated them
    before it recorded the ref, and a parser artifact can be several MB.
    """
    if ref is None:
        raise http_error(409, ARTIFACT_NOT_AVAILABLE)
    fields = {"job_id": str(job.job_id), "artifact": kind}
    try:
        payload: bytes = await request.app.state.artifact_storage.retrieve(ref)
    except (ArtifactNotFoundError, StoragePayloadError) as exc:
        LOGGER.error("job artifact missing or invalid", extra=fields | error_fields(exc))
        raise http_error(500, ARTIFACT_INVALID) from exc
    except StorageError as exc:
        LOGGER.warning("job artifact read failed", extra=fields | error_fields(exc))
        raise http_error(503, STORAGE_UNAVAILABLE) from exc
    return Response(
        content=payload, media_type="application/json", headers={"Cache-Control": _IMMUTABLE}
    )


@router.post(
    "/api/extractions",
    status_code=202,
    dependencies=[Depends(require_api_key)],
    response_model=AcceptedJobResponse,
    responses={
        400: error_response(MISSING_FILE, EMPTY_FILE, INVALID_PDF, INVALID_CONTENT_LENGTH),
        401: error_response(UNAUTHORIZED),
        413: error_response(CONTENT_TOO_LARGE),
        415: error_response(UNSUPPORTED_CONTENT_TYPE),
        422: error_response(TITLE_TOO_LONG),
        500: error_response(JOB_STATE_UNREADABLE),
        503: error_response(STORAGE_UNAVAILABLE, DATABASE_UNAVAILABLE, QUEUE_UNAVAILABLE),
    },
)
async def upload_document_and_submit_job(
    request: Request,
    file: UploadFile | None = None,
    title: Annotated[str | None, Form()] = None,
) -> AcceptedJobResponse:
    """Store the PDF and queue a job.

    The document row and the job row are inserted in one transaction. A checksum
    that already has a document keeps that row, except that a non-empty title
    replaces the stored title. The request does not parse or extract.
    """
    title = sanitize_title(title)
    file, pdf_bytes = await _validated_upload(request, file)
    job_id = uuid.uuid4()
    stored = await _store_pdf(
        request.app.state.artifact_storage,
        file,
        pdf_bytes,
        {"job_id": str(job_id)},
    )
    fields = {"job_id": str(job_id), "document_id": stored.checksum}

    # JobState needs an aware value before persistence. `create` omits this placeholder
    # from the insert and returns the database-generated creation time instead.
    job_state = JobState(
        job_id=job_id,
        status="queued",
        parser=DEFAULT_PARSER_NAME,
        extractor=DEFAULT_EXTRACTOR_NAME,
        document_checksum=stored.checksum,
        created_at=datetime.now(UTC),
    )
    # Commit both rows before calling Redis, so a queue round trip does not hold a
    # pooled connection. A failed enqueue marks that job failed afterwards.
    try:
        async with database.transaction() as connection:
            _doc, is_new = await _insert_document(connection, stored, title=title)
            if is_new and not stored.created:
                await _ensure_pdf_present(request.app.state.artifact_storage, stored, pdf_bytes)
            job_state = await job_queries.create(connection, job_state)
    except DatabaseError as exc:
        await _cleanup_orphaned_pdf(request.app.state.artifact_storage, stored)
        LOGGER.error("extraction insert failed", extra=fields | error_fields(exc))
        raise http_error(503, DATABASE_UNAVAILABLE) from exc
    await _enqueue_or_mark_failed(request, job_id, fields)
    return AcceptedJobResponse(job_id=job_state.job_id, status="queued")


@router.post(
    "/api/documents",
    status_code=201,
    dependencies=[Depends(require_api_key)],
    response_model=DocumentMetadataResponse,
    responses={
        200: {
            "model": DocumentMetadataResponse,
            "description": "Document was already stored",
        },
        201: {
            "model": DocumentMetadataResponse,
            "description": "Document stored successfully",
        },
        400: error_response(MISSING_FILE, EMPTY_FILE, INVALID_PDF, INVALID_CONTENT_LENGTH),
        401: error_response(UNAUTHORIZED),
        413: error_response(CONTENT_TOO_LARGE),
        415: error_response(UNSUPPORTED_CONTENT_TYPE),
        422: error_response(TITLE_TOO_LONG),
        503: error_response(STORAGE_UNAVAILABLE, DATABASE_UNAVAILABLE),
    },
)
async def upload_document(
    request: Request,
    response: Response,
    file: UploadFile | None = None,
    title: Annotated[str | None, Form()] = None,
) -> DocumentMetadataResponse:
    title = sanitize_title(title)
    file, pdf_bytes = await _validated_upload(request, file)
    stored = await _store_pdf(request.app.state.artifact_storage, file, pdf_bytes)

    try:
        async with database.transaction() as connection:
            doc, is_new = await _insert_document(connection, stored, title=title)
            if is_new and not stored.created:
                await _ensure_pdf_present(request.app.state.artifact_storage, stored, pdf_bytes)
    except DatabaseError as exc:
        await _cleanup_orphaned_pdf(request.app.state.artifact_storage, stored)
        LOGGER.error(
            "document insert failed",
            extra={"document_id": stored.checksum, **error_fields(exc)},
        )
        raise http_error(503, DATABASE_UNAVAILABLE) from exc

    response.status_code = 201 if is_new else 200
    return _document_response(doc)


_DEFAULT_LIST_LIMIT = 200
_MAX_LIST_LIMIT = 500


@router.get(
    "/api/documents",
    dependencies=[Depends(require_api_key)],
    response_model=list[DocumentMetadataResponse],
    responses={
        401: error_response(UNAUTHORIZED),
        503: error_response(DATABASE_UNAVAILABLE),
    },
)
async def list_documents(
    request: Request,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=_MAX_LIST_LIMIT)] = _DEFAULT_LIST_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[DocumentMetadataResponse]:
    try:
        async with database.transaction() as connection:
            total = await document_queries.count_documents(connection)
            docs = await document_queries.list_documents(connection, limit=limit, offset=offset)
    except DatabaseError as exc:
        LOGGER.error("list documents failed", extra=error_fields(exc))
        raise http_error(503, DATABASE_UNAVAILABLE) from exc
    response.headers["X-Total-Count"] = str(total)
    return [_document_response(doc) for doc in docs]


@router.get(
    "/api/documents/{checksum}",
    dependencies=[Depends(require_api_key)],
    response_model=DocumentMetadataResponse,
    responses={
        401: error_response(UNAUTHORIZED),
        404: error_response(DOCUMENT_NOT_FOUND),
        422: error_response(INVALID_CHECKSUM),
        503: error_response(DATABASE_UNAVAILABLE),
    },
)
async def get_document(request: Request, checksum: str) -> DocumentMetadataResponse:
    valid_checksum = _validate_checksum(checksum)
    try:
        async with database.transaction() as connection:
            doc = await document_queries.get(connection, valid_checksum)
    except DatabaseError as exc:
        LOGGER.error(
            "document query failed",
            extra={"document_id": valid_checksum, **error_fields(exc)},
        )
        raise http_error(503, DATABASE_UNAVAILABLE) from exc
    if doc is None:
        raise http_error(404, DOCUMENT_NOT_FOUND)
    return _document_response(doc)


@router.patch(
    "/api/documents/{checksum}",
    dependencies=[Depends(require_api_key)],
    response_model=DocumentMetadataResponse,
    responses={
        401: error_response(UNAUTHORIZED),
        404: error_response(DOCUMENT_NOT_FOUND),
        422: error_response(INVALID_CHECKSUM, TITLE_TOO_LONG),
        503: error_response(DATABASE_UNAVAILABLE),
    },
)
async def update_document(checksum: str, body: UpdateDocumentRequest) -> DocumentMetadataResponse:
    """Set or clear a PDF's title for every job of that document."""
    valid_checksum = _validate_checksum(checksum)
    title = sanitize_title(body.title)
    try:
        async with database.transaction() as connection:
            doc = await document_queries.update_title(connection, valid_checksum, title)
    except DatabaseError as exc:
        LOGGER.error(
            "document update failed",
            extra={"document_id": valid_checksum, **error_fields(exc)},
        )
        raise http_error(503, DATABASE_UNAVAILABLE) from exc
    if doc is None:
        raise http_error(404, DOCUMENT_NOT_FOUND)
    return _document_response(doc)


@router.get(
    "/api/upload-limits",
    dependencies=[Depends(require_api_key)],
    response_model=UploadLimitsResponse,
    responses={401: error_response(UNAUTHORIZED)},
)
def upload_limits() -> UploadLimitsResponse:
    return UploadLimitsResponse(max_upload_bytes=config.get_api_settings().max_upload_bytes)


@router.get(
    "/api/documents/{checksum}/file",
    dependencies=[Depends(require_api_key)],
    response_class=Response,
    responses={
        200: {
            "description": "The stored PDF file",
            "content": {"application/pdf": {}},
        },
        401: error_response(UNAUTHORIZED),
        404: error_response(DOCUMENT_NOT_FOUND),
        422: error_response(INVALID_CHECKSUM),
        500: error_response(ARTIFACT_INVALID),
        503: error_response(DATABASE_UNAVAILABLE, STORAGE_UNAVAILABLE),
    },
)
async def get_document_file(request: Request, checksum: str) -> Response:
    valid_checksum = _validate_checksum(checksum)
    try:
        async with database.transaction() as connection:
            doc = await document_queries.get(connection, valid_checksum)
    except DatabaseError as exc:
        LOGGER.error(
            "document query failed",
            extra={"document_id": valid_checksum, **error_fields(exc)},
        )
        raise http_error(503, DATABASE_UNAVAILABLE) from exc
    if doc is None:
        raise http_error(404, DOCUMENT_NOT_FOUND)

    doc_path = pdf_path(valid_checksum)
    filename = sanitize_display_name(doc.display_name) or f"{valid_checksum}.pdf"
    headers = {
        "Content-Disposition": inline_content_disposition(filename),
        # Isolate untrusted uploaded PDFs in a null-origin sandbox so no browser
        # PDF viewer script or content-type quirk can reach same-origin storage/API keys.
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "Cache-Control": _IMMUTABLE,
    }
    storage = request.app.state.artifact_storage
    try:
        if isinstance(storage, FileSystemArtifactStorage):
            blob_path, blob_stat = await storage.resolve_blob_path(doc_path)
            return FileResponse(
                path=blob_path,
                media_type="application/pdf",
                headers=headers,
                stat_result=blob_stat,
            )
        content: bytes = await storage.retrieve(doc_path)
    except ArtifactNotFoundError as exc:
        raise http_error(404, DOCUMENT_NOT_FOUND) from exc
    except StoragePayloadError as exc:
        LOGGER.error(
            "document payload corrupt",
            extra={"document_id": valid_checksum, **error_fields(exc)},
        )
        raise http_error(500, ARTIFACT_INVALID) from exc
    except StorageError as exc:
        LOGGER.error(
            "document retrieve failed",
            extra={"document_id": valid_checksum, **error_fields(exc)},
        )
        raise http_error(503, STORAGE_UNAVAILABLE) from exc

    return Response(
        content=content,
        media_type="application/pdf",
        headers=headers,
    )


@router.post(
    "/api/documents/{checksum}/jobs",
    status_code=202,
    dependencies=[Depends(require_api_key)],
    response_model=AcceptedJobResponse,
    responses={
        401: error_response(UNAUTHORIZED),
        404: error_response(DOCUMENT_NOT_FOUND),
        422: error_response(INVALID_CHECKSUM),
        500: error_response(JOB_STATE_UNREADABLE),
        503: error_response(DATABASE_UNAVAILABLE, QUEUE_UNAVAILABLE),
    },
)
async def submit_document_job(
    request: Request,
    checksum: str,
    payload: CreateJobRequest | None = None,
) -> AcceptedJobResponse:
    if payload is None:
        payload = CreateJobRequest()
    valid_checksum = _validate_checksum(checksum)

    job_id = uuid.uuid4()
    # JobState needs an aware value before persistence. `create` omits this placeholder
    # from the insert and returns the database-generated creation time instead.
    job_state = JobState(
        job_id=job_id,
        status="queued",
        parser=payload.parser,
        extractor=payload.extractor,
        document_checksum=valid_checksum,
        created_at=datetime.now(UTC),
    )
    fields = {"job_id": str(job_id), "document_id": valid_checksum}

    try:
        async with database.transaction() as connection:
            doc = await document_queries.get(connection, valid_checksum)
            if doc is None:
                raise http_error(404, DOCUMENT_NOT_FOUND)
            job_state = await job_queries.create(connection, job_state)
    except DatabaseError as exc:
        LOGGER.error("job state create failed", extra=fields | error_fields(exc))
        raise http_error(503, DATABASE_UNAVAILABLE) from exc

    await _enqueue_or_mark_failed(request, job_id, fields)
    return AcceptedJobResponse(job_id=job_state.job_id, status="queued")


@router.get(
    "/api/documents/{checksum}/jobs",
    dependencies=[Depends(require_api_key)],
    response_model=list[JobStatusResponse],
    responses={
        401: error_response(UNAUTHORIZED),
        404: error_response(DOCUMENT_NOT_FOUND),
        422: error_response(INVALID_CHECKSUM),
        500: error_response(JOB_STATE_UNREADABLE),
        503: error_response(DATABASE_UNAVAILABLE),
    },
)
async def list_document_jobs(
    request: Request,
    checksum: str,
    detail: Literal["ets", "full"] = "ets",
    limit: Annotated[int, Query(ge=1, le=_MAX_LIST_LIMIT)] = _DEFAULT_LIST_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[JobStatusResponse]:
    valid_checksum = _validate_checksum(checksum)
    try:
        async with database.transaction() as connection:
            jobs = await job_queries.list_jobs_for_document(
                connection, valid_checksum, limit=limit, offset=offset
            )
    except CorruptJobStateError as exc:
        LOGGER.error(
            "corrupt job state in document jobs",
            extra={"document_id": valid_checksum, **error_fields(exc)},
        )
        raise http_error(500, JOB_STATE_UNREADABLE) from exc
    except DatabaseError as exc:
        LOGGER.warning(
            "job store read failed",
            extra={"document_id": valid_checksum, **error_fields(exc)},
        )
        raise http_error(503, DATABASE_UNAVAILABLE) from exc
    if jobs is None:
        raise http_error(404, DOCUMENT_NOT_FOUND)

    if detail == "full":
        return [job_body_full(state, name, title) for state, name, title in jobs]
    return [job_body(state) for state, _name, _title in jobs]


@router.get(
    "/api/jobs",
    dependencies=[Depends(require_api_key)],
    response_model=list[JobStatusResponse],
    responses={
        401: error_response(UNAUTHORIZED),
        500: error_response(JOB_STATE_UNREADABLE),
        503: error_response(DATABASE_UNAVAILABLE),
    },
)
async def list_jobs(
    request: Request,
    response: Response,
    status: JobStatus | None = None,
    parser: str | None = None,
    detail: Literal["ets", "full"] = "ets",
    limit: Annotated[int, Query(ge=1, le=_MAX_LIST_LIMIT)] = _DEFAULT_LIST_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[JobStatusResponse]:
    try:
        async with database.transaction() as connection:
            total = await job_queries.count_jobs(connection, status=status, parser=parser)
            jobs = await job_queries.list_jobs(
                connection,
                status=status,
                parser=parser,
                limit=limit,
                offset=offset,
            )
    except CorruptJobStateError as exc:
        LOGGER.error("corrupt job state in list jobs", extra=error_fields(exc))
        raise http_error(500, JOB_STATE_UNREADABLE) from exc
    except DatabaseError as exc:
        LOGGER.warning("job store list failed", extra=error_fields(exc))
        raise http_error(503, DATABASE_UNAVAILABLE) from exc

    response.headers["X-Total-Count"] = str(total)
    if detail == "full":
        return [job_body_full(state, name, title) for state, name, title in jobs]
    return [job_body(state) for state, _name, _title in jobs]


@router.get(
    "/api/jobs/{job_id}",
    dependencies=[Depends(require_api_key)],
    responses={
        401: error_response(UNAUTHORIZED),
        404: error_response(JOB_NOT_FOUND),
        422: error_response(INVALID_JOB_ID),
        500: error_response(JOB_STATE_UNREADABLE),
        503: error_response(DATABASE_UNAVAILABLE),
    },
)
async def job_status(
    request: Request,
    job_id: str,
    detail: Literal["ets", "full"] = "ets",
) -> JobStatusResponse:
    """The job.

    `queued`, `parsing`, `parsed`, `extracting`, and `done` are `job_id`, `status`,
    `waiting_for`, and `waiting_since`. `waiting_for` is `parser` or `extractor` while
    the stage's service cannot take the job, and `waiting_since` is when that wait began.
    Both are null otherwise. `failed` is `job_id`, `status`, `error`, and
    `failed_stage`, the status the job had when it failed. `cancelled` is `job_id`,
    `status`, and `cancelled_stage`, the status the job had when it was cancelled. The
    ETS rows are `GET /api/jobs/{job_id}/ets`. This route does not read the extraction
    artifact.

    `?detail=full` adds the stored record: `created_at`, `display_name`, `title`, `parser`,
    `extractor`, `document_checksum`, and the stage times `parsing_started_at`,
    `parsed_at`, `extracting_started_at`, and `finished_at`.
    """
    state, display_name, title = await _read_job(request, _parse_job_id(job_id))
    if detail == "full":
        return job_body_full(state, display_name, title)
    return job_body(state)


@router.delete(
    "/api/jobs/{job_id}",
    status_code=204,
    dependencies=[Depends(require_api_key)],
    response_class=Response,
    responses={
        204: {"description": "The job was deleted"},
        401: error_response(UNAUTHORIZED),
        404: error_response(JOB_NOT_FOUND),
        409: error_response(JOB_NOT_FINISHED),
        422: error_response(INVALID_JOB_ID),
        503: error_response(DATABASE_UNAVAILABLE),
    },
)
async def delete_job(request: Request, job_id: str) -> Response:
    """Delete a `done`, `failed` or `cancelled` job.

    The job leaves the job lists and its reads are `404`. It is a soft delete: the
    row is marked deleted and stays in the database. The document, its PDF and the
    parser and extraction artifacts stay too, since other jobs of the same PDF can
    share them. A job in any other status is still running and is `409`.
    """
    parsed_job_id = _parse_job_id(job_id)
    fields = {"job_id": str(parsed_job_id)}
    try:
        async with database.transaction() as connection:
            outcome = await job_queries.delete_finished(connection, parsed_job_id)
    except DatabaseError as exc:
        LOGGER.warning("job delete failed", extra=fields | error_fields(exc))
        raise http_error(503, DATABASE_UNAVAILABLE) from exc
    if outcome == "missing":
        raise http_error(404, JOB_NOT_FOUND)
    if outcome == "not_finished":
        raise http_error(409, JOB_NOT_FINISHED)
    return Response(status_code=204)


@router.post(
    "/api/jobs/{job_id}/cancel",
    dependencies=[Depends(require_api_key)],
    response_model=CancelJobResponse,
    responses={
        401: error_response(UNAUTHORIZED),
        404: error_response(JOB_NOT_FOUND),
        409: error_response(JOB_ALREADY_FINISHED),
        422: error_response(INVALID_JOB_ID),
        500: error_response(JOB_STATE_UNREADABLE),
        503: error_response(DATABASE_UNAVAILABLE),
    },
)
async def cancel_job(
    request: Request,
    job_id: str,
    detail: Literal["ets", "full"] = "ets",
) -> CancelJobResponse:
    """Cancel a job that is `queued`, `parsing`, `parsed` or `extracting`.

    The job becomes `cancelled`, a final status. The body is the job as
    `GET /api/jobs/{job_id}` returns it: `job_id`, `status`, and `cancelled_stage`, the
    status the job had when it was cancelled. The stored record does not change apart
    from `finished_at`, so a client can apply these fields to the job it already has.
    `?detail=full` adds the stored record, as on the reads. The check and the write are one statement, so a job
    that finishes at the same moment keeps its result and the cancel is `409`. Work
    that is already running is not stopped: its result is not recorded. A parser
    artifact stored before or after the cancel stays and can be reused.
    """
    parsed_job_id = _parse_job_id(job_id)
    fields = {"job_id": str(parsed_job_id)}
    try:
        async with database.transaction() as connection:
            outcome = await job_queries.cancel_unfinished(connection, parsed_job_id)
            if outcome == "missing":
                raise http_error(404, JOB_NOT_FOUND)
            if outcome == "finished":
                raise http_error(409, JOB_ALREADY_FINISHED)
            rows = await job_queries.list_jobs(connection, job_id=parsed_job_id)
    except CorruptJobStateError as exc:
        LOGGER.error("corrupt job state", extra=fields | error_fields(exc))
        raise http_error(500, JOB_STATE_UNREADABLE) from exc
    except DatabaseError as exc:
        LOGGER.warning("job cancel failed", extra=fields | error_fields(exc))
        raise http_error(503, DATABASE_UNAVAILABLE) from exc
    if not rows:
        raise http_error(404, JOB_NOT_FOUND)
    LOGGER.info("job cancelled", extra=fields)
    state, display_name, title = rows[0]
    if detail == "full":
        return cancelled_body_full(state, display_name, title)
    return cancelled_body(state)


@router.get(
    "/api/jobs/{job_id}/ets",
    dependencies=[Depends(require_api_key)],
    response_model=EtsRowsResponse,
    responses={
        401: error_response(UNAUTHORIZED),
        404: error_response(JOB_NOT_FOUND),
        409: error_response(ARTIFACT_NOT_AVAILABLE),
        422: error_response(INVALID_JOB_ID),
        500: error_response(JOB_STATE_UNREADABLE, ARTIFACT_INVALID),
        503: error_response(DATABASE_UNAVAILABLE, STORAGE_UNAVAILABLE),
    },
)
async def job_ets(
    request: Request,
    response: Response,
    job_id: str,
    source: Annotated[
        bool,
        Query(
            description="When true, return rows straight from extraction without curator overrides.",
        ),
    ] = False,
) -> EtsRowsResponse:
    """The ETS rows for a done job, in observation order.

    A job that is not done has no rows yet.
    """
    parsed_job_id = _parse_job_id(job_id)
    state, _display_name, _title = await _read_job(request, parsed_job_id)
    if state.status != "done":
        raise http_error(409, ARTIFACT_NOT_AVAILABLE)
    response.headers["Cache-Control"] = "no-store"
    if source:
        edits: list[StoredEdit] = []
    else:
        try:
            async with database.transaction() as connection:
                edits = await job_ets_edit_queries.list_for_job(connection, parsed_job_id)
        except DatabaseError as exc:
            LOGGER.warning(
                "job ets edits query failed",
                extra={"job_id": str(parsed_job_id), **error_fields(exc)},
            )
            raise http_error(503, DATABASE_UNAVAILABLE) from exc
    return await job_ets_rows(request, state, edits)


@router.patch(
    "/api/jobs/{job_id}/ets/edits",
    dependencies=[Depends(require_api_key)],
    response_model=PatchJobEtsEditsResponse,
    responses={
        401: error_response(UNAUTHORIZED),
        404: error_response(JOB_NOT_FOUND),
        409: error_response(ARTIFACT_NOT_AVAILABLE),
        422: error_response(INVALID_JOB_ID, INVALID_ETS_EDIT),
        500: error_response(ARTIFACT_INVALID),
        503: error_response(DATABASE_UNAVAILABLE, STORAGE_UNAVAILABLE),
    },
)
async def patch_job_ets_edits(
    request: Request, job_id: str, body: PatchJobEtsEditsRequest
) -> PatchJobEtsEditsResponse:
    """Persist curator overrides on ETS cells for a done job."""
    parsed_job_id = _parse_job_id(job_id)
    state, _display_name, _title = await _read_job(request, parsed_job_id)
    if state.status != "done":
        raise http_error(409, ARTIFACT_NOT_AVAILABLE)
    storage = cast(ArtifactStorage, request.app.state.artifact_storage)
    patch_edits = [
        CellEdit(
            observation_index=op.observation_index,
            column=op.column,
            value=op.value,
        )
        for op in body.edits
    ]

    try:
        loaded = await load_job_extraction_ets_for_done_job(
            storage, state.extract_result_ref, parsed_job_id
        )
        # Perform CPU-bound sanitization and validation outside the DB transaction.
        batch = await normalize_patch_ets_edits(loaded, patch_edits)
        touched_indices = {edit.observation_index for edit in batch}
        async with database.transaction() as connection:
            locked = await job_queries.lock_for_update(connection, parsed_job_id)
            if not locked:
                raise http_error(404, JOB_NOT_FOUND)
            existing = await job_ets_edit_queries.list_for_job(
                connection, parsed_job_id, observation_indices=touched_indices
            )
            await verify_projected_ets_edits_async(loaded, existing, batch)
            await job_ets_edit_queries.apply_edits(connection, parsed_job_id, batch)
    except (ExtractionArtifactLoadError, InvalidExtractionArtifact) as exc:
        raise_http_for_extraction_artifact_error(exc)
    except DatabaseError as exc:
        LOGGER.warning(
            "job ets edits update failed",
            extra={"job_id": str(parsed_job_id), **error_fields(exc)},
        )
        raise http_error(503, DATABASE_UNAVAILABLE) from exc
    except InvalidEtsEdit as exc:
        raise_http_for_invalid_ets_edit(exc)

    return PatchJobEtsEditsResponse(applied=len(batch))


@router.get(
    "/api/jobs/{job_id}/artifacts/parser",
    dependencies=[Depends(require_api_key)],
    tags=[_INTERNAL],
    description=_INTERNAL_NOTE,
    response_class=Response,
    responses=_artifact_responses(
        ParserArtifact, "The job's parser artifact: blocks, text and bounding boxes"
    ),
)
async def job_parser_artifact(request: Request, job_id: str) -> Response:
    """The parser artifact of a job, from `parsed` on (also for a job that failed later)."""
    job, _display_name, _title = await _read_job(request, _parse_job_id(job_id))
    return await _stored_artifact(request, job, job.parse_result_ref, "parser")


@router.get(
    "/api/jobs/{job_id}/artifacts/extraction",
    dependencies=[Depends(require_api_key)],
    tags=[_INTERNAL],
    description=_INTERNAL_NOTE,
    response_class=Response,
    responses=_artifact_responses(
        ExtractionArtifact, "The job's extraction artifact: observations and their evidence"
    ),
)
async def job_extraction_artifact(request: Request, job_id: str) -> Response:
    """The extraction artifact of a `done` job."""
    job, _display_name, _title = await _read_job(request, _parse_job_id(job_id))
    storage = cast(ArtifactStorage, request.app.state.artifact_storage)
    try:
        payload = await retrieve_job_extraction_artifact_when_available(
            storage, job.extract_result_ref, job.job_id
        )
    except ExtractionArtifactLoadError as exc:
        raise_http_for_extraction_artifact_error(exc)
    return Response(
        content=payload,
        media_type="application/json",
        headers={"Cache-Control": _IMMUTABLE},
    )


@router.get("/health")
def health() -> HealthResponse:
    return HealthResponse(status="ok")


async def _check_tcp(host: str | None, port: int, timeout: float) -> bool:
    """True when a TCP connection to host and port succeeds.

    The caller passes host and port, never the URL, so the password does not
    reach this function. The wait bounds the response. A hung DNS lookup still
    keeps its thread until DNS answers.
    """

    def _connect() -> bool:
        if not host:
            return False
        try:
            socket.create_connection((host, port), timeout=timeout).close()
        except OSError:
            return False
        return True

    try:
        return await asyncio.wait_for(asyncio.to_thread(_connect), timeout=timeout)
    except TimeoutError:
        return False


async def _check_postgres(timeout: float) -> bool:
    try:
        async with asyncio.timeout(timeout):
            async with database.transaction() as connection:
                await connection.execute(text("SELECT 1"))
        return True
    except (DatabaseError, TimeoutError):
        return False


async def _check_storage(path: str, timeout: float) -> bool:
    def _attempt_storage_write() -> bool:
        try:
            if not os.path.isdir(path):
                return False
            with tempfile.NamedTemporaryFile(dir=path, delete=True) as tmp:
                tmp.write(b"readiness")
                tmp.flush()
            return True
        except OSError:
            return False

    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_attempt_storage_write),
            timeout=timeout,
        )
    except TimeoutError:
        return False


class _ReadinessCacheEntry(NamedTuple):
    key: tuple[str, str, str, float]
    expires_at: float
    unavailable: tuple[str, ...]


_READINESS_CACHE: _ReadinessCacheEntry | None = None
_READINESS_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()


def reset_readiness_cache() -> None:
    """Clear the cached /ready result (used on lifespan transitions and in tests)."""
    global _READINESS_CACHE
    _READINESS_CACHE = None


def _readiness_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _READINESS_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _READINESS_LOCKS[loop] = lock
    return lock


async def _check_redis(settings: config.ApiSettings, timeout: float) -> bool:
    parse_queue = getattr(app.state, "parse_queue", None)
    configured_url = getattr(app.state, "parse_queue_redis_url", None)
    if isinstance(parse_queue, DramatiqJobSubmitter) and configured_url == str(settings.redis_url):
        return await parse_queue.ping(timeout)
    redis_url = settings.redis_url
    return await _check_tcp(redis_url.host, redis_url.port or 6379, timeout)


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={
        503: {
            "model": ReadinessUnavailableResponse,
            "description": "One or more dependencies are unavailable or misconfigured",
        }
    },
)
async def readiness() -> ReadinessResponse:
    global _READINESS_CACHE

    try:
        settings = config.get_api_settings()
    except ValidationError as exc:
        raise HTTPException(
            status_code=503,
            detail={"status": "not ready", "unavailable": ["config"]},
        ) from exc

    timeout = settings.dependency_check_timeout_seconds
    ttl = settings.readiness_cache_ttl_seconds
    cache_key = (
        str(settings.redis_url),
        str(settings.database_url),
        settings.artifact_storage_path,
        timeout,
    )

    now = time.monotonic()
    cached = _READINESS_CACHE
    if ttl > 0 and cached is not None and cached.key == cache_key and now < cached.expires_at:
        unavailable = list(cached.unavailable)
    else:
        async with _readiness_lock():
            now = time.monotonic()
            cached = _READINESS_CACHE
            if (
                ttl > 0
                and cached is not None
                and cached.key == cache_key
                and now < cached.expires_at
            ):
                unavailable = list(cached.unavailable)
            else:
                results = await asyncio.gather(
                    _check_redis(settings, timeout),
                    _check_postgres(timeout),
                    _check_storage(settings.artifact_storage_path, timeout),
                )
                unavailable = [
                    name
                    for name, ready in zip(("redis", "postgres", "storage"), results, strict=True)
                    if not ready
                ]
                if ttl > 0:
                    _READINESS_CACHE = _ReadinessCacheEntry(
                        key=cache_key,
                        expires_at=time.monotonic() + ttl,
                        unavailable=tuple(unavailable),
                    )

    if unavailable:
        raise HTTPException(
            status_code=503,
            detail={"status": "not ready", "unavailable": unavailable},
        )

    return ReadinessResponse(status="ready")


app = create_app()
