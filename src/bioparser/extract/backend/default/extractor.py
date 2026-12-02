from __future__ import annotations

import logging
from dataclasses import dataclass, field

from bioparser.extract.backend.default.config import DefaultExtractorConfig
from bioparser.extract.backend.default.locate import cited_observations
from bioparser.extract.backend.default.schema import (
    BlockExtraction,
    Extraction,
    ModelObservation,
)
from bioparser.extract.errors import ExtractionFailedError, ExtractorProcessError
from bioparser.extract.models import ExtractionArtifact
from bioparser.extractor_names import DEFAULT_EXTRACTOR_NAME, EXTRACTOR_VERSIONS
from bioparser.jobs import JobState
from bioparser.parser.models import BlockRole, ParserArtifact, TextContent
from bioparser.services.vllm import VLLMService
from bioparser.services.vllm.vllm import (
    VLLMContextLengthError,
    VLLMError,
    VLLMRequestRejectedError,
    VLLMSchemaError,
    VLLMTruncatedError,
)

LOGGER = logging.getLogger(__name__)

# Dropping references to cut tokens
SKIP_ROLES = frozenset({BlockRole.REFERENCE, BlockRole.HEADER, BlockRole.FOOTER})

# Cut a block at most this many times after it hits the token limit. Then fail the job.
_MAX_SPLITS = 3

# TODO: Change SYSTEM_PROMPT for ETS
SYSTEM_PROMPT = """You extract mammal trait measurements stated explicitly in the text.

For every measurement in the text, copy the EXACT words and numbers as printed (never paraphrase, normalize, or fix spelling):
- quotation: the exact sentence from the text containing that measurement, copied verbatim.
- taxon: the exact organism or species name as printed in quotation.
- trait_name: the exact word or phrase in quotation naming the measured trait (copy verbatim; do not substitute a synonym).
- value: the exact printed number token (e.g. "12.5", "1,234", "2,5"). Do not convert or include letters.
- unit: the exact printed unit token immediately after or next to value (e.g. "g", "kg", "mm", "cm", "m"). Leave empty only if no unit is printed.

Every extracted field must appear verbatim inside quotation. Extract every measurement even when one sentence mentions multiple traits or species. If there are no measurements, return an empty observations list."""


@dataclass(frozen=True, slots=True)
class Prompt:
    """Text sent to the model, and the block slice that text came from."""

    text: str
    blocks: dict[str, str]


@dataclass(frozen=True, slots=True)
class ModelResult:
    """All per-block prompts shown to the model and the combined payload it returned."""

    output: Extraction
    prompts: list[Prompt]


def eligible_blocks(artifact: ParserArtifact) -> list[tuple[str, str]]:
    """Text blocks that could contain a measurement (both letters and digits).

    References, headers, footers, and tables are omitted.
    """
    eligible: list[tuple[str, str]] = []
    for page in artifact.pages:
        for block in page.blocks:
            if block.role in SKIP_ROLES:
                continue
            if not isinstance(block.content, TextContent):
                continue  # demo: text only. Tables need their own prompt?
            text = block.content.text.strip()
            if not text:
                continue
            if not (any(ch.isalpha() for ch in text) and any(ch.isdigit() for ch in text)):
                continue
            eligible.append((block.block_id, text))
    return eligible


def _split_once(text: str) -> tuple[str, str] | None:
    """Split ``text`` into two smaller pieces near the midpoint on whitespace."""
    if " " not in text.strip():
        return None
    mid = len(text) // 2
    cut = text.rfind(" ", 0, mid + 1)
    if cut <= 0:
        cut = text.find(" ")
    if cut <= 0 or cut >= len(text) - 1:
        return None
    left = text[:cut].strip()
    right = text[cut + 1 :].strip()
    if not left or not right:
        return None
    return left, right


async def block_prompts(artifact: ParserArtifact, *, vllm: VLLMService) -> list[Prompt]:
    """Build one prompt per eligible block piece that fits in the context window."""
    prompts: list[Prompt] = []
    for block_id, text in eligible_blocks(artifact):
        queue = [text]
        while queue:
            piece = queue.pop(0)
            kept = await vllm.fit_prefix([piece], system_prompt=SYSTEM_PROMPT)
            if kept > 0:
                prompts.append(Prompt(text=piece, blocks={block_id: piece}))
                continue
            split = _split_once(piece)
            if split is None:
                raise VLLMContextLengthError("the prompt does not fit in the context window")
            left, right = split
            queue[:0] = [left, right]
    return prompts


async def extract_observations(
    vllm: VLLMService,
    artifact: ParserArtifact,
) -> ModelResult:
    prompts = await block_prompts(artifact, vllm=vllm)
    if not prompts:
        return ModelResult(output=Extraction(), prompts=[])

    observations: list[ModelObservation] = []
    for prompt in prompts:
        block_id, piece_text = next(iter(prompt.blocks.items()))
        queue: list[tuple[str, int]] = [(piece_text, 0)]
        while queue:
            piece, depth = queue.pop(0)
            try:
                parsed = await vllm.generate_model(
                    piece,
                    BlockExtraction,
                    system_prompt=SYSTEM_PROMPT,
                )
            except VLLMTruncatedError:
                split = _split_once(piece) if depth < _MAX_SPLITS else None
                if split is None:
                    raise
                LOGGER.warning("extraction split a block piece that ran to the token limit")
                queue[:0] = [(split[0], depth + 1), (split[1], depth + 1)]
                continue

            for item in parsed.observations:
                observations.append(
                    ModelObservation(
                        taxon=item.taxon,
                        trait_name=item.trait_name,
                        value=item.value,
                        unit=item.unit.strip() or None,
                        evidence_block_id=block_id,
                        quotation=item.quotation,
                    )
                )
    return ModelResult(output=Extraction(observations=observations), prompts=prompts)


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
            result = await extract_observations(self.vllm, artifact)
            return ExtractionArtifact(
                extractor=DEFAULT_EXTRACTOR_NAME,
                extractor_version=EXTRACTOR_VERSIONS[DEFAULT_EXTRACTOR_NAME],
                observations=cited_observations(result.output, artifact),
            )
        except VLLMSchemaError as exc:
            raise ExtractionFailedError(str(exc)) from exc
        except (VLLMTruncatedError, VLLMRequestRejectedError) as exc:
            raise ExtractionFailedError(f"vLLM could not answer: {type(exc).__name__}") from exc
        except VLLMError as exc:
            raise ExtractorProcessError(str(exc)) from exc
