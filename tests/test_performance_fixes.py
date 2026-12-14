"""Regression tests for PR 3 performance bottleneck fixes."""

from __future__ import annotations

import asyncio
import hashlib
import io
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from stubs import LOCATABLE_TEXT, MemoryStorage, StubJobs, StubParser, stub_parser_artifact

from bioparser.artifact_paths import extract_result_path, parse_result_path, pdf_path
from bioparser.db import engine as database
from bioparser.db.documents import DocumentRecord
from bioparser.ets.models import CanonicalEtsRow, EtsRow, ets_row_from_canonical
from bioparser.extract.backend.default import blocks as blocks_module
from bioparser.extract.backend.default import extractor as extractor_module
from bioparser.extract.backend.default.config import DefaultExtractorConfig
from bioparser.extract.backend.default.extractor import DefaultExtractor, extract_records
from bioparser.extract.backend.default.linker import index_artifact as _orig_index_artifact
from bioparser.extract.backend.default.table_grid import (
    GridCell,
    TableGrid,
    cell_lines,
    first_value_row,
)
from bioparser.extract.models import ExtractionArtifact
from bioparser.jobs.state import JobState
from bioparser.parser.advent_repair import symbol_fonts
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
from bioparser.services.mineru.client import MinerUClient
from bioparser.services.vllm import CompletionSample
from bioparser.storage import (
    ArtifactMetadata,
    ArtifactNotFoundError,
    CreationInfo,
    FileSystemArtifactStorage,
    StoragePayloadError,
)
from bioparser.worker.extract.handler import ExtractJobHandler
from bioparser.worker.parse.handler import ParseJobHandler

MINIMAL_PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _multi_block_artifact(num_blocks: int = 6) -> ParserArtifact:
    blocks = [
        ContentBlock(
            block_id=f"p1-b{i:04d}",
            order=i,
            kind=BlockKind.TEXT,
            role=BlockRole.BODY,
            content=TextContent(
                text=(f"Species{i} alpha: adult body mass {10 + i}.5 g. " + ("details " * 180))
            ),
        )
        for i in range(num_blocks)
    ]
    return ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="a" * 64,
        parser=ParserInfo(name="mineru", version="8", configuration={"tier": "standard"}),
        pages=[Page(page_number=1, width=595.0, height=842.0, blocks=blocks)],
    )


def test_concurrent_block_extraction_respects_semaphore_and_preserves_order() -> None:
    artifact = _multi_block_artifact(6)

    class ConcurrentVLLM:
        def __init__(self) -> None:
            self.in_flight = 0
            self.peak = 0
            self.seen_blocks = 0

        async def get_max_model_len(self) -> int:
            return 32_768

        async def tokenize_text(self, text: str) -> list[int]:
            return [1, 2]

        async def tokenize_chat(
            self,
            prompt: str,
            *,
            system_prompt: str | None = None,
            enable_thinking: bool = False,
        ) -> list[int]:
            self.seen_blocks += 1
            return [self.seen_blocks] * 10

        async def first_token_probability(
            self, prompt_tokens: Sequence[int], token: str, *, timeout: float | None = None
        ) -> float:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
            await asyncio.sleep(0.02)
            self.in_flight -= 1
            return 0.0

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
            block_id = prompt_tokens[0]
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
            # Invert delay so later blocks finish earlier; output must stay in block order.
            await asyncio.sleep(0.01 * (7 - min(block_id, 6)))
            self.in_flight -= 1
            text = f"=Study 2026\ttaxon=Species{block_id}\ttrait=mass\tunit=g\tvalue={block_id}.0\n"
            return [CompletionSample(text=text, truncated=False) for _ in range(n)]

        async def ping(self) -> bool:
            return True

        async def aclose(self) -> None:
            return None

    vllm = ConcurrentVLLM()
    cfg = DefaultExtractorConfig(samples=0, block_chars=1_200, max_concurrency=3)
    records = asyncio.run(extract_records(vllm, artifact, cfg))  # type: ignore[arg-type]
    assert vllm.peak > 1
    assert vllm.peak <= 3
    taxa = [r["verbatimScientificName"] for r in records]
    assert taxa == sorted(taxa, key=lambda name: int(name.removeprefix("Species")))


def test_default_extractor_indexes_artifact_at_most_once(monkeypatch: pytest.MonkeyPatch) -> None:
    artifact = stub_parser_artifact(LOCATABLE_TEXT)
    calls = 0

    def counting_index(art: ParserArtifact) -> Any:
        nonlocal calls
        calls += 1
        return _orig_index_artifact(art)

    monkeypatch.setattr(extractor_module, "index_artifact", counting_index)
    monkeypatch.setattr(
        "bioparser.extract.backend.default.grounding.index_artifact", counting_index
    )

    from stubs import StubVLLMService

    # Multi-sample consensus path: index_artifact built once and reused in ground_records.
    ext = DefaultExtractor(
        vllm=StubVLLMService(),  # type: ignore[arg-type]
        config=DefaultExtractorConfig(samples=3, min_votes=2),
    )
    res = asyncio.run(ext.extract(artifact))
    assert len(res.observations) == 1
    assert calls == 1

    # Greedy path with zero observations: index_artifact skipped completely.
    calls = 0
    empty_ext = DefaultExtractor(
        vllm=StubVLLMService(p_no=1.0),  # type: ignore[arg-type]
        config=DefaultExtractorConfig(samples=0),
    )
    empty_res = asyncio.run(empty_ext.extract(artifact))
    assert empty_res.observations == []
    assert calls == 0


def test_workers_check_cached_artifacts_before_loading_inputs() -> None:
    # 1. ExtractJobHandler reuses cached extraction artifact without reading ParserArtifact.
    parse_ref = "pdfs/aa/parses/mineru/8/standard/artifact.json"
    extract_ref = extract_result_path(parse_ref, ["default", "4", "shared"])
    cached_ext = ExtractionArtifact(
        extractor="default",
        extractor_version="4",
        observations=[],
    ).model_dump_json()

    class TrackingStorage(MemoryStorage):
        def __init__(self, payloads: dict[str, bytes]) -> None:
            super().__init__(payloads)
            self.retrieved: list[str] = []

        async def retrieve(self, artifact_path: str) -> bytes:
            self.retrieved.append(artifact_path)
            return await super().retrieve(artifact_path)

    class SharedExtractor:
        def artifact_path_segments(self, job: JobState) -> list[str]:
            return ["default", "4", "shared"]

        async def extract(self, artifact: ParserArtifact) -> ExtractionArtifact:
            raise AssertionError("extractor should not run on cache hit")

    ext_storage = TrackingStorage({extract_ref: cached_ext.encode(), parse_ref: b"not-even-read"})
    ext_handler = ExtractJobHandler(
        database_url="postgresql://user@localhost/db",
        storage=ext_storage,
        extractor_factory=lambda _name: SharedExtractor(),
        max_claims=3,
    )
    state = JobState(
        job_id=uuid4(),
        status="extracting",
        parser="mineru",
        extractor="default",
        document_checksum="a" * 64,
        parse_result_ref=parse_ref,
        created_at=datetime.now(UTC),
    )
    returned_ext = asyncio.run(ext_handler._ensure_extraction_artifact(state))
    assert returned_ext == extract_ref
    assert ext_storage.retrieved == [extract_ref]

    # Missing upstream parser artifact still fails even if extraction cache exists.
    from bioparser.worker.stage import PermanentJobFailure

    del ext_storage.payloads[parse_ref]
    with pytest.raises(PermanentJobFailure):
        asyncio.run(ext_handler._ensure_extraction_artifact(state))

    # 2. ParseJobHandler reuses cached parser artifact without retrieving or hashing the PDF.
    checksum = hashlib.sha256(MINIMAL_PDF).hexdigest()
    p_ref = parse_result_path(checksum, ["mineru", "8"])
    cached_parse = stub_parser_artifact().model_dump_json().encode()
    parse_storage = TrackingStorage({p_ref: cached_parse, pdf_path(checksum): b"not-even-read"})
    parser = StubParser()
    parse_handler = ParseJobHandler(
        database_url="postgresql://user@localhost/db",
        storage=parse_storage,
        parser_factory=lambda _name: parser,
        max_claims=3,
    )
    parse_state = JobState(
        job_id=uuid4(),
        status="parsing",
        parser="mineru",
        extractor="default",
        document_checksum=checksum,
        created_at=datetime.now(UTC),
    )
    returned_parse = asyncio.run(parse_handler._ensure_parser_artifact(parse_state))
    assert returned_parse == p_ref
    assert parse_storage.retrieved == [p_ref]
    assert parser.pdfs == []

    del parse_storage.payloads[pdf_path(checksum)]
    with pytest.raises(PermanentJobFailure):
        asyncio.run(parse_handler._ensure_parser_artifact(parse_state))


def test_mineru_client_download_buffers_chunks_before_thread_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("middle_json.json", '{"pdf_info": []}' + (" " * (3 * 1024 * 1024)))
    zip_bytes = zip_buf.getvalue()

    class ChunkedStream(httpx2.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[no-untyped-def]
            step = 32 * 1024
            for off in range(0, len(zip_bytes), step):
                yield zip_bytes[off : off + step]

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=ChunkedStream())

    write_calls = 0
    orig_to_thread = asyncio.to_thread

    async def counting_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        nonlocal write_calls
        if getattr(func, "__name__", "") == "write":
            write_calls += 1
        return await orig_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", counting_to_thread)

    async def _run() -> dict[str, Any]:
        client = MinerUClient("http://mineru.local", timeout=30.0, connect_timeout=5.0)
        client._http = httpx2.AsyncClient(
            base_url="http://mineru.local", transport=httpx2.MockTransport(handler)
        )
        try:
            from bioparser.services.mineru.client import _Attempt

            return await client._download(_Attempt(), httpx2.URL("http://mineru.local/result.zip"))
        finally:
            await client.aclose()

    result = asyncio.run(_run())
    assert result == {"pdf_info": []}
    # ~3 MiB sent in ~96 chunks of 32 KiB should be coalesced into at most 2 buffered writes.
    assert 1 <= write_calls <= 2


def test_filesystem_storage_prehashed_store_and_streaming_file_response(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stub_api_adapters: tuple[Any, StubJobs, Any, list[str]],
    client: TestClient,
) -> None:
    _old_storage, jobs, _queue, _events = stub_api_adapters
    fs_storage = FileSystemArtifactStorage(root_path=tmp_path / "artifacts")
    from bioparser.api.app import app as api_app

    api_app.state.artifact_storage = fs_storage

    # verify_checksum=False skips duplicate SHA-256 hashing inside FileSystemArtifactStorage.
    checksum = hashlib.sha256(MINIMAL_PDF).hexdigest()
    hash_calls = 0
    orig_hash = hashlib.sha256

    def spy_sha256_bytes(data: bytes) -> str:
        nonlocal hash_calls
        hash_calls += 1
        return orig_hash(data).hexdigest()

    monkeypatch.setattr("bioparser.storage.filesystem.sha256_bytes", spy_sha256_bytes)
    meta = ArtifactMetadata(
        artifact_path=pdf_path(checksum),
        media_type="application/pdf",
        creation_info=CreationInfo(created_by="test"),
        size_bytes=len(MINIMAL_PDF),
        checksum=checksum,
    )
    asyncio.run(fs_storage.store(MINIMAL_PDF, meta, verify_checksum=False))
    assert hash_calls == 0

    # Strict default still verifies checksum and rejects mismatch.
    bad_meta = meta.model_copy(update={"artifact_path": "pdfs/bad.pdf", "checksum": "0" * 64})
    with pytest.raises(StoragePayloadError, match="Metadata checksum"):
        asyncio.run(fs_storage.store(MINIMAL_PDF, bad_meta))
    assert hash_calls == 1

    # resolve_blob_path streams via FileResponse in GET /api/documents/{checksum}/file.
    jobs.documents[checksum] = DocumentRecord(
        checksum=checksum,
        display_name="streamed.pdf",
        title=None,
        size_bytes=len(MINIMAL_PDF),
        created_at=datetime.now(UTC),
    )
    resp = client.get(f"/api/documents/{checksum}/file")
    assert resp.status_code == 200
    assert resp.content == MINIMAL_PDF
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert "streamed.pdf" in resp.headers["content-disposition"]

    # Missing blob or non-regular file raises ArtifactNotFoundError.
    blob_path, blob_stat = asyncio.run(fs_storage.resolve_blob_path(pdf_path(checksum)))
    assert blob_stat.st_size == len(MINIMAL_PDF)
    blob_path.unlink()
    with pytest.raises(ArtifactNotFoundError):
        asyncio.run(fs_storage.resolve_blob_path(pdf_path(checksum)))
    blob_path.mkdir()
    with pytest.raises(ArtifactNotFoundError):
        asyncio.run(fs_storage.resolve_blob_path(pdf_path(checksum)))


def test_ets_row_from_canonical_matches_full_validation_and_single_tx_routes(
    monkeypatch: pytest.MonkeyPatch,
    stub_api_adapters: tuple[Any, StubJobs, Any, list[str]],
    client: TestClient,
) -> None:
    for agg, expected in [(True, "TRUE"), (False, "FALSE"), (None, None)]:
        canonical = CanonicalEtsRow.model_validate(
            {
                "verbatimTraitName": "body mass",
                "verbatimTraitValue": "12.5",
                "class": "Mammalia",
                "aggregateMeasure": agg,
                "measurementID": "1",
                "warnings": "",
            }
        )
        fast_row = ets_row_from_canonical(canonical)
        expected_row = EtsRow.model_validate(
            {
                **canonical.model_dump(by_alias=True),
                "aggregateMeasure": expected,
            }
        )
        assert fast_row == expected_row
        assert fast_row.model_fields_set == expected_row.model_fields_set
        assert fast_row.model_dump(by_alias=True) == expected_row.model_dump(by_alias=True)

    # Verify submit_document_job and cancel_job each use a single database transaction.
    _storage, jobs, _queue, _events = stub_api_adapters
    checksum = hashlib.sha256(MINIMAL_PDF).hexdigest()
    jobs.documents[checksum] = DocumentRecord(
        checksum=checksum,
        display_name="tx.pdf",
        title=None,
        size_bytes=len(MINIMAL_PDF),
        created_at=datetime.now(UTC),
    )
    tx_count = 0
    orig_tx = database.transaction

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def counting_tx():  # type: ignore[no-untyped-def]
        nonlocal tx_count
        tx_count += 1
        async with orig_tx() as conn:
            yield conn

    monkeypatch.setattr(database, "transaction", counting_tx)

    sub = client.post(f"/api/documents/{checksum}/jobs", json={})
    assert sub.status_code == 202
    assert tx_count == 1

    job_id = sub.json()["job_id"]
    tx_count = 0
    cancelled = client.post(f"/api/jobs/{job_id}/cancel?detail=full")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert tx_count == 1


def test_quadratic_hotspots_cached_and_linearized() -> None:
    # 1. TableGrid caches first_value_row and cell_lines, returning fresh copy lists.
    grid = TableGrid(
        "t1",
        1,
        [
            [GridCell(0, 0, "Taxon"), GridCell(0, 1, "Mass (g)")],
            [GridCell(1, 0, "Mus musculus"), GridCell(1, 1, "12.5")],
        ],
    )
    assert first_value_row(grid) == 1
    col1, row1 = cell_lines(grid, 1, 1)
    assert col1 == ["Mass"] and row1 == ["Mus musculus"]
    col1.append("MUTATED")
    col2, row2 = cell_lines(grid, 1, 1)
    assert col2 == ["Mass"] and row2 == ["Mus musculus"]

    # 2. Linear build_block_prompts_from_markdown matches reference enrich_head bit-for-bit.
    sections = [
        (
            "Title of the Paper\n\nAuthors List\n\n"
            "Study site was located in northern Finland at 65°N with adult specimens collected in 2022."
        ),
        "Table 1. Body mass (g) of adult bats across sampling seasons.\n\n"
        + ("Observed values varied substantially across colonies. " * 25),
        "Table 1 (continued)\n\n"
        + ("Additional individuals were measured using calibrated spring scales in summer. " * 25),
        "Table 1 (continued)\n\n" + ("Final discussion of seasonal mass differences. " * 25),
    ]
    cleaned = "\n\n".join(sections)
    fast_prompts = blocks_module.build_block_prompts_from_markdown(cleaned, block_chars=1_000)
    raw_blocks = blocks_module.split_blocks(cleaned, 1_000)
    assert len(raw_blocks) >= 3
    safe_head = blocks_module.sanitize_prompt_text(blocks_module.article_head(cleaned))
    safe_blocks = [blocks_module.sanitize_prompt_text(b) for b in raw_blocks]
    for idx, prompt in enumerate(fast_prompts):
        expected_head = blocks_module.enrich_head(safe_blocks, idx, safe_head, doc_header=True)
        expected_body = safe_blocks[idx].strip()
        pieces = (
            [expected_head.strip(), expected_body]
            if idx > 0 and expected_head.strip()
            else [expected_body]
        )
        expected_prompt = (
            f'<article part="{idx + 1}/{len(raw_blocks)}">\n'
            + "\n\n[...]\n\n".join(pieces)
            + "\n</article>"
        )
        assert prompt == expected_prompt

    # 3. symbol_fonts._live_objects_by_id keeps highest generation in one pass.
    obj_old = MagicMock(objgen=(7, 0))
    obj_new = MagicMock(objgen=(7, 2))
    obj_other = MagicMock(objgen=(9, 0))
    fake_pdf = MagicMock(objects=[obj_old, obj_other, obj_new])
    indexed = symbol_fonts._live_objects_by_id(fake_pdf)
    assert indexed == {7: obj_new, 9: obj_other}


def test_taskgroup_cancels_sibling_blocks_and_refreshes_model_before_tokenize() -> None:
    from bioparser.services.vllm.vllm import VLLMError

    artifact = _multi_block_artifact(5)
    call_order: list[str] = []
    cancelled_siblings = 0

    class FailingVLLM:
        def __init__(self) -> None:
            self.seen = 0

        async def get_max_model_len(self) -> int:
            call_order.append("get_max_model_len")
            return 32_768

        async def tokenize_text(self, text: str) -> list[int]:
            call_order.append("tokenize_text")
            return [1, 2]

        async def tokenize_chat(
            self,
            prompt: str,
            *,
            system_prompt: str | None = None,
            enable_thinking: bool = False,
        ) -> list[int]:
            self.seen += 1
            return [self.seen] * 10

        async def first_token_probability(
            self, prompt_tokens: Sequence[int], token: str, *, timeout: float | None = None
        ) -> float:
            nonlocal cancelled_siblings
            if prompt_tokens[0] == 1:
                raise VLLMError("boom")
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                cancelled_siblings += 1
                raise
            return 0.0

        async def sample_completions(self, *args: Any, **kwargs: Any) -> list[CompletionSample]:
            return []

        async def ping(self) -> bool:
            return True

        async def aclose(self) -> None:
            return None

    cfg = DefaultExtractorConfig(samples=0, block_chars=1_200, max_concurrency=4)
    with pytest.raises(VLLMError, match="boom"):
        asyncio.run(extract_records(FailingVLLM(), artifact, cfg))  # type: ignore[arg-type]
    assert call_order[:2] == ["get_max_model_len", "tokenize_text"]
    assert cancelled_siblings >= 1
