"""Fake network hops"""

import asyncio
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
from pydantic import BaseModel, SecretStr

from bioparser.db import documents as document_queries
from bioparser.db import engine as database
from bioparser.db import jobs as job_queries
from bioparser.db.documents import DocumentRecord
from bioparser.ets.edits import CellEdit, StoredEdit
from bioparser.jobs import ALLOWED_TRANSITIONS, JobState, JobStatus
from bioparser.jobs.queue import JobQueueError, JobSubmitter, ParseJobMessage
from bioparser.parser.models import (
    PARSER_ARTIFACT_SCHEMA_VERSION,
    BlockKind,
    BlockRole,
    ContentBlock,
    Page,
    ParserArtifact,
    ParserInfo,
    TextContent,
)
from bioparser.services.vllm import CompletionSample
from bioparser.storage import (
    ArtifactAlreadyExistsError,
    ArtifactMetadata,
    ArtifactNotFoundError,
    StorageError,
    StoredArtifact,
)

# What httpx2.MockTransport calls for every request a client sends
type Handler = Callable[[httpx2.Request], httpx2.Response]

STUB_TEXT = "Adult body mass averaged 12.5 g in the sampled population."
# The quotation holds the taxon, the value and the unit once each, so the default extractor
# locates all of them. Use it with stub_parser_artifact(LOCATABLE_TEXT).
LOCATABLE_TEXT = "Mus musculus: adult body mass 12.5 g."
LOCATABLE_OBSERVATION: dict[str, Any] = {
    "taxon": "Mus musculus",
    "trait_name": "body mass",
    "value": "12.5",
    "unit": "g",
    "evidence_block_id": "stub-p1-b0000",
    "quotation": "Mus musculus: adult body mass 12.5 g",
}


def stub_parser_artifact(text: str = STUB_TEXT) -> ParserArtifact:
    """A parser artifact with one page and one text block holding ``text``."""
    block = ContentBlock(
        block_id="stub-p1-b0000",
        order=0,
        kind=BlockKind.TEXT,
        role=BlockRole.BODY,
        content=TextContent(text=text),
    )
    return ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="0" * 64,
        parser=ParserInfo(name="mineru", version="8", configuration={"tier": "standard"}),
        pages=[Page(page_number=1, width=595.0, height=842.0, blocks=[block])],
    )


class StubParser:
    """A parser backend: returns ``artifact`` or raises ``error``. Records the PDF of each call."""

    def __init__(
        self,
        artifact: ParserArtifact | None = None,
        *,
        error: Exception | None = None,
        delay_s: float = 0.0,
        segments: list[str] | Callable[[JobState], list[str]] | None = None,
    ) -> None:
        self.artifact = artifact if artifact is not None else stub_parser_artifact()
        self.error = error
        self.delay_s = delay_s
        self._segments = segments
        self.pdfs: list[bytes] = []

    def artifact_path_segments(self, job: JobState) -> list[str]:
        if callable(self._segments):
            return self._segments(job)
        if self._segments is not None:
            return list(self._segments)
        return [self.artifact.parser.name, self.artifact.parser.version]

    async def parse(self, path: Path) -> ParserArtifact:
        self.pdfs.append(path.read_bytes())
        await asyncio.sleep(self.delay_s)  # stands in for minutes of real parsing
        if self.error is not None:
            raise self.error
        return self.artifact


class StubVLLMService:
    """HTTP hop to vLLM"""

    def __init__(
        self,
        observations: list[dict[str, Any]] | None = None,
        reply: str | None = None,
        *,
        max_model_len: int = 32_768,
        p_no: float = 0.0,
    ) -> None:
        self.observations = observations
        self.reply = reply
        self.max_model_len = max_model_len
        self.p_no = p_no
        self.prompts: list[str] = []
        self.system_prompts: list[str] = []
        self.up = True

    async def ping(self) -> bool:
        return self.up

    async def get_max_model_len(self) -> int:
        return self.max_model_len

    async def tokenize_chat(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        enable_thinking: bool = False,
    ) -> list[int]:
        del enable_thinking
        self.prompts.append(prompt)
        self.system_prompts.append(system_prompt or "")
        return [1] * max(1, (len(prompt) + len(system_prompt or "")) // 4)

    async def tokenize_text(self, text: str) -> list[int]:
        return [2] * max(1, len(text) // 4 + 1)

    async def first_token_probability(
        self,
        prompt_tokens: Sequence[int],
        token: str,
        *,
        timeout: float | None = None,
    ) -> float:
        del prompt_tokens, token, timeout
        return self.p_no

    def _completion_suffix(self) -> str:
        if self.observations is not None:
            lines: list[str] = []
            for obs in self.observations:
                parts = [
                    f"taxon={obs['taxon']}" if obs.get("taxon") else "",
                    f"trait={obs['trait_name']}" if obs.get("trait_name") else "",
                    f"unit={obs['unit']}" if obs.get("unit") else "",
                    f"value={obs['value']}" if obs.get("value") else "",
                ]
                joined = "\t".join(p for p in parts if p)
                if joined:
                    lines.append(f"ref=Study, 2026\t{joined}")
            full = "\n".join(lines) + ("\n" if lines else "")
            return full.removeprefix("ref")
        if self.reply is not None:
            return self.reply
        return "=Study, 2026\ttaxon=Mus musculus\ttrait=body mass\tunit=g\tvalue=12.5\n"

    async def sample_completions(
        self,
        prompt_tokens: Sequence[int],
        *,
        n: int = 1,
        temperature: float = 0.0,
        max_tokens: int = 20_000,
        seed: int = 0,
        min_p: float = 0.0,
        top_p: float = 1.0,
        timeout: float | None = None,
    ) -> list[CompletionSample]:
        del prompt_tokens, temperature, max_tokens, seed, min_p, top_p, timeout
        suffix = self._completion_suffix()
        return [CompletionSample(text=suffix, truncated=False) for _ in range(n)]

    async def fit_prefix(
        self,
        parts: list[str],
        *,
        system_prompt: str | None = None,
        separator: str = "\n\n",
        max_tokens: int | None = None,
        enable_thinking: bool = False,
    ) -> int:
        return len(parts)

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        enable_thinking: bool = False,
        timeout: float | None = None,
    ) -> str:
        del temperature, max_tokens, enable_thinking, timeout
        self.prompts.append(prompt)
        self.system_prompts.append(system_prompt or "")
        if self.reply is not None:
            return self.reply
        return (
            "verbatimScientificName: Mus musculus\n"
            "verbatimTraitName: adults\n"
            "verbatimTraitValue: 12.5\n"
            "verbatimTraitUnit: kg\n"
        )

    async def generate_model(
        self,
        prompt: str,
        response_model: type[BaseModel],
        *,
        system_prompt: str,
        max_tokens: int | None = None,
    ) -> BaseModel:
        self.prompts.append(prompt)
        self.system_prompts.append(system_prompt)

        if self.observations is not None:
            observations = (
                [
                    {k: v for k, v in item.items() if k != "evidence_block_id"}
                    for item in self.observations
                ]
                if "evidence_block_id" not in response_model.model_fields
                else self.observations
            )
            payload: dict[str, Any] = {"observations": observations}
        elif "evidence_block_id" not in response_model.model_fields:
            payload = {
                "observations": [
                    {
                        "taxon": "Mus musculus",  # kotihiiri
                        "trait_name": "body mass",
                        "value": "12.5",
                        "unit": "g",
                        "quotation": "12.5 g",
                    }
                ]
            }
        else:
            match = re.search(r"\[([^\]]+)\]", prompt)
            ident = match.group(1) if match else "unknown"
            payload = {
                "observations": [
                    {
                        "taxon": "Mus musculus",  # kotihiiri
                        "trait_name": "body mass",
                        "value": "12.5",
                        "unit": "g",
                        "evidence_block_id": ident,
                        "quotation": "12.5 g",
                    }
                ]
            }
        return response_model.model_validate(payload)

    async def aclose(self) -> None:
        return None


class MemoryStorage:
    """In-memory artifacts for the parse and extract handler tests.

    `payloads` can already hold files the handler reads. A later `store` of the
    same path raises, the same way the filesystem store does.
    """

    def __init__(self, payloads: Mapping[str, bytes] | None = None) -> None:
        self.payloads: dict[str, bytes] = dict(payloads or {})
        self.metadata: dict[str, ArtifactMetadata] = {}
        self.stores = 0

    async def store(self, content: bytes, metadata: ArtifactMetadata) -> str:
        if metadata.artifact_path in self.payloads:
            raise ArtifactAlreadyExistsError(metadata.artifact_path)
        self.payloads[metadata.artifact_path] = content
        self.metadata[metadata.artifact_path] = metadata
        self.stores += 1
        return metadata.artifact_path

    async def retrieve(self, artifact_path: str) -> bytes:
        try:
            return self.payloads[artifact_path]
        except KeyError as exc:
            raise ArtifactNotFoundError(artifact_path) from exc

    async def delete(self, artifact_path: str) -> None:
        self.payloads.pop(artifact_path, None)
        self.metadata.pop(artifact_path, None)

    async def exists(self, artifact_path: str) -> bool:
        return artifact_path in self.payloads

    async def retrieve_metadata(self, artifact_path: str) -> ArtifactMetadata:
        return self.metadata[artifact_path]

    async def retrieve_artifact(self, artifact_path: str) -> StoredArtifact:
        raise NotImplementedError


class StubArtifactStorage:
    def __init__(self, events: list[str]) -> None:
        self.artifacts: dict[str, tuple[bytes, ArtifactMetadata]] = {}
        self.events = events
        self.store_error: StorageError | None = None
        self.retrieve_error: StorageError | None = None

    async def store(
        self,
        content: bytes,
        metadata: ArtifactMetadata,
        *,
        overwrite: bool = False,
    ) -> str:
        self.events.append("artifact.store")
        if self.store_error is not None:
            raise self.store_error
        if metadata.size_bytes is None:
            metadata = metadata.model_copy(update={"size_bytes": len(content)})
        if metadata.checksum is None:
            from bioparser.hashing import sha256_bytes

            metadata = metadata.model_copy(update={"checksum": sha256_bytes(content)})
        self.artifacts[metadata.artifact_path] = (content, metadata)
        return metadata.artifact_path

    async def retrieve(self, artifact_path: str) -> bytes:
        self.events.append("artifact.retrieve")
        if self.retrieve_error is not None:
            raise self.retrieve_error
        try:
            return self.artifacts[artifact_path][0]
        except KeyError as exc:
            raise ArtifactNotFoundError(f"Artifact not found: {artifact_path}") from exc

    def retrieve_metadata(self, artifact_path: str) -> ArtifactMetadata:
        self.events.append("artifact.retrieve_metadata")
        if self.retrieve_error is not None:
            raise self.retrieve_error
        try:
            return self.artifacts[artifact_path][1]
        except KeyError as exc:
            raise ArtifactNotFoundError(f"Artifact not found: {artifact_path}") from exc

    def retrieve_artifact(self, artifact_path: str) -> StoredArtifact:
        self.events.append("artifact.retrieve_artifact")
        if self.retrieve_error is not None:
            raise self.retrieve_error
        try:
            content, meta = self.artifacts[artifact_path]
            return StoredArtifact(content=content, metadata=meta)
        except KeyError as exc:
            raise ArtifactNotFoundError(f"Artifact not found: {artifact_path}") from exc

    async def delete(self, artifact_path: str) -> None:
        self.events.append("artifact.delete")
        self.artifacts.pop(artifact_path, None)

    async def exists(self, artifact_path: str) -> bool:
        self.events.append("artifact.exists")
        return artifact_path in self.artifacts


_jobs: list["StubJobs"] = []


# A claim and a failure end a recorded wait, as in bioparser.db.jobs.
_NOT_WAITING: dict[str, object] = {"waiting_for": None, "waiting_since": None}


class StubJobs:
    """One in-memory jobs and documents table for the API tests and both worker handler tests."""

    def __init__(self, state: JobState | None = None, *, events: list[str] | None = None) -> None:
        _jobs.append(self)
        self.states: dict[str, JobState] = {}
        if state is not None:
            self.states[str(state.job_id)] = state
        self.documents: dict[str, DocumentRecord] = {}
        self.events = events if events is not None else []
        self.create_error: Exception | None = None
        self.get_error: Exception | None = None
        self.claim_error: Exception | None = None
        self.doc_create_error: Exception | None = None
        self.doc_get_error: Exception | None = None
        self.delete_error: Exception | None = None
        self.waiting_error: Exception | None = None
        self.clear_waiting_error: Exception | None = None
        self.cancel_error: Exception | None = None
        # (job_id, observation_index, column) -> stored override value
        self.ets_edits: dict[tuple[str, int, str], str] = {}
        # The database's now() for a recorded wait.
        self.now = datetime(2026, 11, 21, 8, 49, tzinfo=UTC)

    @property
    def state(self) -> JobState | None:
        if not self.states:
            return None
        return next(iter(self.states.values()))

    async def create(self, connection: object, state: JobState) -> JobState:
        self.events.append("job_state.create")
        if self.create_error is not None:
            raise self.create_error
        self.states[str(state.job_id)] = state
        return state

    async def get(self, connection: object, job_id: object) -> JobState | None:
        if self.get_error is not None:
            raise self.get_error
        self.events.append("job_state.get")
        return self.states.get(str(job_id))

    def _name(self, state: JobState) -> str | None:
        document = self.documents.get(state.document_checksum)
        if document is None:
            return None
        return document.display_name

    def _title(self, state: JobState) -> str | None:
        document = self.documents.get(state.document_checksum)
        return document.title if document is not None else None

    async def claim(
        self,
        connection: object,
        job_id: object,
        *,
        status: JobStatus,
        from_statuses: Collection[str],
        max_claims: int,
    ) -> str:
        if self.claim_error is not None:
            raise self.claim_error
        state = self.states.get(str(job_id))
        if state is None:
            return "missing"
        if state.status not in from_statuses:
            return "skipped"
        if state.claims(status) >= max_claims:
            if "failed" not in ALLOWED_TRANSITIONS[state.status]:
                return "skipped"
            self.states[str(job_id)] = state.with_changes(
                status="failed",
                error_code="retries_exhausted",
                failed_stage=state.status,
                finished_at=self.now,
                **_NOT_WAITING,
            )
            return "exhausted"
        # Like the database, a claim restarts its stage's time.
        if status == "parsing":
            claimed = state.with_changes(
                status=status,
                parsing_claims=state.parsing_claims + 1,
                parsing_started_at=self.now,
                **_NOT_WAITING,
            )
        else:
            claimed = state.with_changes(
                status=status,
                extracting_claims=state.extracting_claims + 1,
                extracting_started_at=self.now,
                **_NOT_WAITING,
            )
        self.states[str(job_id)] = claimed
        return "claimed"

    async def release_claim(
        self,
        connection: object,
        job_id: object,
        *,
        status: JobStatus,
    ) -> bool:
        self.events.append("job_state.release_claim")
        state = self.states.get(str(job_id))
        if state is None or state.status != status:
            return False
        if status == "parsing":
            if state.parsing_claims <= 0:
                return False
            self.states[str(job_id)] = state.with_changes(parsing_claims=state.parsing_claims - 1)
            return True
        if state.extracting_claims <= 0:
            return False
        self.states[str(job_id)] = state.with_changes(extracting_claims=state.extracting_claims - 1)
        return True

    async def record_waiting(
        self,
        connection: object,
        job_id: object,
        waiting_for: str,
        *,
        from_statuses: Collection[str],
    ) -> bool:
        self.events.append("job_state.record_waiting")
        if self.waiting_error is not None:
            raise self.waiting_error
        state = self.states.get(str(job_id))
        if state is None or state.status not in from_statuses:
            return False
        if state.waiting_for == waiting_for and state.waiting_since is not None:
            return False
        self.states[str(job_id)] = state.with_changes(
            waiting_for=waiting_for, waiting_since=state.waiting_since or self.now
        )
        return True

    async def clear_waiting(
        self,
        connection: object,
        job_id: object,
        *,
        from_statuses: Collection[str],
    ) -> bool:
        self.events.append("job_state.clear_waiting")
        if self.clear_waiting_error is not None:
            raise self.clear_waiting_error
        state = self.states.get(str(job_id))
        if state is None or state.status not in from_statuses or state.waiting_for is None:
            return False
        self.states[str(job_id)] = state.with_changes(**_NOT_WAITING)
        return True

    async def record_parsed(self, connection: object, job_id: object, artifact_path: str) -> bool:
        state = self.states.get(str(job_id))
        if state is None or state.status != "parsing":
            return False
        self.states[str(job_id)] = state.with_changes(
            status="parsed", parse_result_ref=artifact_path, parsed_at=self.now
        )
        return True

    async def record_done(self, connection: object, job_id: object, artifact_path: str) -> bool:
        state = self.states.get(str(job_id))
        if state is None or state.status != "extracting":
            return False
        self.states[str(job_id)] = state.with_changes(
            status="done", extract_result_ref=artifact_path, finished_at=self.now
        )
        return True

    async def mark_failed(
        self,
        connection: object,
        job_id: object,
        code: str,
        *,
        from_statuses: Collection[str],
    ) -> str:
        self.events.append("job_state.mark_failed")
        state = self.states.get(str(job_id))
        if state is None:
            return "missing"
        if state.status not in from_statuses:
            return "skipped"
        if "failed" not in ALLOWED_TRANSITIONS[state.status]:
            return "not_allowed"
        self.states[str(job_id)] = state.with_changes(
            status="failed",
            error_code=code,
            failed_stage=state.status,
            finished_at=self.now,
            **_NOT_WAITING,
        )
        return "recorded"

    async def cancel_unfinished(self, connection: object, job_id: object) -> str:
        self.events.append("job_state.cancel")
        if self.cancel_error is not None:
            raise self.cancel_error
        state = self.states.get(str(job_id))
        if state is None:
            return "missing"
        if "cancelled" not in ALLOWED_TRANSITIONS[state.status]:
            return "finished"
        self.states[str(job_id)] = state.with_changes(
            status="cancelled", cancelled_stage=state.status, finished_at=self.now, **_NOT_WAITING
        )
        return "cancelled"

    async def delete_finished(self, connection: object, job_id: object) -> str:
        self.events.append("job_state.delete")
        if self.delete_error is not None:
            raise self.delete_error
        state = self.states.get(str(job_id))
        if state is None:
            return "missing"
        if state.status not in ("done", "failed", "cancelled"):
            return "not_finished"
        del self.states[str(job_id)]
        return "deleted"

    async def lock_for_update(self, connection: object, job_id: object) -> bool:
        self.events.append("job_state.lock_for_update")
        if self.get_error is not None:
            raise self.get_error
        return str(job_id) in self.states

    async def list_jobs(
        self,
        connection: object,
        *,
        job_id: object = None,
        status: JobStatus | None = None,
        parser: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[tuple[JobState, str | None, str | None]]:
        self.events.append("job_state.list")
        if self.get_error is not None:
            raise self.get_error
        if self.doc_get_error is not None:
            raise self.doc_get_error
        jobs = list(self.states.values())
        if job_id is not None:
            jobs = [j for j in jobs if str(j.job_id) == str(job_id)]
        if status is not None:
            jobs = [j for j in jobs if j.status == status]
        if parser is not None:
            jobs = [j for j in jobs if j.parser == parser]
        if offset > 0:
            jobs = jobs[offset:]
        if limit is not None:
            jobs = jobs[:limit]
        return [(job, self._name(job), self._title(job)) for job in jobs]

    async def count_jobs(
        self,
        connection: object,
        *,
        status: JobStatus | None = None,
        parser: str | None = None,
    ) -> int:
        if self.get_error is not None:
            raise self.get_error
        if self.doc_get_error is not None:
            raise self.doc_get_error
        jobs = list(self.states.values())
        if status is not None:
            jobs = [j for j in jobs if j.status == status]
        if parser is not None:
            jobs = [j for j in jobs if j.parser == parser]
        return len(jobs)

    async def list_jobs_for_document(
        self,
        connection: object,
        checksum: str,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[tuple[JobState, str | None, str | None]] | None:
        self.events.append("job_state.list_for_document")
        if self.get_error is not None:
            raise self.get_error
        if checksum not in self.documents:
            return None
        jobs = [job for job in self.states.values() if job.document_checksum == checksum]
        if offset > 0:
            jobs = jobs[offset:]
        if limit is not None:
            jobs = jobs[:limit]
        return [(job, self._name(job), self._title(job)) for job in jobs]

    async def get_document(self, connection: object, checksum: str) -> DocumentRecord | None:
        self.events.append("document.get")
        if self.doc_get_error is not None:
            raise self.doc_get_error
        return self.documents.get(checksum)

    async def create_document(
        self,
        connection: object,
        *,
        checksum: str,
        display_name: str | None,
        size_bytes: int,
        title: str | None = None,
    ) -> tuple[DocumentRecord, bool]:
        self.events.append("document.create")
        if self.doc_create_error is not None:
            raise self.doc_create_error
        if checksum in self.documents:
            if title:
                self.documents[checksum] = self.documents[checksum].model_copy(
                    update={"title": title}
                )
            return self.documents[checksum], False
        record = DocumentRecord(
            checksum=checksum,
            display_name=display_name,
            title=title,
            size_bytes=size_bytes,
            created_at=datetime.now(UTC),
        )
        self.documents[checksum] = record
        return record, True

    async def count_documents(self, connection: object) -> int:
        if self.doc_get_error is not None:
            raise self.doc_get_error
        return len(self.documents)

    async def list_documents(
        self,
        connection: object,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[DocumentRecord]:
        self.events.append("document.list")
        if self.doc_get_error is not None:
            raise self.doc_get_error
        docs = list(self.documents.values())
        docs.sort(key=lambda d: d.created_at, reverse=True)
        if offset > 0:
            docs = docs[offset:]
        if limit is not None:
            docs = docs[:limit]
        return docs

    async def list_job_ets_edits(
        self,
        connection: object,
        job_id: object,
        *,
        observation_indices: Collection[int] | None = None,
    ) -> list[StoredEdit]:
        self.events.append("job_ets_edits.list")
        job_key = str(job_id)
        allowed = set(observation_indices) if observation_indices is not None else None
        edits = [
            StoredEdit(observation_index=index, column=column, value=value)
            for (stored_job, index, column), value in self.ets_edits.items()
            if stored_job == job_key and (allowed is None or index in allowed)
        ]
        edits.sort(key=lambda edit: (edit.observation_index, edit.column))
        return edits

    async def apply_job_ets_edits(
        self, connection: object, job_id: object, edits: list[CellEdit]
    ) -> None:
        from bioparser.ets.edits import storage_column_name

        self.events.append("job_ets_edits.apply")
        job_key = str(job_id)
        for edit in edits:
            column = storage_column_name(edit.column)
            key = (job_key, edit.observation_index, column)
            if edit.value is None:
                self.ets_edits.pop(key, None)
            else:
                self.ets_edits[key] = edit.value


def bind_jobs(monkeypatch: Any) -> None:
    """Point job queries and the pool at the jobs table most recently constructed."""
    tables = _jobs

    async def get(connection: object, job_id: object) -> JobState | None:
        return await tables[-1].get(connection, job_id)

    async def create(connection: object, state: JobState) -> JobState:
        return await tables[-1].create(connection, state)

    async def claim(
        connection: object,
        job_id: object,
        *,
        status: JobStatus,
        from_statuses: Collection[str],
        max_claims: int,
    ) -> str:
        return await tables[-1].claim(
            connection,
            job_id,
            status=status,
            from_statuses=from_statuses,
            max_claims=max_claims,
        )

    async def record_waiting(
        connection: object,
        job_id: object,
        waiting_for: str,
        *,
        from_statuses: Collection[str],
    ) -> bool:
        return await tables[-1].record_waiting(
            connection, job_id, waiting_for, from_statuses=from_statuses
        )

    async def release_claim(
        connection: object,
        job_id: object,
        *,
        status: JobStatus,
    ) -> bool:
        return await tables[-1].release_claim(connection, job_id, status=status)

    async def clear_waiting(
        connection: object,
        job_id: object,
        *,
        from_statuses: Collection[str],
    ) -> bool:
        return await tables[-1].clear_waiting(connection, job_id, from_statuses=from_statuses)

    async def record_parsed(connection: object, job_id: object, artifact_path: str) -> bool:
        return await tables[-1].record_parsed(connection, job_id, artifact_path)

    async def record_done(connection: object, job_id: object, artifact_path: str) -> bool:
        return await tables[-1].record_done(connection, job_id, artifact_path)

    async def mark_failed(
        connection: object,
        job_id: object,
        code: str,
        *,
        from_statuses: Collection[str],
    ) -> str:
        return await tables[-1].mark_failed(connection, job_id, code, from_statuses=from_statuses)

    async def delete_finished(connection: object, job_id: object) -> str:
        return await tables[-1].delete_finished(connection, job_id)

    async def cancel_unfinished(connection: object, job_id: object) -> str:
        return await tables[-1].cancel_unfinished(connection, job_id)

    async def lock_for_update(connection: object, job_id: object) -> bool:
        return await tables[-1].lock_for_update(connection, job_id)

    async def list_jobs(
        connection: object,
        *,
        job_id: object = None,
        status: JobStatus | None = None,
        parser: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[tuple[JobState, str | None, str | None]]:
        return await tables[-1].list_jobs(
            connection, job_id=job_id, status=status, parser=parser, limit=limit, offset=offset
        )

    async def count_jobs(
        connection: object,
        *,
        status: JobStatus | None = None,
        parser: str | None = None,
    ) -> int:
        return await tables[-1].count_jobs(connection, status=status, parser=parser)

    async def list_jobs_for_document(
        connection: object,
        checksum: str,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[tuple[JobState, str | None, str | None]] | None:
        return await tables[-1].list_jobs_for_document(
            connection, checksum, limit=limit, offset=offset
        )

    async def get_document(connection: object, checksum: str) -> DocumentRecord | None:
        return await tables[-1].get_document(connection, checksum)

    async def create_document(
        connection: object,
        *,
        checksum: str,
        display_name: str | None,
        size_bytes: int,
        title: str | None = None,
    ) -> tuple[DocumentRecord, bool]:
        return await tables[-1].create_document(
            connection,
            checksum=checksum,
            display_name=display_name,
            size_bytes=size_bytes,
            title=title,
        )

    async def count_documents(connection: object) -> int:
        return await tables[-1].count_documents(connection)

    async def list_documents(
        connection: object,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[DocumentRecord]:
        return await tables[-1].list_documents(connection, limit=limit, offset=offset)

    async def update_document_title(
        connection: object, checksum: str, title: str | None
    ) -> DocumentRecord | None:
        jobs = tables[-1]
        jobs.events.append("document.update_title")
        if jobs.doc_create_error is not None:
            raise jobs.doc_create_error
        doc = jobs.documents.get(checksum)
        if doc is None:
            return None
        updated = doc.model_copy(update={"title": title})
        jobs.documents[checksum] = updated
        return updated

    async def open_pool(url: str, *, password: SecretStr | None = None) -> None:
        return None

    async def close_pool() -> None:
        return None

    @asynccontextmanager
    async def _transaction():  # type: ignore[no-untyped-def]
        jobs = tables[-1]
        saved_states = dict(jobs.states)
        saved_documents = dict(jobs.documents)
        try:
            yield object()
        except BaseException:
            jobs.states.clear()
            jobs.states.update(saved_states)
            jobs.documents.clear()
            jobs.documents.update(saved_documents)
            raise

    monkeypatch.setattr(job_queries, "get", get)
    monkeypatch.setattr(job_queries, "create", create)
    monkeypatch.setattr(job_queries, "claim", claim)
    monkeypatch.setattr(job_queries, "release_claim", release_claim)
    monkeypatch.setattr(job_queries, "record_waiting", record_waiting)
    monkeypatch.setattr(job_queries, "clear_waiting", clear_waiting)
    monkeypatch.setattr(job_queries, "record_parsed", record_parsed)
    monkeypatch.setattr(job_queries, "record_done", record_done)
    monkeypatch.setattr(job_queries, "mark_failed", mark_failed)
    monkeypatch.setattr(job_queries, "delete_finished", delete_finished)
    monkeypatch.setattr(job_queries, "cancel_unfinished", cancel_unfinished)
    monkeypatch.setattr(job_queries, "lock_for_update", lock_for_update)
    monkeypatch.setattr(job_queries, "list_jobs", list_jobs)
    monkeypatch.setattr(job_queries, "count_jobs", count_jobs)
    monkeypatch.setattr(job_queries, "list_jobs_for_document", list_jobs_for_document)
    monkeypatch.setattr(document_queries, "get", get_document)
    monkeypatch.setattr(document_queries, "create", create_document)
    monkeypatch.setattr(document_queries, "list_documents", list_documents)
    monkeypatch.setattr(document_queries, "count_documents", count_documents)
    monkeypatch.setattr(document_queries, "update_title", update_document_title)

    async def list_job_ets_edits(
        connection: object,
        job_id: object,
        *,
        observation_indices: Collection[int] | None = None,
    ) -> list[StoredEdit]:
        return await tables[-1].list_job_ets_edits(
            connection, job_id, observation_indices=observation_indices
        )

    async def apply_job_ets_edits(
        connection: object, job_id: object, edits: list[CellEdit]
    ) -> None:
        await tables[-1].apply_job_ets_edits(connection, job_id, edits)

    from bioparser.db import job_ets_edits as job_ets_edits_module

    monkeypatch.setattr(job_ets_edits_module, "list_for_job", list_job_ets_edits)
    monkeypatch.setattr(job_ets_edits_module, "apply_edits", apply_job_ets_edits)
    monkeypatch.setattr(database, "open", open_pool)
    monkeypatch.setattr(database, "aclose", close_pool)
    monkeypatch.setattr(database, "transaction", _transaction)


def clear_jobs() -> None:
    _jobs.clear()


class StubParseQueue(JobSubmitter[ParseJobMessage]):
    def __init__(self, events: list[str]) -> None:
        self.messages: list[ParseJobMessage] = []
        self.events = events
        self.submit_error: JobQueueError | None = None

    async def submit(self, message: ParseJobMessage) -> None:
        self.events.append("queue.submit")
        if self.submit_error is not None:
            raise self.submit_error
        self.messages.append(message)
