from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EXTRACTION_ARTIFACT_SCHEMA_VERSION: Literal["2"] = "2"

_CONFIG = ConfigDict(extra="forbid", hide_input_in_errors=True)


class TextRange(BaseModel):
    """Half-open character range in one parser block or table cell.

    ``start`` and ``end`` are Unicode code points, the same indexes as a Python
    ``str``. ``end`` is greater than ``start``. When ``row`` and ``column`` are
    set, the range slices the matching cell of a ``TableContent`` block.
    """

    model_config = _CONFIG

    block_id: str = Field(min_length=1)
    start: int
    end: int
    row: int | None = None
    column: int | None = None

    @model_validator(mode="after")
    def _ordered(self) -> "TextRange":
        if self.start < 0 or self.end <= self.start:
            raise ValueError("evidence range is empty or out of order")
        if (self.row is None) != (self.column is None):
            raise ValueError("row and column must both be set or both omitted")
        if self.row is not None and (self.row < 0 or self.column is None or self.column < 0):
            raise ValueError("table cell row and column must be non-negative")
        return self


class Citation(BaseModel):
    """Printed text. On a citation-only column, this text is the ETS value.

    A range list, when present, concatenates to ``text``.
    """

    model_config = _CONFIG

    kind: Literal["citation"] = "citation"
    text: str = Field(min_length=1)
    evidence: list[TextRange] = Field(min_length=1)


class Interpretation(BaseModel):
    """A value read from one citation. ``passage`` is that citation."""

    model_config = _CONFIG

    kind: Literal["interpretation"] = "interpretation"
    value: str = Field(min_length=1)
    passage: Citation


class Correction(BaseModel):
    """A narrow citation kept beside an interpretation.

    ``citation`` is the narrow printed token. The interpretation's passage is
    the wider text its value was read from.
    """

    model_config = _CONFIG

    kind: Literal["correction"] = "correction"
    citation: Citation
    interpretation: Interpretation


CitationOrInterpretation = Annotated[Citation | Interpretation, Field(discriminator="kind")]
CitationOrCorrection = Annotated[Citation | Correction, Field(discriminator="kind")]
CitationOrCorrectionOrInterpretation = Annotated[
    Citation | Correction | Interpretation, Field(discriminator="kind")
]


def stored_text(value: Citation | Interpretation) -> str:
    """The column text. An interpretation contributes its value, a citation its text."""
    if isinstance(value, Interpretation):
        return value.value
    return value.text


class Observation(BaseModel):
    """One measurement.

    A citation-only field is the printed token. A citation or correction is that
    token, or the token kept beside a reading of a wider phrase. A citation or
    interpretation is the printed token, or a value read from a wider phrase.
    ``basisOfRecord`` and ``aggregateMeasure`` are interpretations only. A paper
    does not print those tokens.

    The minimum, the maximum, and the dispersion are the numbers the paper
    printed, read with ``verbatimTraitUnit``. ``statisticalMethod`` is the
    phrase the paper printed, or empty.

    ``verbatimScientificName`` is the printed subject. It is omitted when the
    paper does not name one. ``scientificName``, ``traitValue``, and
    ``traitUnit`` are interpretations beside a verbatim citation. The
    interpretation is omitted when the printed token is already the value.
    An interpretation may be stored when its printed citation is absent.
    A consumer checks that citation when it needs the printed token.
    ``scientificName`` is the model's reading of the accepted name.
    ``traitUnit`` is the model's unit when the paper printed a different token,
    such as ``mm`` for ``millimetres``. ``traitValue`` stays empty until a
    trait list standardizes it.

    The artifact does not enforce a closed set of values. An interpretation's
    ``value`` is any non-empty string, including ``traitCode``. An extractor may
    constrain it, and the adapter decides what a value means.

    Every other column a paper can state is optional. An extractor leaves it null.
    """

    model_config = _CONFIG

    traitCode: Interpretation | None = None
    traitName: Interpretation | None = None
    verbatimTraitName: CitationOrInterpretation

    scientificName: Interpretation | None = None
    verbatimScientificName: Citation | None = None

    traitValue: Interpretation | None = None
    verbatimTraitValue: Citation | None = None

    traitUnit: Interpretation | None = None
    verbatimTraitUnit: Citation | None = None

    kingdom: CitationOrCorrection | None = None
    phylum: CitationOrCorrection | None = None
    taxonClass: CitationOrCorrection | None = None
    order: CitationOrCorrection | None = None
    family: CitationOrCorrection | None = None
    genus: CitationOrCorrection | None = None

    sex: CitationOrCorrection | None = None
    lifeStage: CitationOrCorrection | None = None
    age: CitationOrInterpretation | None = None
    morphotype: CitationOrCorrection | None = None

    basisOfRecord: Interpretation | None = None
    basisOfRecordDescription: CitationOrCorrection | None = None

    measurementMethod: CitationOrCorrection | None = None
    measurementResolution: CitationOrCorrection | None = None
    measurementRemarks: CitationOrCorrection | None = None
    measurementDeterminedBy: CitationOrCorrection | None = None
    measurementDeterminedDate: CitationOrInterpretation | None = None

    aggregateMeasure: Interpretation | None = None
    statisticalMethod: CitationOrCorrection | None = None
    individualCount: CitationOrInterpretation | None = None
    dispersion: CitationOrInterpretation | None = None
    measurementValueMin: CitationOrInterpretation | None = None
    measurementValueMax: CitationOrInterpretation | None = None
    measurementAccuracy: CitationOrCorrection | None = None

    occurrenceID: CitationOrInterpretation | None = None
    references: CitationOrCorrection | None = None

    eventID: CitationOrCorrection | None = None
    preparations: CitationOrCorrection | None = None
    samplingProtocol: CitationOrCorrection | None = None
    year: CitationOrInterpretation | None = None
    month: CitationOrInterpretation | None = None
    day: CitationOrInterpretation | None = None
    eventDate: CitationOrInterpretation | None = None
    locationID: CitationOrCorrection | None = None
    habitat: CitationOrCorrection | None = None
    decimalLongitude: CitationOrInterpretation | None = None
    decimalLatitude: CitationOrInterpretation | None = None
    elevation: CitationOrInterpretation | None = None
    geodeticDatum: CitationOrCorrection | None = None
    verbatimLocality: CitationOrCorrection | None = None
    country: CitationOrCorrection | None = None
    countryCode: CitationOrInterpretation | None = None
    occurrenceRemarks: CitationOrCorrection | None = None

    @model_validator(mode="after")
    def _has_a_value_or_a_range(self) -> Self:
        """A measurement is a printed value, or a printed minimum or maximum."""
        if self.verbatimTraitValue is None and (
            self.measurementValueMin is None and self.measurementValueMax is None
        ):
            raise ValueError("an observation needs a printed value or a range")
        return self


class ExtractionArtifact(BaseModel):
    """Versioned extraction result stored for a job.

    bibliographicCitation is the one field without evidence. An extractor that
    already has an article citation may store that string here. It stays null
    otherwise. Observation fields stay grounded.
    """

    model_config = _CONFIG

    schema_version: Literal["2"] = EXTRACTION_ARTIFACT_SCHEMA_VERSION
    extractor: str = Field(min_length=1)
    extractor_version: str = Field(min_length=1)
    bibliographicCitation: str | None = Field(
        default=None,
        description=(
            "Article citation supplied by the extractor, or null. "
            "Not grounded: the text has no evidence range in the parsed paper."
        ),
    )
    observations: list[Observation] = Field(default_factory=list)

    @field_validator("bibliographicCitation", mode="before")
    @classmethod
    def _blank_citation_is_null(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value
