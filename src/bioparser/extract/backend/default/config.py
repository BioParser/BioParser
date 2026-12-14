"""Configuration for the default (b4v6) extraction backend."""

from __future__ import annotations

from dataclasses import dataclass

from bioparser.extract.backend.default.blocks import DEFAULT_BLOCK_CHARS


@dataclass(frozen=True, slots=True)
class DefaultExtractorConfig:
    """Inference and voting settings for ``DefaultExtractor``.

    Defaults use 8 sampled passes with 5-vote consensus (GPU path).
    Set ``samples=0`` for the single-pass greedy CPU fast path.
    """

    samples: int = 8
    min_votes: int = 5
    decision_threshold: float = 0.75
    temperature: float = 1.0
    min_p: float = 0.2
    top_p: float = 1.0
    max_new_tokens: int = 20_000
    block_chars: int = DEFAULT_BLOCK_CHARS
    doc_header: bool = True
    seed: int = 1
    max_concurrency: int = 4

    def __post_init__(self) -> None:
        if self.samples < 0:
            raise ValueError("samples must be >= 0")
        if self.samples > 0 and not 1 <= self.min_votes <= self.samples:
            raise ValueError(f"min_votes must be between 1 and {self.samples}")
        if not 0.0 <= self.decision_threshold <= 1.0:
            raise ValueError("decision_threshold must be between 0 and 1")
        if self.temperature < 0.0:
            raise ValueError("temperature must be >= 0")
        if not 0.0 <= self.min_p <= 1.0:
            raise ValueError("min_p must be between 0 and 1")
        if not 0.0 < self.top_p <= 1.0:
            raise ValueError("top_p must be in (0, 1]")
        if self.max_new_tokens < 1:
            raise ValueError("max_new_tokens must be >= 1")
        if self.block_chars < 1_000:
            raise ValueError("block_chars must be >= 1000")
        if not 1 <= self.max_concurrency <= 64:
            raise ValueError("max_concurrency must be between 1 and 64")
