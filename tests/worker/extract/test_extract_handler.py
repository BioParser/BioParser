import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

import pytest
from dramatiq.brokers.stub import StubBroker
from dramatiq.middleware.time_limit import TimeLimit
from pydantic import BaseModel
from stubs import (
    MemoryStorage,
    StubJobs,
    StubVLLMService,
    bind_jobs,
    clear_jobs,
)

from bioparser.artifact_paths import (
    ARTIFACT_PATH_MAX_LENGTH,
    ARTIFACT_PATH_MAX_SEGMENT_LENGTH,
    extract_result_path,
    parse_result_path,
)
from bioparser.db.engine import DatabaseUnavailableError
from bioparser.extract.backend.default.extractor import block_prompts, extract_observations
from bioparser.extract.backend.default.locate import cited_observations
from bioparser.extract.backend.default.schema import Extraction, ModelObservation
from bioparser.extract.backend.factory import get_extractor
from bioparser.extract.errors import (
    ExtractionFailedError,
    ExtractorBackendUnavailableError,
    ExtractorProcessError,
)
from bioparser.extract.models import (
    Citation,
    ExtractionArtifact,
    Interpretation,
    Observation,
    TextRange,
)
from bioparser.extract.protocol import Extractor
from bioparser.extractor_names import DEFAULT_EXTRACTOR_NAME, EXTRACTOR_VERSIONS
from bioparser.jobs import JobState
from bioparser.jobs.queue import (
    ExtractJobMessage,
    JobDeferralExpired,
    JobDeferred,
    JobTimeLimitExceeded,
)
from bioparser.jobs.queue.dramatiq import DramatiqJobConsumer, DramatiqJobSubmitter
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
from bioparser.services.vllm import VLLMService
from bioparser.services.vllm.vllm import (
    VLLMContextLengthError,
    VLLMError,
    VLLMRequestRejectedError,
    VLLMTruncatedError,
)
from bioparser.worker.extract.before_claim import vllm_before_claim
from bioparser.worker.extract.config import DEFAULT_EXTRACT_MAX_RETRIES
from bioparser.worker.extract.handler import ExtractJobHandler

JOB_ID = UUID("3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34")
PARSE_REF = "6b1f0c2a-7d44-4e1a-9c3b-2f8e5a0d6c11"
PDF_CHECKSUM = "a" * 64
RESULT_PATH = extract_result_path(
    PARSE_REF, ["default", EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME], str(JOB_ID)]
)
QUOTE = "Mus musculus adult body mass averaged 12.5 kg in the sampled population."
CREATED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def _stub() -> StubVLLMService:
    """A model answer whose name, trait_name, value and unit each occur once in the quotation."""
    return StubVLLMService(
        observations=[
            {
                "taxon": "Mus musculus",
                "trait_name": "body mass",
                "value": "12.5",
                "unit": "kg",
                "quotation": QUOTE,
            }
        ]
    )


@pytest.fixture(autouse=True)
def _stub_job_queries(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    bind_jobs(monkeypatch)
    yield
    clear_jobs()


def _parser_artifact(text: str = QUOTE) -> ParserArtifact:
    return ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum=PDF_CHECKSUM,
        parser=ParserInfo(name="default", version="1", configuration={}),
        pages=[
            Page(
                page_number=1,
                width=100.0,
                height=100.0,
                blocks=[
                    ContentBlock(
                        block_id="b0",
                        order=0,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        content=TextContent(text=text),
                    )
                ],
            )
        ],
    )


def _storage() -> MemoryStorage:
    return MemoryStorage({PARSE_REF: _parser_artifact().model_dump_json().encode()})


def _parsed() -> JobState:
    return JobState(
        job_id=JOB_ID,
        status="parsed",
        parser="default",
        extractor="default",
        document_checksum="ab" * 32,
        parse_result_ref=PARSE_REF,
        created_at=CREATED_AT,
    )


def _message() -> ExtractJobMessage:
    return ExtractJobMessage(job_id=JOB_ID)


def _artifact(
    observations: list[Observation],
    *,
    extractor: str = DEFAULT_EXTRACTOR_NAME,
    extractor_version: str = EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME],
) -> ExtractionArtifact:
    return ExtractionArtifact(
        extractor=extractor, extractor_version=extractor_version, observations=observations
    )


def _real_extract(
    vllm: StubVLLMService,
) -> Callable[[ParserArtifact], Awaitable[ExtractionArtifact]]:
    service = cast(VLLMService, vllm)

    def extract(artifact: ParserArtifact) -> Awaitable[ExtractionArtifact]:
        async def run() -> ExtractionArtifact:
            result = await extract_observations(service, artifact)
            return _artifact(cited_observations(result.output, artifact))

        return run()

    return extract


class _CallableExtractor:
    def __init__(
        self,
        extract: Callable[[ParserArtifact], Awaitable[ExtractionArtifact]],
        *,
        segments: list[str] | Callable[[JobState], list[str]] | None = None,
    ) -> None:
        self._extract = extract
        self._segments = segments

    def artifact_path_segments(self, job: JobState) -> list[str]:
        if callable(self._segments):
            return self._segments(job)
        if self._segments is not None:
            return list(self._segments)
        return [job.extractor, EXTRACTOR_VERSIONS[job.extractor], str(job.job_id)]

    async def extract(self, artifact: ParserArtifact) -> ExtractionArtifact:
        return await self._extract(artifact)


def _factory(
    extract: Callable[[ParserArtifact], Awaitable[ExtractionArtifact]],
) -> Callable[[str], Extractor]:
    def extractor_factory(_name: str) -> Extractor:
        return _CallableExtractor(extract)

    return extractor_factory


class _FailingVLLM(StubVLLMService):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self._error = error

    async def generate_model(
        self,
        prompt: str,
        response_model: type[BaseModel],
        *,
        system_prompt: str,
        max_tokens: int | None = None,
    ) -> BaseModel:
        raise self._error


def _registered(vllm: StubVLLMService) -> Callable[[str], Extractor]:
    def extractor_factory(name: str) -> Extractor:
        return get_extractor(
            name,
            vllm=cast(VLLMService, vllm),
        )

    return extractor_factory


def _handler(
    jobs: StubJobs,
    storage: MemoryStorage,
    extract: Callable[[ParserArtifact], Awaitable[ExtractionArtifact]],
    *,
    max_claims: int = DEFAULT_EXTRACT_MAX_RETRIES + 1,
) -> ExtractJobHandler:
    return ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=_factory(extract),
        max_claims=max_claims,
    )


def test_success_stores_the_report_and_marks_done() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()
    vllm = _stub()
    handler = _handler(jobs, storage, _real_extract(vllm))
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "done"
    assert jobs.state.extract_result_ref == RESULT_PATH
    assert jobs.state.parse_result_ref == PARSE_REF
    assert jobs.state.claims("extracting") == 1
    stored = ExtractionArtifact.model_validate_json(asyncio.run(storage.retrieve(RESULT_PATH)))
    value = stored.observations[0].verbatimTraitValue
    assert value is not None
    assert value.text == "12.5"
    assert QUOTE[value.evidence[0].start : value.evidence[0].end] == "12.5"
    printed = stored.observations[0].verbatimScientificName
    assert printed is not None
    assert printed.text == "Mus musculus"
    assert stored.extractor == "default"
    assert stored.extractor_version == EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME]
    assert "model" not in stored.model_dump()
    assert "canonical_value" not in stored.model_dump()
    assert storage.metadata[RESULT_PATH].created_by == "extractor-worker"
    assert vllm.prompts


def test_duplicate_delivery_does_not_call_the_model_again() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()
    vllm = _stub()
    handler = _handler(jobs, storage, _real_extract(vllm))
    message = _message()
    asyncio.run(handler.handle(message))
    prompts = len(vllm.prompts)
    asyncio.run(handler.handle(message))
    asyncio.run(handler.aclose())

    assert len(vllm.prompts) == prompts
    assert storage.stores == 1
    assert jobs.state is not None
    assert jobs.state.status == "done"


def test_a_retry_reuses_an_extraction_stored_before_done() -> None:
    jobs = StubJobs(_parsed().with_changes(status="extracting", extracting_claims=1))
    storage = _storage()
    storage.payloads[RESULT_PATH] = _artifact([]).model_dump_json().encode()

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise AssertionError("model was called")

    handler = _handler(jobs, storage, extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "done"
    assert jobs.state.extract_result_ref == RESULT_PATH


def test_an_unlocated_observation_is_not_stored() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()
    vllm = StubVLLMService(
        observations=[
            {
                "taxon": "Mus musculus",
                "trait_name": "body mass",
                "value": "12.5",
                "unit": "kg",
                "quotation": "not in the paper",
            }
        ]
    )
    handler = _handler(jobs, storage, _real_extract(vllm))
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    stored = ExtractionArtifact.model_validate_json(asyncio.run(storage.retrieve(RESULT_PATH)))
    assert stored.observations == []
    assert jobs.state is not None
    assert jobs.state.status == "done"


def test_schema_failure_is_permanent() -> None:
    jobs = StubJobs(_parsed())

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise ExtractionFailedError("schema")

    handler = _handler(jobs, _storage(), extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "extraction_failed"
    assert jobs.state.parse_result_ref == PARSE_REF


def test_truncated_output_is_permanent() -> None:
    jobs = StubJobs(_parsed())
    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        extractor_factory=_registered(_FailingVLLM(VLLMTruncatedError("cut off"))),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "extraction_failed"
    assert jobs.state.claims("extracting") == 1


def test_a_rejected_request_is_permanent() -> None:
    jobs = StubJobs(_parsed())
    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        extractor_factory=_registered(
            _FailingVLLM(VLLMRequestRejectedError("vLLM rejected the request: BadRequestError"))
        ),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "extraction_failed"
    assert jobs.state.claims("extracting") == 1


def test_block_prompts_splits_oversized_blocks_and_skips_non_measurement_blocks() -> None:
    paper = _parser_artifact("Adult mass 12.5 kg and tail 8.0 cm")
    no_digits = (
        paper.pages[0]
        .blocks[0]
        .model_copy(
            update={"block_id": "b1", "order": 1, "content": TextContent(text="Methods text only")}
        )
    )
    reference = (
        paper.pages[0]
        .blocks[0]
        .model_copy(
            update={
                "block_id": "b2",
                "order": 2,
                "role": BlockRole.REFERENCE,
                "content": TextContent(text="Mus musculus 1999"),
            }
        )
    )
    paper.pages[0].blocks.extend([no_digits, reference])

    class ShortFit(StubVLLMService):
        async def fit_prefix(
            self,
            parts: list[str],
            *,
            system_prompt: str | None = None,
            separator: str = "\n\n",
            max_tokens: int | None = None,
            enable_thinking: bool = False,
        ) -> int:
            return 1 if len(parts[0]) <= 20 else 0

    prompts = asyncio.run(block_prompts(paper, vllm=cast(VLLMService, ShortFit())))

    assert [prompt.text for prompt in prompts] == ["Adult mass 12.5", "kg and tail 8.0 cm"]
    assert all(list(prompt.blocks) == ["b0"] for prompt in prompts)


def test_unsplittable_eligible_text_is_a_context_length_error() -> None:
    class NoneFit(StubVLLMService):
        async def fit_prefix(
            self,
            parts: list[str],
            *,
            system_prompt: str | None = None,
            separator: str = "\n\n",
            max_tokens: int | None = None,
            enable_thinking: bool = False,
        ) -> int:
            return 0

    with pytest.raises(VLLMContextLengthError, match="context window"):
        asyncio.run(block_prompts(_parser_artifact("12.5kg"), vllm=cast(VLLMService, NoneFit())))


def test_a_paper_with_no_eligible_text_stays_empty() -> None:
    paper = _parser_artifact()
    paper.pages[0].blocks[0] = (
        paper.pages[0].blocks[0].model_copy(update={"role": BlockRole.REFERENCE})
    )

    prompts = asyncio.run(block_prompts(paper, vllm=cast(VLLMService, StubVLLMService())))

    assert prompts == []


def test_per_block_extraction_attaches_block_ids_and_splits_on_truncation() -> None:
    first = "Mus musculus body mass averaged 12.5 kg and tail length averaged 42.5 mm."
    second = "Vulpes vulpes reached 5.8 kg in winter."
    paper = _parser_artifact(first)
    paper.pages[0].blocks.append(
        paper.pages[0]
        .blocks[0]
        .model_copy(update={"block_id": "b1", "order": 1, "content": TextContent(text=second)})
    )

    class _SplittingVLLM(StubVLLMService):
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
            if prompt == first:
                raise VLLMTruncatedError("cut off")
            if "12.5" in prompt:
                return response_model.model_validate(
                    {
                        "observations": [
                            {
                                "taxon": "Mus musculus",
                                "trait_name": "body mass",
                                "value": "12.5",
                                "unit": "kg",
                                "quotation": prompt,
                            }
                            for _ in range(5)
                        ]
                    }
                )
            if "42.5" in prompt:
                return response_model.model_validate(
                    {
                        "observations": [
                            {
                                "taxon": "Mus musculus",
                                "trait_name": "tail length",
                                "value": "42.5",
                                "unit": "mm",
                                "quotation": prompt,
                            }
                            for _ in range(4)
                        ]
                    }
                )
            return response_model.model_validate(
                {
                    "observations": [
                        {
                            "taxon": "Vulpes vulpes",
                            "trait_name": "reached",
                            "value": "5.8",
                            "unit": "",
                            "quotation": prompt,
                        }
                    ]
                }
            )

    vllm = _SplittingVLLM()
    result = asyncio.run(extract_observations(cast(VLLMService, vllm), paper))

    assert len(result.output.observations) == 10
    assert [obs.evidence_block_id for obs in result.output.observations] == ["b0"] * 9 + ["b1"]
    assert result.output.observations[-1].unit is None
    assert len(vllm.prompts) == 4


def test_vllm_down_leaves_the_job_parsed(caplog: pytest.LogCaptureFixture) -> None:
    jobs = StubJobs(_parsed())
    vllm = _stub()
    vllm.up = False
    called = False

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        nonlocal called
        called = True
        raise AssertionError("model was called")

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        extractor_factory=_factory(extract),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
        vllm=cast(VLLMService, vllm),
        before_claim=vllm_before_claim(cast(VLLMService, vllm)),
    )
    with (
        caplog.at_level(logging.WARNING, logger="bioparser.worker.extract.before_claim"),
        pytest.raises(JobDeferred),
    ):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert called is False
    assert "vLLM is not answering" in caplog.text
    assert jobs.state is not None
    assert jobs.state.status == "parsed"
    assert jobs.state.claims("extracting") == 0
    assert jobs.state.waiting_for == "extractor"
    assert jobs.state.waiting_since == jobs.now


def test_postgres_unreachable_defers_without_claiming() -> None:
    jobs = StubJobs(_parsed())
    jobs.get_error = DatabaseUnavailableError("Postgres query failed: OperationalError")
    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        extractor_factory=_factory(_real_extract(_stub())),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    with pytest.raises(JobDeferred, match="Postgres is not reachable"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "parsed"
    assert jobs.state.claims("extracting") == 0


def test_postgres_unreachable_on_claim_defers_without_claiming() -> None:
    jobs = StubJobs(_parsed())
    jobs.claim_error = DatabaseUnavailableError("Postgres query failed: TimeoutError")
    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        extractor_factory=_factory(_real_extract(_stub())),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    with pytest.raises(JobDeferred, match="Postgres is not reachable"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "parsed"
    assert jobs.state.claims("extracting") == 0


def test_vllm_answering_still_extracts() -> None:
    since = datetime(2026, 11, 21, 8, 49, tzinfo=UTC)
    jobs = StubJobs(_parsed().with_changes(waiting_for="extractor", waiting_since=since))
    storage = _storage()
    vllm = _stub()
    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=_factory(_real_extract(vllm)),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
        vllm=cast(VLLMService, vllm),
        before_claim=vllm_before_claim(cast(VLLMService, vllm)),
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "done"
    assert jobs.state.waiting_for is None
    assert jobs.state.waiting_since is None
    assert vllm.prompts


def test_on_failed_on_a_parsed_job_records_the_wait_for_extraction(
    caplog: pytest.LogCaptureFixture,
) -> None:
    jobs = StubJobs(_parsed())
    handler = _handler(jobs, _storage(), _real_extract(_stub()))
    with caplog.at_level(logging.INFO, logger="bioparser.worker.stage"):
        asyncio.run(handler.on_failed(_message(), RuntimeError("wake-up failed")))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "retries_exhausted"
    assert jobs.state.failed_stage == "parsed"
    assert jobs.state.parse_result_ref == PARSE_REF
    assert "Marked the job failed (retries_exhausted)" in caplog.text


def test_vllm_errors_are_retried() -> None:
    jobs = StubJobs(_parsed())
    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=_storage(),
        extractor_factory=_registered(_FailingVLLM(VLLMError("down"))),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    with pytest.raises(ExtractorProcessError):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "extracting"


def test_a_missing_parser_artifact_fails_without_retry() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()
    storage.payloads.pop(PARSE_REF)

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise AssertionError("model was called")

    handler = _handler(jobs, storage, extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.error_code == "internal_error"


def test_an_invalid_parser_artifact_fails_without_calling_the_model() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()
    invalid = b'{"old":true}'
    storage.payloads[PARSE_REF] = invalid

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise AssertionError("model was called")

    handler = _handler(jobs, storage, extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert storage.stores == 0
    assert asyncio.run(storage.retrieve(PARSE_REF)) == invalid
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_a_job_still_parsing_is_left_alone() -> None:
    state = JobState(
        job_id=JOB_ID,
        status="parsing",
        parser="default",
        extractor="default",
        document_checksum="ab" * 32,
        created_at=CREATED_AT,
    )
    jobs = StubJobs(state)
    called = False

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        nonlocal called
        called = True
        raise AssertionError("model was called")

    handler = _handler(jobs, _storage(), extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert called is False
    assert jobs.state == state


def test_deferral_expiry_marks_an_extracting_job_failed() -> None:
    jobs = StubJobs(_parsed().with_changes(status="extracting", extracting_claims=1))
    handler = _handler(jobs, _storage(), _real_extract(_stub()))
    asyncio.run(handler.on_failed(_message(), JobDeferralExpired()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "deferral_expired"
    assert jobs.state.failed_stage == "extracting"
    assert jobs.state.parse_result_ref == PARSE_REF


def test_deferral_expiry_while_still_parsed_keeps_the_parser_artifact() -> None:
    since = datetime(2026, 11, 21, 8, 49, tzinfo=UTC)
    jobs = StubJobs(_parsed().with_changes(waiting_for="extractor", waiting_since=since))
    handler = _handler(jobs, _storage(), _real_extract(_stub()))
    asyncio.run(handler.on_failed(_message(), JobDeferralExpired()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "deferral_expired"
    assert jobs.state.failed_stage == "parsed"
    assert jobs.state.parse_result_ref == PARSE_REF
    assert jobs.state.waiting_for is None
    assert jobs.state.waiting_since is None


def test_on_failed_records_timeout_and_keeps_the_parser_artifact() -> None:
    jobs = StubJobs(_parsed().with_changes(status="extracting", extracting_claims=1))
    handler = _handler(jobs, _storage(), _real_extract(_stub()))
    asyncio.run(handler.on_failed(_message(), JobTimeLimitExceeded()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "timeout"
    assert jobs.state.failed_stage == "extracting"
    assert jobs.state.parse_result_ref == PARSE_REF


def test_second_job_with_the_same_parser_artifact_extracts_again() -> None:
    storage = _storage()
    vllm = _stub()
    first = StubJobs(_parsed())
    handler = _handler(first, storage, _real_extract(vllm))
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    other_id = UUID("9d0c6a52-1b7e-4c3f-a2d8-5e6f7a8b9c01")
    second = StubJobs(_parsed().with_changes(job_id=other_id))
    handler = _handler(second, storage, _real_extract(vllm))
    asyncio.run(handler.handle(ExtractJobMessage(job_id=other_id)))
    asyncio.run(handler.aclose())

    assert len(vllm.prompts) == 2
    assert storage.stores == 2
    assert second.state is not None
    assert second.state.status == "done"
    assert second.state.extract_result_ref == extract_result_path(
        PARSE_REF, ["default", EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME], str(other_id)]
    )
    assert second.state.extract_result_ref != RESULT_PATH


def test_an_invalid_stored_extraction_fails_without_calling_the_model() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()
    invalid = b'{"old":true}'
    storage.payloads[RESULT_PATH] = invalid

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise AssertionError("model was called")

    handler = _handler(jobs, storage, extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert storage.stores == 0
    assert asyncio.run(storage.retrieve(RESULT_PATH)) == invalid
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_a_parse_path_that_cannot_take_an_extraction_is_internal_error() -> None:
    suffix = f"/extracted/default/{EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME]}/{JOB_ID}"
    ref = "/".join(("a" * 200, "b" * 200, "c" * 93))
    assert len(ref) <= ARTIFACT_PATH_MAX_LENGTH
    assert len(ref) + len(suffix) > ARTIFACT_PATH_MAX_LENGTH
    jobs = StubJobs(_parsed().with_changes(parse_result_ref=ref))
    storage = _storage()
    storage.payloads[ref] = _parser_artifact().model_dump_json().encode()

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise AssertionError("model was called")

    handler = _handler(jobs, storage, extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.error_code == "internal_error"
    assert storage.stores == 0


def test_two_mineru_tiers_get_two_extractions() -> None:
    basic_text = "Mus musculus basic tier body mass recorded 12.5 kg."
    standard_text = "Mus musculus standard tier body mass recorded 40.0 kg."
    basic_ref = parse_result_path(PDF_CHECKSUM, ["mineru", "2", "basic"])
    standard_ref = parse_result_path(PDF_CHECKSUM, ["mineru", "2", "standard"])
    storage = _storage()
    storage.payloads[basic_ref] = _parser_artifact(basic_text).model_dump_json().encode()
    storage.payloads[standard_ref] = _parser_artifact(standard_text).model_dump_json().encode()
    seen: list[str] = []

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        content = artifact.pages[0].blocks[0].content
        assert isinstance(content, TextContent)
        seen.append(content.text)
        observation = ModelObservation(
            taxon="Mus musculus",
            trait_name="body mass",
            value="12.5",
            unit="kg",
            evidence_block_id="b0",
            quotation=content.text,
        )
        return _artifact(cited_observations(Extraction(observations=[observation]), artifact))

    basic = StubJobs(_parsed().with_changes(parse_result_ref=basic_ref))
    handler = _handler(basic, storage, extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    other_id = UUID("9d0c6a52-1b7e-4c3f-a2d8-5e6f7a8b9c01")
    standard = StubJobs(_parsed().with_changes(job_id=other_id, parse_result_ref=standard_ref))
    handler = _handler(standard, storage, extract)
    asyncio.run(handler.handle(ExtractJobMessage(job_id=other_id)))
    asyncio.run(handler.aclose())

    version = EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME]
    basic_path = extract_result_path(basic_ref, ["default", version, str(JOB_ID)])
    standard_path = extract_result_path(standard_ref, ["default", version, str(other_id)])
    assert basic.state is not None and standard.state is not None
    assert basic.state.extract_result_ref == basic_path
    assert standard.state.extract_result_ref == standard_path
    assert basic_path != standard_path
    assert seen == [basic_text, standard_text]
    basic_value = (
        ExtractionArtifact.model_validate_json(asyncio.run(storage.retrieve(basic_path)))
        .observations[0]
        .verbatimTraitValue
    )
    assert basic_value is not None
    assert basic_text[basic_value.evidence[0].start : basic_value.evidence[0].end] == "12.5"
    standard_result = ExtractionArtifact.model_validate_json(
        asyncio.run(storage.retrieve(standard_path))
    )
    assert standard_result.observations == []


def test_worker_runs_the_extractor_named_on_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bioparser.jobs.state.EXTRACTORS", ("default", "other"))
    monkeypatch.setattr(
        "bioparser.worker.extract.handler.EXTRACTOR_VERSIONS",
        {"other": "4"},
    )
    jobs = StubJobs(_parsed().with_changes(extractor="other"))
    storage = _storage()
    seen: list[str] = []

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        return _artifact([], extractor="other", extractor_version="4")

    def extractor_factory(name: str) -> Extractor:
        seen.append(name)
        return _CallableExtractor(extract, segments=["other", "4", str(JOB_ID)])

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=extractor_factory,
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert seen == ["other"]
    assert jobs.state is not None
    assert jobs.state.extract_result_ref == extract_result_path(
        PARSE_REF, ["other", "4", str(JOB_ID)]
    )


def _range(start: int, end: int, text: str) -> Citation:
    return Citation(text=text, evidence=[TextRange(block_id="b0", start=start, end=end)])


def _observation_with_range(start: int, end: int, text: str) -> Observation:
    return Observation(
        traitCode=Interpretation(value="body_mass", passage=_range(0, len(QUOTE), QUOTE)),
        verbatimTraitName=_range(0, len(QUOTE), QUOTE),
        verbatimScientificName=_range(0, 12, "Mus musculus"),
        verbatimTraitValue=_range(start, end, text),
        verbatimTraitUnit=_range(QUOTE.index("kg"), QUOTE.index("kg") + 2, "kg"),
    )


def _failed_with(returned: ExtractionArtifact) -> MemoryStorage:
    jobs = StubJobs(_parsed())
    storage = _storage()

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        return returned

    handler = _handler(jobs, storage, extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "extraction_failed"
    assert RESULT_PATH not in storage.payloads
    return storage


def test_a_range_that_is_not_its_slice_fails_the_job_for_any_extractor() -> None:
    start = QUOTE.index("12.5")
    _failed_with(_artifact([_observation_with_range(start + 1, start + 5, "12.5")]))


def test_an_artifact_for_another_extractor_fails_the_job() -> None:
    _failed_with(_artifact([], extractor="other"))
    _failed_with(_artifact([], extractor_version="1"))


def test_registered_extractor_stores_the_resolved_version() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()
    vllm = _stub()
    seen: list[str] = []

    def extractor_factory(name: str) -> Extractor:
        seen.append(name)
        return get_extractor(
            name,
            vllm=cast(VLLMService, vllm),
        )

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=extractor_factory,
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    version = EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME]
    assert seen == [DEFAULT_EXTRACTOR_NAME]
    assert version == "3"
    assert jobs.state is not None
    assert jobs.state.status == "done"
    assert jobs.state.extract_result_ref == extract_result_path(
        PARSE_REF, [DEFAULT_EXTRACTOR_NAME, version, str(JOB_ID)]
    )
    assert vllm.prompts


def test_artifact_path_uses_the_version_resolved_for_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "bioparser.worker.extract.handler.EXTRACTOR_VERSIONS",
        {DEFAULT_EXTRACTOR_NAME: "4"},
    )
    jobs = StubJobs(_parsed())
    storage = _storage()

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        return _artifact([], extractor_version="4")

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: _CallableExtractor(
            extract, segments=[DEFAULT_EXTRACTOR_NAME, "4", str(JOB_ID)]
        ),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.extract_result_ref == extract_result_path(
        PARSE_REF, [DEFAULT_EXTRACTOR_NAME, "4", str(JOB_ID)]
    )


def test_an_extractor_with_no_version_is_internal_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bioparser.worker.extract.handler.EXTRACTOR_VERSIONS", {})
    jobs = StubJobs(_parsed())
    storage = _storage()

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise AssertionError("model was called")

    handler = _handler(jobs, storage, extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_an_extractor_that_cannot_run_is_internal_error() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()

    class _Down:
        def artifact_path_segments(self, job: JobState) -> list[str]:
            return [DEFAULT_EXTRACTOR_NAME, EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME]]

        async def extract(self, artifact: ParserArtifact) -> ExtractionArtifact:
            raise ExtractorBackendUnavailableError("cannot run")

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: _Down(),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_an_unknown_extractor_is_internal_error() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()

    def extractor_factory(name: str) -> Extractor:
        raise ExtractorBackendUnavailableError(f"Unknown extractor {name!r}.")

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=extractor_factory,
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_a_malformed_extract_message_fails_a_parsed_job() -> None:
    """The extract queue gave up before claiming, so the parse result stays."""
    jobs = StubJobs(_parsed())
    handler = _handler(jobs, _storage(), _real_extract(_stub()))
    asyncio.run(handler.on_malformed({"job_id": str(JOB_ID), "extra": "nope"}))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"
    assert jobs.state.failed_stage == "parsed"
    assert jobs.state.parse_result_ref == PARSE_REF


def _consume(handler: ExtractJobHandler, *, max_retries: int, time_limit_ms: int) -> None:
    """Submit the job and run it to the end through a real queue on an in-memory broker."""
    broker = StubBroker(fail_fast_default=False)
    try:
        (time_limit,) = [m for m in broker.middleware if isinstance(m, TimeLimit)]
        time_limit.manager.interval = 0.05  # type: ignore[union-attr]
        queue = DramatiqJobConsumer(
            name="extract",
            model=ExtractJobMessage,
            broker=broker,
            max_retries=max_retries,
            min_backoff_ms=1,
            time_limit_ms=time_limit_ms,
            worker_timeout_ms=50,
        )
        asyncio.run(DramatiqJobSubmitter(name="extract", broker=broker).submit(_message()))
        queue.consume(handler, until_empty=True)
    finally:
        asyncio.run(handler.aclose())
        broker.flush_all()
        broker.close()


def test_queue_time_limit_fails_the_job_as_timeout_without_retry() -> None:
    """A cancelled extraction is one timeout, even when the queue has retries left."""
    calls = 0

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        nonlocal calls
        calls += 1
        await asyncio.sleep(30)
        raise AssertionError("the time limit never interrupted the extraction")

    jobs = StubJobs(_parsed())
    _consume(_handler(jobs, _storage(), extract), max_retries=3, time_limit_ms=200)

    assert calls == 1
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "timeout"
    assert jobs.state.failed_stage == "extracting"


def test_extractor_configuration_is_appended_to_result_path() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()
    version = EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME]

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        return _artifact([])

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: _CallableExtractor(
            extract, segments=[DEFAULT_EXTRACTOR_NAME, version, str(JOB_ID), "prompt-v2"]
        ),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "done"
    assert jobs.state.extract_result_ref == f"{RESULT_PATH}/prompt-v2"


def test_too_long_extractor_configuration_is_hashed_on_result_path() -> None:
    segments = [
        DEFAULT_EXTRACTOR_NAME,
        EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME],
        "a" * 180,
        "b" * 180,
        "c" * 180,
    ]
    jobs = StubJobs(_parsed())
    storage = _storage()

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        return _artifact([])

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: _CallableExtractor(extract, segments=segments),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "done"
    assert jobs.state.extract_result_ref == extract_result_path(PARSE_REF, segments)
    assert len(jobs.state.extract_result_ref) <= ARTIFACT_PATH_MAX_LENGTH


@pytest.mark.parametrize(
    "bad_segments",
    [
        [
            DEFAULT_EXTRACTOR_NAME,
            EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME],
            "x" * (ARTIFACT_PATH_MAX_SEGMENT_LENGTH + 1),
        ],
        [
            DEFAULT_EXTRACTOR_NAME,
            EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME],
            "bad segment",
            "a" * 180,
            "b" * 180,
            "c" * 180,
        ],
    ],
)
def test_overlong_or_illegal_extractor_segment_is_internal_error(
    bad_segments: list[str],
) -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise AssertionError("model was called")

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: _CallableExtractor(extract, segments=bad_segments),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_short_illegal_extractor_configuration_is_internal_error() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()
    version = EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME]

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise AssertionError("model was called")

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: _CallableExtractor(
            extract, segments=[DEFAULT_EXTRACTOR_NAME, version, "bad segment"]
        ),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_empty_extractor_segments_is_internal_error() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise AssertionError("model was called")

    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: _CallableExtractor(extract, segments=[]),
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert storage.stores == 0
    assert jobs.state is not None
    assert jobs.state.status == "failed"
    assert jobs.state.error_code == "internal_error"


def test_job_scoped_extractor_segments_create_per_job_artifact() -> None:
    storage = _storage()
    version = EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME]
    calls = 0

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        nonlocal calls
        calls += 1
        return _artifact([])

    extractor = _CallableExtractor(
        extract,
        segments=lambda job: [job.extractor, version, str(job.job_id)],
    )

    first = StubJobs(_parsed())
    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: extractor,
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    other_id = UUID("9d0c6a52-1b7e-4c3f-a2d8-5e6f7a8b9c01")
    second = StubJobs(_parsed().with_changes(job_id=other_id))
    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: extractor,
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(ExtractJobMessage(job_id=other_id)))
    asyncio.run(handler.aclose())

    assert calls == 2
    assert first.state is not None and second.state is not None
    assert first.state.extract_result_ref == extract_result_path(
        PARSE_REF, [DEFAULT_EXTRACTOR_NAME, version, str(JOB_ID)]
    )
    assert second.state.extract_result_ref == extract_result_path(
        PARSE_REF, [DEFAULT_EXTRACTOR_NAME, version, str(other_id)]
    )


def test_shared_extractor_segments_reuse_stored_artifact() -> None:
    storage = _storage()
    version = EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME]
    calls = 0

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        nonlocal calls
        calls += 1
        return _artifact([])

    extractor = _CallableExtractor(
        extract,
        segments=lambda job: [job.extractor, version],
    )

    first = StubJobs(_parsed())
    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: extractor,
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    other_id = UUID("9d0c6a52-1b7e-4c3f-a2d8-5e6f7a8b9c01")
    second = StubJobs(_parsed().with_changes(job_id=other_id))
    handler = ExtractJobHandler(
        database_url="postgresql://unused",
        storage=storage,
        extractor_factory=lambda _name: extractor,
        max_claims=DEFAULT_EXTRACT_MAX_RETRIES + 1,
    )
    asyncio.run(handler.handle(ExtractJobMessage(job_id=other_id)))
    asyncio.run(handler.aclose())

    expected = extract_result_path(PARSE_REF, [DEFAULT_EXTRACTOR_NAME, version])
    assert calls == 1
    assert first.state is not None and second.state is not None
    assert first.state.extract_result_ref == expected
    assert second.state.extract_result_ref == expected


# --- a cancelled job ---------------------------------------------------------


def test_a_delivery_for_a_job_cancelled_while_parsed_is_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    jobs = StubJobs(_parsed().with_changes(status="cancelled", cancelled_stage="parsed"))

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        raise AssertionError("model was called")

    handler = _handler(jobs, _storage(), extract)
    with caplog.at_level(logging.INFO, logger="bioparser.worker.stage"):
        asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "cancelled"
    assert jobs.state.claims("extracting") == 0
    assert "status is already 'cancelled'. Skipping this delivery" in caplog.text
    assert all(record.levelno == logging.INFO for record in caplog.records)


def test_an_extraction_that_ends_after_a_cancel_is_not_recorded() -> None:
    jobs = StubJobs(_parsed())
    storage = _storage()
    real = _real_extract(_stub())

    async def extract(artifact: ParserArtifact) -> ExtractionArtifact:
        assert await jobs.cancel_unfinished(None, JOB_ID) == "cancelled"
        return await real(artifact)

    handler = _handler(jobs, storage, extract)
    asyncio.run(handler.handle(_message()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "cancelled"
    assert jobs.state.cancelled_stage == "extracting"
    assert jobs.state.extract_result_ref is None
    assert jobs.state.parse_result_ref == PARSE_REF
    assert storage.stores == 1


def test_giving_up_on_a_job_cancelled_while_parsed_does_not_mark_it_failed() -> None:
    jobs = StubJobs(_parsed().with_changes(status="cancelled", cancelled_stage="parsed"))
    handler = _handler(jobs, _storage(), _real_extract(_stub()))
    asyncio.run(handler.on_failed(_message(), JobDeferralExpired()))
    asyncio.run(handler.aclose())

    assert jobs.state is not None
    assert jobs.state.status == "cancelled"
    assert jobs.state.error_code is None
