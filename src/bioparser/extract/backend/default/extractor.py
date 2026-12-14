"""Default extraction backend (v4) powered by bioparser-qwen3.5-4b-b4v6."""

from __future__ import annotations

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
from bioparser.extract.backend.default.linker import index_artifact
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
    while True:
        prompts = build_block_prompts_from_markdown(
            cleaned_text,
            block_chars=block_chars,
            doc_header=config.doc_header,
        )
        if not prompts:
            return []
        tokenized = [
            await vllm.tokenize_chat(
                prompt,
                system_prompt=SYSTEM_PROMPT,
                enable_thinking=False,
            )
            for prompt in prompts
        ]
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


async def extract_records(
    vllm: VLLMService,
    artifact: ParserArtifact,
    config: DefaultExtractorConfig | None = None,
) -> list[dict[str, str]]:
    """Run b4v6 block gating, sampling, and article-level consensus voting."""
    cfg = config or DefaultExtractorConfig()
    cleaned_text = clean_markdown(render_artifact_markdown(artifact))
    if not cleaned_text.strip():
        return []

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
        return []

    n_streams = 1 if cfg.samples == 0 else cfg.samples
    streams: list[list[dict[str, str]]] = [[] for _ in range(n_streams)]
    empty_blocks = 0

    for prompt_tokens in tokenized_blocks:
        p_no = await vllm.first_token_probability(prompt_tokens, _NO_TOKEN)
        if p_no > cfg.decision_threshold:
            empty_blocks += 1
            continue
        prefixed = [*prompt_tokens, *ref_tokens]
        budget = min(cfg.max_new_tokens, window - len(prefixed))
        if budget < 1:
            raise VLLMContextLengthError("the prompt does not fit in the context window")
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
        for idx, sample in enumerate(samples):
            text, looped = stop_loop(RECORDS_START + sample.text)
            if looped:
                LOGGER.warning("extraction stopped a repeating completion loop")
            complete = not sample.truncated and not looped
            streams[idx].extend(parse_model_text(text, complete=complete))

    LOGGER.info(
        "default extraction blocks completed",
        extra={
            "blocks": len(tokenized_blocks),
            "empty_blocks": empty_blocks,
            "streams": n_streams,
        },
    )
    prepared_streams = [prepare_stream_records(stream) for stream in streams]
    if cfg.samples == 0:
        return prepared_streams[0]
    article_full_text = index_artifact(artifact).full_text or cleaned_text
    return consensus_records(
        prepared_streams,
        article_full_text,
        min_votes=cfg.min_votes,
        context_vote=True,
    )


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
            records = await extract_records(self.vllm, artifact, self.config)
            observations = ground_records(artifact, records)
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
