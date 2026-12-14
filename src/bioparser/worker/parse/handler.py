"""Parse-only consumer for parse-job messages."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from uuid import UUID

from pydantic import SecretStr, ValidationError

from bioparser.artifact_paths import ArtifactPathError, parse_result_path, pdf_path
from bioparser.db import engine as database
from bioparser.db import jobs as job_queries
from bioparser.hashing import sha256_bytes
from bioparser.jobs import CorruptJobStateError, JobState, JobStatus
from bioparser.jobs.queue import JobDeferred, ParseJobMessage, is_shutdown_cancellation
from bioparser.logging_config import error_fields
from bioparser.parser import (
    ParserArtifact,
    ParserBackendUnavailableError,
    ParserTimeoutError,
    PdfParser,
    UnsupportedDocumentError,
)
from bioparser.parser.pdf_bytes import parse_pdf_bytes
from bioparser.storage import ArtifactNotFoundError, ArtifactStorage

from ..json_artifact import _retrieve_or_none, store_json_artifact
from ..stage import PermanentJobFailure, StageJobHandler

LOGGER = logging.getLogger(__name__)

_PARSE_STAGE: frozenset[JobStatus] = frozenset(("queued", "parsing"))


class ParseJobHandler(StageJobHandler[ParseJobMessage]):
    """Fetch a PDF, parse it, store the artifact, and advance job state."""

    def __init__(
        self,
        *,
        database_url: str,
        database_password: SecretStr | None = None,
        storage: ArtifactStorage,
        parser_factory: Callable[[str], PdfParser],
        max_claims: int,
        enqueue_extraction: Callable[[UUID], Awaitable[None]] | None = None,
        before_claim: Callable[[JobState], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(
            database_url=database_url,
            database_password=database_password,
            owned=_PARSE_STAGE,
            claim_status="parsing",
            max_claims=max_claims,
            waiting_for="parser",
            before_claim=before_claim,
        )
        self._storage = storage
        self._parser_factory = parser_factory
        self._enqueue_extraction = enqueue_extraction

    async def handle(self, message: ParseJobMessage) -> None:
        """After the delivery, send the extract message when the job is `parsed`.

        A failed send fails this delivery, so the queue tries it again. A failed
        read does not replace the delivery's own error.
        """
        try:
            await super().handle(message)
        except JobDeferred:
            raise
        except asyncio.CancelledError:
            if not is_shutdown_cancellation():
                await self._wake_without_hiding_the_delivery_error(message.job_id)
            raise
        except BaseException:
            await self._wake_without_hiding_the_delivery_error(message.job_id)
            raise
        else:
            await self._wake_extractor_if_parsed(message.job_id)

    async def run(self, state: JobState) -> None:
        artifact_path = await self._ensure_parser_artifact(state)
        async with database.transaction() as connection:
            wrote = await job_queries.record_parsed(connection, state.job_id, artifact_path)
        if not wrote:
            LOGGER.info(
                "another delivery moved the job on while it was parsing. Not recording 'parsed'"
            )

    async def on_failed(self, message: ParseJobMessage, exc: BaseException) -> None:
        # The last delivery already failed. A job left at `parsed` cannot be
        # marked failed, so this is the last chance to send the extract wake-up.
        try:
            await self._wake_extractor_if_parsed(message.job_id)
        finally:
            await super().on_failed(message, exc)

    async def _wake_without_hiding_the_delivery_error(self, job_id: UUID) -> None:
        try:
            await self._wake_extractor_if_parsed(job_id)
        except Exception as exc:  # noqa: BLE001 - the wake must not replace the delivery's error
            LOGGER.error(
                f"extract message was not sent ({type(exc).__name__}). The delivery's error stands"
            )

    async def _wake_extractor_if_parsed(self, job_id: UUID) -> None:
        if self._enqueue_extraction is None:
            return
        if await self._job_is_parsed(job_id):
            await self._enqueue_extraction(job_id)

    async def _job_is_parsed(self, job_id: UUID) -> bool:
        async with database.transaction() as connection:
            try:
                state = await job_queries.get(connection, job_id)
            except CorruptJobStateError:
                return False
        return state is not None and state.status == "parsed"

    async def _ensure_parser_artifact(self, state: JobState) -> str:
        """Return the artifact path for the parsed PDF, creating it if needed."""
        parser = self._build_parser(state.parser)
        input_path = pdf_path(state.document_checksum)
        artifact_path = _parse_result_path(state.document_checksum, parser, state)
        stored = await _retrieve_or_none(self._storage, artifact_path)
        if stored is not None and await asyncio.to_thread(_is_parser_artifact, stored):
            # Verify the source PDF still exists (O(1) stat) without reading/hashing
            # up to 20 MiB on a cache hit.
            if not await self._storage.exists(input_path):
                LOGGER.error("input PDF is not in artifact storage")
                raise PermanentJobFailure("internal_error")
            return artifact_path
        if stored is not None:
            # Storage cannot replace an artifact, so an invalid one is permanent.
            LOGGER.error("stored parser artifact is invalid and cannot be replaced")
            raise PermanentJobFailure("internal_error")
        pdf = await self._retrieve_pdf(input_path)
        checksum = await asyncio.to_thread(sha256_bytes, pdf)
        if checksum != state.document_checksum:
            artifact_path = _parse_result_path(checksum, parser, state)
            stored = await _retrieve_or_none(self._storage, artifact_path)
            if stored is not None and await asyncio.to_thread(_is_parser_artifact, stored):
                return artifact_path
            if stored is not None:
                LOGGER.error("stored parser artifact is invalid and cannot be replaced")
                raise PermanentJobFailure("internal_error")
        artifact = await self._parse(state.parser, parser, pdf)
        payload = await asyncio.to_thread(lambda: artifact.model_dump_json().encode())
        return await store_json_artifact(
            self._storage,
            schema_version=artifact.schema_version,
            payload=payload,
            artifact_path=artifact_path,
            created_by="parser-worker",
            is_valid=_is_parser_artifact,
            kind="parser artifact",
        )

    async def _retrieve_pdf(self, path: str) -> bytes:
        try:
            return await self._storage.retrieve(path)
        except ArtifactNotFoundError as exc:
            LOGGER.error("input PDF is not in artifact storage")
            raise PermanentJobFailure("internal_error") from exc

    def _build_parser(self, parser_name: str) -> PdfParser:
        try:
            return self._parser_factory(parser_name)
        except ParserBackendUnavailableError as exc:
            LOGGER.error(
                "parser backend cannot run",
                extra={"parser": parser_name, **error_fields(exc)},
            )
            raise PermanentJobFailure("parse_failed") from exc

    async def _parse(self, parser_name: str, parser: PdfParser, pdf: bytes) -> ParserArtifact:
        """Parse the input PDF. Known failures become `PermanentJobFailure`."""
        try:
            return await parse_pdf_bytes(parser, pdf)
        except ParserBackendUnavailableError as exc:
            LOGGER.error(
                "parser backend cannot run",
                extra={"parser": parser_name, **error_fields(exc)},
            )
            raise PermanentJobFailure("parse_failed") from exc
        except ParserTimeoutError as exc:
            # The parser's own limit. The queue's cancellation is handled by the stage.
            LOGGER.error(f"parser {parser_name!r} timed out: {type(exc).__name__}")
            raise PermanentJobFailure("timeout") from exc
        except UnsupportedDocumentError as exc:
            LOGGER.error(f"parser {parser_name!r} could not read the PDF: {type(exc).__name__}")
            raise PermanentJobFailure("invalid_pdf") from exc


def _parse_result_path(checksum: str, parser: PdfParser, state: JobState) -> str:
    """The conventional path for this PDF's parser artifact, from the PDF's checksum.

    Each parser backend defines its own path segments from the job state (typically backend
    name, version, and any configuration or job-scoped segments).
    """
    try:
        segments = parser.artifact_path_segments(state)
        return parse_result_path(checksum, segments)
    except (ArtifactPathError, KeyError) as exc:
        LOGGER.error("parser cannot form an artifact path", extra=error_fields(exc))
        raise PermanentJobFailure("internal_error") from exc


def _is_parser_artifact(payload: bytes) -> bool:
    try:
        ParserArtifact.model_validate_json(payload)
    except ValidationError:
        return False
    return True
