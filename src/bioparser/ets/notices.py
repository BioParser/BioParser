"""Why a stored field did not become the ETS column."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

# Free-text columns copied onto the row. taxonClass is written as class.
TextField = Literal[
    "verbatimScientificName",
    "verbatimTraitValue",
    "verbatimTraitUnit",
    "verbatimTraitName",
    "kingdom",
    "phylum",
    "class",
    "order",
    "family",
    "genus",
    "lifeStage",
    "morphotype",
    "basisOfRecordDescription",
    "measurementMethod",
    "measurementResolution",
    "measurementRemarks",
    "measurementDeterminedBy",
    "statisticalMethod",
    "measurementAccuracy",
    "eventID",
    "preparations",
    "samplingProtocol",
    "locationID",
    "habitat",
    "geodeticDatum",
    "verbatimLocality",
    "country",
    "occurrenceRemarks",
    "references",
]
NumericField = Literal[
    "individualCount",
    "age",
    "measurementValue_min",
    "measurementValue_max",
    "dispersion",
    "year",
    "month",
    "day",
    "decimalLongitude",
    "decimalLatitude",
    "elevation",
]
DateField = Literal["measurementDeterminedDate", "eventDate"]


class OutOfRange(BaseModel):
    """A printed number outside the range of its column."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["out_of_range"] = "out_of_range"
    field: Literal[
        "year",
        "month",
        "day",
        "decimalLongitude",
        "decimalLatitude",
        "individualCount",
        "dispersion",
    ]


class NotNumeric(BaseModel):
    """Text in a numeric column."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["not_numeric"] = "not_numeric"
    field: NumericField


class NotVerified(BaseModel):
    """A model-read scientific name, article-derived trait name, or inferred rank without thesaurus/taxonomy confirmation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["not_verified"] = "not_verified"
    field: Literal["scientificName", "taxonRank", "traitName"] = "scientificName"


class NotInVocabulary(BaseModel):
    """A stored token outside the list for that field."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["not_in_vocabulary"] = "not_in_vocabulary"
    field: Literal[
        "sex",
        "basisOfRecord",
        "aggregateMeasure",
        "countryCode",
    ]


class BoundsReversed(BaseModel):
    """The printed minimum is greater than the printed maximum. Both are kept."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["bounds_reversed"] = "bounds_reversed"
    field: Literal["measurementValue_min,measurementValue_max"] = (
        "measurementValue_min,measurementValue_max"
    )


class NotADate(BaseModel):
    """A printed date that is not a calendar day."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["not_a_date"] = "not_a_date"
    field: DateField


class NotACalendarDay(BaseModel):
    """Year, month, and day together are not one calendar day."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["not_a_date"] = "not_a_date"
    field: Literal["year,month,day"] = "year,month,day"


class AmbiguousDate(BaseModel):
    """A numeric date whose day and month order is ambiguous."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["ambiguous_date"] = "ambiguous_date"
    field: DateField


class DateMismatch(BaseModel):
    """A stored date part disagrees with eventDate. The stored value is kept."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["date_mismatch"] = "date_mismatch"
    field: Literal["year", "month", "day"]


Notice = (
    NotNumeric
    | OutOfRange
    | NotVerified
    | NotInVocabulary
    | NotADate
    | AmbiguousDate
    | NotACalendarDay
    | BoundsReversed
    | DateMismatch
)


def format_warning(notice: Notice) -> str:
    """The ETS warnings column is one character string. This is one code in it."""
    return f"{notice.kind}:{notice.field}"
