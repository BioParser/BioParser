"""Unit tests for DefaultExtractor v4 (b4v6 gating, consensus voting, grounding)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import cast

import pytest
from stubs import StubVLLMService

from bioparser.ets.adapter import to_ets_dataset
from bioparser.extract.backend.default.config import DefaultExtractorConfig
from bioparser.extract.backend.default.extractor import DefaultExtractor, article_citation
from bioparser.extract.citations import reject_mismatched_ranges
from bioparser.extract.errors import ExtractionFailedError, ExtractorProcessError
from bioparser.extract.models import Citation
from bioparser.parser.models import (
    PARSER_ARTIFACT_SCHEMA_VERSION,
    BlockKind,
    BlockRole,
    ContentBlock,
    Page,
    ParserArtifact,
    ParserInfo,
    TableCell,
    TableContent,
    TextContent,
)
from bioparser.services.vllm import CompletionSample, VLLMService


def _artifact(blocks: list[ContentBlock]) -> ParserArtifact:
    return ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="0" * 64,
        parser=ParserInfo(name="mineru", version="5", configuration={}),
        pages=[Page(page_number=1, width=595.0, height=842.0, blocks=blocks)],
    )


def _text_block(
    block_id: str, order: int, text: str, role: BlockRole = BlockRole.BODY
) -> ContentBlock:
    return ContentBlock(
        block_id=block_id,
        order=order,
        kind=BlockKind.TEXT,
        role=role,
        content=TextContent(text=text),
    )


def _sample_artifact() -> ParserArtifact:
    table = ContentBlock(
        block_id="p1-t0",
        order=1,
        kind=BlockKind.TABLE,
        role=BlockRole.BODY,
        content=TableContent(
            cells=[
                TableCell(row=0, column=0, text="Species"),
                TableCell(row=0, column=1, text="Body mass (g)"),
                TableCell(row=1, column=0, text="Mus musculus"),
                TableCell(row=1, column=1, text="18.4 ± 1.2 (16.0-21.0, n=10)"),
            ]
        ),
    )
    caption = _text_block(
        "p1-c0",
        0,
        "Table 1. Adult female measurements collected in Finland by A. Smith (SD).",
        role=BlockRole.CAPTION,
    )
    prose = _text_block(
        "p1-b1",
        2,
        "Vulpes vulpes tail length averaged 35.5 cm in Sweden (Jones, 2020).",
    )
    return _artifact([caption, table, prose])


def test_empty_artifact_skips_vllm() -> None:
    vllm = StubVLLMService()
    extractor = DefaultExtractor(vllm=cast(VLLMService, vllm))
    artifact = _artifact([_text_block("b0", 0, "   ")])

    result = asyncio.run(extractor.extract(artifact))

    assert result.extractor == "default"
    assert result.extractor_version == "5"
    assert result.observations == []
    assert vllm.prompts == []


def test_decision_gate_skips_generation_when_p_no_exceeds_threshold() -> None:
    called = False

    class _NoRecordsVLLM(StubVLLMService):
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
            nonlocal called
            called = True
            return await super().sample_completions(prompt_tokens, n=n)

    vllm = _NoRecordsVLLM(p_no=0.75)
    extractor = DefaultExtractor(
        vllm=cast(VLLMService, vllm),
        config=DefaultExtractorConfig(samples=0, decision_threshold=0.50),
    )
    result = asyncio.run(extractor.extract(_sample_artifact()))

    assert result.observations == []
    assert called is False


def test_cpu_fast_path_uses_greedy_prefix_and_grounds_table_and_text_to_ets() -> None:
    seen_calls: list[dict[str, object]] = []

    class _RecordingVLLM(StubVLLMService):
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
            seen_calls.append(
                {
                    "tail": list(prompt_tokens[-2:]),
                    "n": n,
                    "temperature": temperature,
                    "min_p": min_p,
                    "seed": seed,
                }
            )
            return [
                CompletionSample(
                    text=(
                        "=Smith, 2026\ttaxon=Mus musculus\trank=Species\ttrait=Body mass\t"
                        "unit=g\tn=10\tmin=16.0\tmax=21.0\tdisp=1.2\tstat=SD\tvalue=18.4\t"
                        "sex=Female\tstage=Adult\tby=A. Smith\tlocality=Finland\tsource=Original study\n"
                        "taxon=Vulpes vulpes\trank=Species\ttrait=tail length\tunit=cm\t"
                        "value=35.5\tlocality=Sweden\tsource=Jones, 2020\n"
                    ),
                    truncated=False,
                )
            ]

    artifact = _sample_artifact()
    extractor = DefaultExtractor(
        vllm=cast(VLLMService, _RecordingVLLM()),
        config=DefaultExtractorConfig(samples=0),
    )
    extracted = asyncio.run(extractor.extract(artifact))

    assert len(seen_calls) == 1
    assert seen_calls[0]["n"] == 1
    assert seen_calls[0]["temperature"] == 0.0
    assert seen_calls[0]["tail"] == [1, 2]

    reject_mismatched_ranges(extracted.observations, artifact)
    assert len(extracted.observations) == 2

    table_obs, text_obs = extracted.observations
    assert table_obs.verbatimTraitValue is not None
    assert table_obs.verbatimTraitValue.evidence[0].block_id == "p1-t0"
    assert table_obs.verbatimTraitValue.evidence[0].row == 1
    assert table_obs.verbatimTraitValue.evidence[0].column == 1
    assert isinstance(text_obs.references, Citation)
    assert text_obs.references.text == "Jones, 2020"

    assert extracted.bibliographicCitation == "Smith, 2026"
    ets = to_ets_dataset(extracted)
    assert ets.bibliographicCitation == "Smith, 2026"
    assert len(ets.rows) == 2
    assert ets.rows[0].verbatimScientificName == "Mus musculus"
    assert ets.rows[0].taxonRank == "species"
    assert ets.rows[0].measurementValue_min == "16.0"
    assert ets.rows[0].measurementValue_max == "21.0"
    assert ets.rows[0].dispersion == "1.2"
    assert ets.rows[0].statisticalMethod == "SD"
    assert ets.rows[0].sex == "female"
    assert ets.rows[0].lifeStage == "Adult"
    assert ets.rows[0].measurementDeterminedBy == "A. Smith"
    assert ets.rows[0].verbatimLocality == "Finland"
    assert ets.rows[0].references is None
    assert ets.rows[1].references == "Jones, 2020"


def test_gpu_consensus_voting_keeps_majority_and_drops_rare_hallucinations() -> None:
    good = (
        "=Smith, 2026\ttaxon=Vulpes vulpes\ttrait=tail length\tunit=cm\t"
        "value=35.5\tlocality=Sweden\tsource=Jones, 2020\n"
    )
    noisy = good + "taxon=Mus musculus\ttrait=Body mass\tunit=g\tvalue=18.4\n"

    class _VotingVLLM(StubVLLMService):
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
            assert n == 8
            assert temperature == 1.0
            assert min_p == 0.2
            return [
                *[CompletionSample(text=good, truncated=False) for _ in range(5)],
                *[CompletionSample(text=noisy, truncated=False) for _ in range(3)],
            ]

    artifact = _sample_artifact()
    extractor = DefaultExtractor(
        vllm=cast(VLLMService, _VotingVLLM()),
        config=DefaultExtractorConfig(samples=8, min_votes=5),
    )
    extracted = asyncio.run(extractor.extract(artifact))

    reject_mismatched_ranges(extracted.observations, artifact)
    assert len(extracted.observations) == 1
    assert extracted.observations[0].verbatimTraitValue is not None
    assert extracted.observations[0].verbatimTraitValue.text == "35.5"
    assert extracted.bibliographicCitation == "Smith, 2026"


def test_tight_context_window_shrinks_blocks_or_raises_extraction_failed() -> None:
    p1 = _text_block("b0", 0, ("Mus musculus body mass averaged 18.4 g. " * 25).strip())
    p2 = _text_block("b1", 1, ("Vulpes vulpes tail length averaged 35.5 cm. " * 25).strip())
    artifact = _artifact([p1, p2])

    class _ShortWindowVLLM(StubVLLMService):
        async def tokenize_chat(
            self,
            prompt: str,
            *,
            system_prompt: str | None = None,
            enable_thinking: bool = False,
        ) -> list[int]:
            del system_prompt, enable_thinking
            self.prompts.append(prompt)
            return [1] * max(1, len(prompt) // 4)

    shrinking = _ShortWindowVLLM(
        max_model_len=650,
        reply="=Study\ttaxon=Mus musculus\ttrait=body mass\tunit=g\tvalue=18.4\n",
    )
    extractor = DefaultExtractor(
        vllm=cast(VLLMService, shrinking),
        config=DefaultExtractorConfig(samples=0, block_chars=2_400),
    )
    extracted = asyncio.run(extractor.extract(artifact))
    assert len(extracted.observations) == 1
    assert len(shrinking.prompts) >= 3

    too_small = _ShortWindowVLLM(max_model_len=50)
    failing = DefaultExtractor(
        vllm=cast(VLLMService, too_small),
        config=DefaultExtractorConfig(samples=0, block_chars=1_000),
    )
    with pytest.raises(ExtractionFailedError, match="VLLMContextLengthError"):
        asyncio.run(failing.extract(artifact))


def test_truncated_and_looping_completion_recovers_complete_prefix() -> None:
    line = "taxon=Vulpes vulpes\ttrait=tail length\tunit=cm\tvalue=35.5"
    looped = "=Study\t" + line + "\n" + "\n".join([line] * 45) + "\ntaxon=Cut off"

    class _TruncatedVLLM(StubVLLMService):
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
            return [CompletionSample(text=looped, truncated=True)]

    artifact = _sample_artifact()
    extractor = DefaultExtractor(
        vllm=cast(VLLMService, _TruncatedVLLM()),
        config=DefaultExtractorConfig(samples=0),
    )
    extracted = asyncio.run(extractor.extract(artifact))
    reject_mismatched_ranges(extracted.observations, artifact)
    assert len(extracted.observations) == 1
    assert extracted.observations[0].verbatimTraitValue is not None
    assert extracted.observations[0].verbatimTraitValue.text == "35.5"


def test_mismatched_completion_count_raises_process_error() -> None:
    class _ShortBatchVLLM(StubVLLMService):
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
            del prompt_tokens, n, temperature, max_tokens, seed, min_p, top_p, timeout
            return [CompletionSample(text="", truncated=False)]

    extractor = DefaultExtractor(
        vllm=cast(VLLMService, _ShortBatchVLLM()),
        config=DefaultExtractorConfig(samples=8, min_votes=5),
    )
    with pytest.raises(ExtractorProcessError, match="expected 8"):
        asyncio.run(extractor.extract(_sample_artifact()))


def test_article_citation_keeps_the_first_non_empty_ref() -> None:
    assert article_citation([{"references": ""}, {"references": "  Smith, 2020"}]) == "Smith, 2020"
    assert (
        article_citation([{"references": "Smith, 2020"}, {"references": "Other, 2021"}])
        == "Smith, 2020"
    )
    assert article_citation([{}, {"taxon": "Mus"}]) is None


def test_article_citation_reads_the_first_ref_across_merged_blocks() -> None:
    """Per-block prompts reset ``ref``; the artifact keeps the first non-empty value."""
    first_block = [{"verbatimScientificName": "Mus musculus", "references": ""}]
    second_block = [{"references": "Jones et al., 2021", "verbatimScientificName": "Mus musculus"}]
    assert article_citation([*first_block, *second_block]) == "Jones et al., 2021"
