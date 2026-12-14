"""Default extraction backend (v4) powered by bioparser-qwen3.5-4b-b4v6."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from bioparser.extract.backend.default.blocks import (
    build_block_prompts_from_markdown,
    clean_markdown,
    render_artifact_markdown,
)
from bioparser.extract.backend.default.config import DefaultExtractorConfig
from bioparser.extract.backend.default.grounding import ground_records
from bioparser.extract.backend.default.linker import ArtifactIndex, index_artifact
from bioparser.extract.backend.default.prompt import (
    RECORDS_START,
    SYSTEM_PROMPT,
    parse_model_text,
    stop_loop,
)
from bioparser.extract.backend.default.voting import consensus_records, prepare_stream_records
from bioparser.extract.errors import ExtractionFailedError, ExtractorProcessError
from bioparser.extract.models import ExtractionArtifact
from bioparser.extractor_names import DEFAULT_EXTRACTOR_NAME, EXTRACTOR_VERSIONS
from bioparser.jobs import JobState
from bioparser.parser.models import ParserArtifact
from bioparser.services.vllm import VLLMService
from bioparser.services.vllm.vllm import (
    VLLMContextLengthError,
    VLLMError,
    VLLMRequestRejectedError,
    VLLMSchemaError,
    VLLMTruncatedError,
)

LOGGER = logging.getLogger(__name__)

_NO_TOKEN = "no"  # noqa: S105 - LLM abstention gate token, not a password


def article_citation(records: Sequence[Mapping[str, str]]) -> str | None:
    """First non-empty model ``ref`` (the ``references`` column).

    The model writes this once as a Harvard citation of the article. The string
    is not located in the parsed text, so the artifact stores it without evidence.
    """
    for record in records:
        text = record.get("references", "").strip()
        if text:
            return text
    return None


_MIN_BLOCK_CHARS = 1_000
_MIN_COMPLETION_RESERVE = 256


async def _prepare_block_tokens(
    vllm: VLLMService,
    cleaned_text: str,
    config: DefaultExtractorConfig,
    *,
    window: int,
    ref_len: int,
) -> list[list[int]]:
    """Build and tokenize block prompts, shrinking block_chars if the window is tight."""
    reserve = min(_MIN_COMPLETION_RESERVE, max(1, window // 4))
    block_chars = config.block_chars
    sem = asyncio.Semaphore(config.max_concurrency)

    async def _tokenize_one(prompt: str) -> list[int]:
        async with sem:
            return await vllm.tokenize_chat(
                prompt,
                system_prompt=SYSTEM_PROMPT,
                enable_thinking=False,
            )

    while True:
        prompts = await asyncio.to_thread(
            build_block_prompts_from_markdown,
            cleaned_text,
            block_chars=block_chars,
            doc_header=config.doc_header,
        )
        if not prompts:
            return []
        try:
            async with asyncio.TaskGroup() as tg:
                tasks = [tg.create_task(_tokenize_one(prompt)) for prompt in prompts]
        except* Exception as eg:  # noqa: BLE001 - unwrap TaskGroup to the first failure
            raise eg.exceptions[0] from None
        tokenized = [task.result() for task in tasks]
        max_len = max(len(tokens) for tokens in tokenized)
        if max_len + ref_len + reserve <= window:
            return tokenized
        if block_chars <= _MIN_BLOCK_CHARS:
            if max_len + ref_len < window:
                return tokenized
            raise VLLMContextLengthError("the prompt does not fit in the context window")
        block_chars = max(_MIN_BLOCK_CHARS, block_chars // 2)
        LOGGER.info(
            "shrinking extraction block_chars for context window",
            extra={"block_chars": block_chars, "max_prompt_tokens": max_len, "window": window},
        )


def _finalize_streams(
    streams: list[list[dict[str, str]]],
    artifact: ParserArtifact,
    cleaned_text: str,
    cfg: DefaultExtractorConfig,
) -> tuple[list[dict[str, str]], ArtifactIndex | None]:
    prepared_streams = [prepare_stream_records(stream) for stream in streams]
    if cfg.samples == 0:
        return prepared_streams[0], None
    artifact_index = index_artifact(artifact)
    article_full_text = artifact_index.full_text or cleaned_text
    records = consensus_records(
        prepared_streams,
        article_full_text,
        min_votes=cfg.min_votes,
        context_vote=True,
    )
    return records, artifact_index


async def _extract_records_with_index(
    vllm: VLLMService,
    artifact: ParserArtifact,
    config: DefaultExtractorConfig | None = None,
) -> tuple[list[dict[str, str]], ArtifactIndex | None]:
    """Run b4v6 block gating, concurrent sampling, and article-level consensus voting."""
    cfg = config or DefaultExtractorConfig()
    cleaned_text = await asyncio.to_thread(
        lambda: clean_markdown(render_artifact_markdown(artifact))
    )
    if not cleaned_text.strip():
        return [], None

    # Query max_model_len before tokenize_text so VLLMService refreshes any stale model id
    # after a vLLM restart before the first tokenize call.
    window = await vllm.get_max_model_len()
    ref_tokens = await vllm.tokenize_text(RECORDS_START)
    tokenized_blocks = await _prepare_block_tokens(
        vllm,
        cleaned_text,
        cfg,
        window=window,
        ref_len=len(ref_tokens),
    )
    if not tokenized_blocks:
        return [], None

    n_streams = 1 if cfg.samples == 0 else cfg.samples
    request_sem = asyncio.Semaphore(cfg.max_concurrency)
    # Multi-sample blocks (e.g. n=8) already fan out across vLLM sequences; cap concurrent
    # sampling calls to avoid KV-cache oversubscription while keeping total in-flight vLLM
    # requests bounded by max_concurrency.
    sample_limit = max(1, min(cfg.max_concurrency, 2)) if cfg.samples >= 8 else cfg.max_concurrency
    sample_sem = asyncio.Semaphore(sample_limit)

    async def _process_block(prompt_tokens: list[int]) -> list[list[dict[str, str]]] | None:
        async with request_sem:
            p_no = await vllm.first_token_probability(prompt_tokens, _NO_TOKEN)
        if p_no > cfg.decision_threshold:
            return None
        prefixed = [*prompt_tokens, *ref_tokens]
        budget = min(cfg.max_new_tokens, window - len(prefixed))
        if budget < 1:
            raise VLLMContextLengthError("the prompt does not fit in the context window")
        async with sample_sem, request_sem:
            if cfg.samples == 0:
                samples = await vllm.sample_completions(
                    prefixed,
                    n=1,
                    temperature=0.0,
                    max_tokens=budget,
                    seed=0,
                )
            else:
                samples = await vllm.sample_completions(
                    prefixed,
                    n=cfg.samples,
                    temperature=cfg.temperature,
                    max_tokens=budget,
                    seed=cfg.seed,
                    min_p=cfg.min_p,
                    top_p=cfg.top_p,
                )
        if len(samples) != n_streams:
            raise VLLMError(f"vLLM returned {len(samples)} completions, expected {n_streams}")
        block_streams: list[list[dict[str, str]]] = []
        for sample in samples:
            text, looped = stop_loop(RECORDS_START + sample.text)
            if looped:
                LOGGER.warning("extraction stopped a repeating completion loop")
            complete = not sample.truncated and not looped
            block_streams.append(parse_model_text(text, complete=complete))
        return block_streams

    try:
        async with asyncio.TaskGroup() as tg:
            block_tasks = [tg.create_task(_process_block(tokens)) for tokens in tokenized_blocks]
    except* Exception as eg:  # noqa: BLE001 - unwrap TaskGroup to the first failure
        raise eg.exceptions[0] from None
    block_results = [task.result() for task in block_tasks]
    streams: list[list[dict[str, str]]] = [[] for _ in range(n_streams)]
    empty_blocks = 0
    for block_streams in block_results:
        if block_streams is None:
            empty_blocks += 1
            continue
        for idx, parsed in enumerate(block_streams):
            streams[idx].extend(parsed)

    LOGGER.info(
        "default extraction blocks completed",
        extra={
            "blocks": len(tokenized_blocks),
            "empty_blocks": empty_blocks,
            "streams": n_streams,
        },
    )
    return await asyncio.to_thread(_finalize_streams, streams, artifact, cleaned_text, cfg)


async def extract_records(
    vllm: VLLMService,
    artifact: ParserArtifact,
    config: DefaultExtractorConfig | None = None,
) -> list[dict[str, str]]:
    """Run b4v6 block gating, sampling, and article-level consensus voting."""
    records, _index = await _extract_records_with_index(vllm, artifact, config)
    return records


@dataclass(frozen=True, slots=True)
class DefaultExtractor:
    """The extractor registered as ``default``."""

    vllm: VLLMService
    config: DefaultExtractorConfig = field(default_factory=DefaultExtractorConfig)

    def artifact_path_segments(self, job: JobState) -> list[str]:
        return [
            DEFAULT_EXTRACTOR_NAME,
            EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME],
            str(job.job_id),
        ]

    async def extract(self, artifact: ParserArtifact) -> ExtractionArtifact:
        try:
            records, artifact_index = await _extract_records_with_index(
                self.vllm, artifact, self.config
            )
            observations = await asyncio.to_thread(
                ground_records, artifact, records, index=artifact_index
            )
            return ExtractionArtifact(
                extractor=DEFAULT_EXTRACTOR_NAME,
                extractor_version=EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME],
                bibliographicCitation=article_citation(records),
                observations=observations,
            )
        except VLLMSchemaError as exc:
            raise ExtractionFailedError(str(exc)) from exc
        except (VLLMTruncatedError, VLLMRequestRejectedError) as exc:
            raise ExtractionFailedError(f"vLLM could not answer: {type(exc).__name__}") from exc
        except VLLMError as exc:
            raise ExtractorProcessError(str(exc)) from exc
