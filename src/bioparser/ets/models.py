"""One ETS v0.10 measurement row.

Dataset metadata (such as ``bibliographicCitation`` and ``author``), the traitlist, and
the Biodiversity Exploratories extension are not columns of a measurement, so they are
recorded on ``EtsResult`` rather than repeated per row. Evidence is not an ETS term. The
artifact trait code is not a column.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from bioparser.ets.numbers import canonical_decimal
from bioparser.ets.vocab import BasisOfRecord

_MEASUREMENT_ID = re.compile(r"^[1-9]\d*$")


class EtsRow(BaseModel):
    """ETS row after mapping and curator cell overrides.

    ETS v0.10 core, taxon, measurement-or-fact, and occurrence columns. The order
    follows the stored observation. Columns the artifact does not store sit beside the
    field they belong with. Columns are optional strings unless ETS names a closed
    vocabulary; curator edits and API responses use this shape with no cross-field rules.
    """

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        serialize_by_alias=True,
    )

    # Optional thesaurus identifier.
    traitID: str | None = None
    # A trait list fills this.
    traitName: str | None = None
    verbatimTraitName: str | None = None

    # Accepted name. A taxonomy hit fills this with taxonID. A model reading fills it alone.
    scientificName: str | None = None
    # Printed subject. Absent when the paper does not name one.
    verbatimScientificName: str | None = None
    taxonID: str | None = None

    # The trait list fills the value and the unit. The verbatim fields are printed.
    traitValue: str | None = None
    verbatimTraitValue: str | None = None
    traitUnit: str | None = None
    verbatimTraitUnit: str | None = None

    # Classification.
    taxonRank: str | None = None
    kingdom: str | None = None
    phylum: str | None = None
    taxonClass: str | None = Field(default=None, alias="class")
    order: str | None = None
    family: str | None = None
    genus: str | None = None

    # The organism.
    sex: str | None = None
    lifeStage: str | None = None
    age: str | None = None
    morphotype: str | None = None

    # Where the measurement came from.
    basisOfRecord: BasisOfRecord | None = None
    basisOfRecordDescription: str | None = None

    # How the value was measured.
    measurementMethod: str | None = None
    measurementResolution: str | None = None
    measurementRemarks: str | None = None
    measurementDeterminedBy: str | None = None
    measurementDeterminedDate: str | None = None

    # Repeated or grouped measurements.
    aggregateMeasure: Literal["TRUE", "FALSE"] | None = None
    statisticalMethod: str | None = None
    # No default. ETS says "Defaults to 1" and "Defaults to 0". A missing value is
    # empty, because a default would state something the paper did not say.
    individualCount: str | None = None
    dispersion: str | None = None
    measurementValue_min: str | None = None
    measurementValue_max: str | None = None
    measurementAccuracy: str | None = None

    # measurementID is assigned for this response.
    measurementID: str = ""
    occurrenceID: str | None = None
    warnings: str = ""
    references: str | None = None

    # Where and when the organism was recorded.
    eventID: str | None = None
    preparations: str | None = None
    samplingProtocol: str | None = None
    year: str | None = None
    month: str | None = None
    day: str | None = None
    eventDate: str | None = None
    locationID: str | None = None
    habitat: str | None = None
    decimalLongitude: str | None = None
    decimalLatitude: str | None = None
    elevation: str | None = None
    geodeticDatum: str | None = None
    verbatimLocality: str | None = None
    country: str | None = None
    countryCode: str | None = None
    occurrenceRemarks: str | None = None


class CanonicalEtsRow(BaseModel):
    """ETS v0.10 row produced by mapping one observation.

    The order follows the stored observation. Columns the artifact does not store sit
    beside the field they belong with. Cross-field standardization rules apply here,
    not on :class:`EtsRow` after edits.
    """

    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        populate_by_name=True,
        serialize_by_alias=True,
    )

    # Optional thesaurus identifier.
    traitID: str | None = None
    # A trait list fills this.
    traitName: str | None = None
    verbatimTraitName: str = Field(min_length=1)

    # Accepted name. A taxonomy hit fills this with taxonID. A model reading fills it alone.
    scientificName: str | None = None
    # Printed subject. Absent when the paper does not name one.
    verbatimScientificName: Annotated[str, Field(min_length=1)] | None = None
    taxonID: str | None = None

    # The trait list fills the value and the unit. The verbatim fields are printed.
    traitValue: str | None = None
    verbatimTraitValue: str | None = None
    traitUnit: str | None = None
    verbatimTraitUnit: str | None = None

    # Classification.
    taxonRank: str | None = None
    kingdom: str | None = None
    phylum: str | None = None
    taxonClass: str | None = Field(default=None, alias="class")
    order: str | None = None
    family: str | None = None
    genus: str | None = None

    # The organism.
    sex: str | None = None
    lifeStage: str | None = None
    age: str | None = None
    morphotype: str | None = None

    # Where the measurement came from.
    basisOfRecord: BasisOfRecord | None = None
    basisOfRecordDescription: str | None = None

    # How the value was measured.
    measurementMethod: str | None = None
    measurementResolution: str | None = None
    measurementRemarks: str | None = None
    measurementDeterminedBy: str | None = None
    measurementDeterminedDate: str | None = None

    # Repeated or grouped measurements.
    aggregateMeasure: bool | None = None
    statisticalMethod: str | None = None
    # No default. ETS says "Defaults to 1" and "Defaults to 0". A missing value is
    # empty, because a default would state something the paper did not say.
    individualCount: str | None = None
    dispersion: str | None = None
    measurementValue_min: str | None = None
    measurementValue_max: str | None = None
    measurementAccuracy: str | None = None

    # measurementID is assigned for this response.
    measurementID: str
    occurrenceID: str | None = None
    warnings: str
    references: Annotated[str, Field(min_length=1)] | None = None

    # Where and when the organism was recorded.
    eventID: str | None = None
    preparations: str | None = None
    samplingProtocol: str | None = None
    year: str | None = None
    month: str | None = None
    day: str | None = None
    eventDate: str | None = None
    locationID: str | None = None
    habitat: str | None = None
    decimalLongitude: str | None = None
    decimalLatitude: str | None = None
    elevation: str | None = None
    geodeticDatum: str | None = None
    verbatimLocality: str | None = None
    country: str | None = None
    countryCode: str | None = None
    occurrenceRemarks: str | None = None

    @model_validator(mode="after")
    def _taxon_id_has_a_name(self) -> Self:
        """A taxonomy identifier names the accepted taxon. A name can stand alone."""
        if self.taxonID is not None and self.scientificName is None:
            raise ValueError("taxonID needs a scientificName")
        return self

    @model_validator(mode="after")
    def _trait_fields_are_one_standardization(self) -> Self:
        """A trait list fills the identifier, name, and value together.

        An article-derived ``traitName`` may stand alone (with ``not_verified:traitName``)
        when no trait list standardization is present. Whenever ``traitID`` or ``traitValue``
        is set, all three of ``traitID``, ``traitName``, and ``traitValue`` are filled together.
        A unit belongs to that value, and the value is then a positive decimal.
        """
        if self.traitID is not None or self.traitValue is not None:
            named = (self.traitID, self.traitName, self.traitValue)
            if not all(field is not None for field in named):
                raise ValueError("traitID, traitName, and traitValue are filled together")
        value = self.traitValue
        if self.traitUnit is not None and (value is None or canonical_decimal(value) != value):
            raise ValueError("traitValue is not a positive decimal in the trait unit")
        return self

    @field_validator("measurementID")
    @classmethod
    def _measurement_id_is_a_decimal_string(cls, value: str) -> str:
        if _MEASUREMENT_ID.fullmatch(value) is None:
            raise ValueError("measurementID is not a decimal integer string")
        return value


_ETS_FIELD_NAMES: tuple[str, ...] = tuple(EtsRow.model_fields)


def ets_row_from_canonical(row: CanonicalEtsRow) -> EtsRow:
    """Map a validated :class:`CanonicalEtsRow` to an :class:`EtsRow` without re-validating."""
    values: dict[str, object] = {name: getattr(row, name) for name in _ETS_FIELD_NAMES}
    aggregate = row.aggregateMeasure
    if aggregate is True:
        values["aggregateMeasure"] = "TRUE"
    elif aggregate is False:
        values["aggregateMeasure"] = "FALSE"
    else:
        values["aggregateMeasure"] = None
    return EtsRow.model_construct(_fields_set=set(_ETS_FIELD_NAMES), **values)
