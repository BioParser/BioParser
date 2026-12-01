import math

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _BaseObservation(BaseModel):
    """Shared fields and value coercion for default-extractor observations."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    taxon: str = Field(min_length=1, max_length=120)
    trait_name: str = Field(min_length=1, max_length=120)
    value: str = Field(min_length=1, max_length=80)
    quotation: str = Field(min_length=1, max_length=1000)

    @field_validator("value", mode="before")
    @classmethod
    def _coerce_value_str(cls, v: object) -> str:
        if isinstance(v, int) and not isinstance(v, bool):
            return str(v)
        if isinstance(v, float):
            if not math.isfinite(v):
                raise ValueError("value must be finite")
            return str(v)
        if isinstance(v, str):
            return v
        raise ValueError(f"expected string or number, got {type(v).__name__}")


class BlockObservation(_BaseObservation):
    """One measurement returned by the model for a single block.

    ``unit`` stays a non-nullable string (``""`` when absent) so guided JSON
    decoding does not steer small models toward ``null`` on every measurement.
    """

    unit: str = Field(default="", max_length=80)

    @field_validator("unit", mode="before")
    @classmethod
    def _coerce_none_unit(cls, v: object) -> object:
        return "" if v is None else v


class BlockExtraction(BaseModel):
    """Per-block guided-decoding payload for this backend."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    # 8 * ~70 tokens = ~560 tokens; raise --max-model-len before raising this.
    # Guided-decoding support for maxItems is uneven, so treat this as a
    # post-parse cap rather than a generation constraint.
    observations: list[BlockObservation] = Field(default_factory=list, max_length=8)


class ModelObservation(_BaseObservation):
    """One measurement pinned to a source block for citation locating.

    The length caps are defence in depth behind max_tokens and are deliberately
    generous: exceeding one fails the whole extraction, not just the offending
    observation.
    """

    unit: str | None = Field(default=None, min_length=1, max_length=80)
    evidence_block_id: str = Field(min_length=1, max_length=80)

    @field_validator("unit", mode="before")
    @classmethod
    def _normalize_empty_unit(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        return v


class Extraction(BaseModel):
    """Combined observations collected across a paper's eligible blocks."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    observations: list[ModelObservation] = Field(default_factory=list)
