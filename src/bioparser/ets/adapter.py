"""Assemble ETS rows from assessments. The quality rules live in assess."""

from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from bioparser.ets.assess import Assessment, assess
from bioparser.ets.models import EtsRow
from bioparser.ets.notices import format_warning
from bioparser.extract.models import ExtractionArtifact

DEFAULT_DATASET_AUTHOR: Final = "BioParser"


class EtsResult(BaseModel):
    """Dataset citation metadata and one row per observation, in the artifact's order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bibliographicCitation: str = Field(min_length=1)
    author: str = Field(min_length=1)
    rows: list[EtsRow]


def to_ets(
    artifact: ExtractionArtifact,
    *,
    bibliographic_citation: str,
    author: str = DEFAULT_DATASET_AUTHOR,
) -> EtsResult:
    """Map one stored artifact to ETS v0.10 dataset metadata and rows.

    ``bibliographicCitation`` records the source paper once on the dataset, and
    ``author`` records the dataset author (defaulting to ``BioParser``). Each row's
    ``references`` records only an external source cited by the paper for that value,
    staying ``None`` when the paper itself produced the measurement. ``measurementID``
    counts the rows starting at 1 in the artifact's observation order, which is not
    modified.
    """
    if not bibliographic_citation.strip():
        raise ValueError("bibliographicCitation is empty")
    if not author.strip():
        raise ValueError("author is empty")
    rows: list[EtsRow] = []
    for observation in artifact.observations:
        rows.append(
            _row(
                assess(observation),
                measurement_id=str(len(rows) + 1),
            )
        )
    return EtsResult(
        bibliographicCitation=bibliographic_citation,
        author=author,
        rows=rows,
    )


def _row(
    verdict: Assessment,
    *,
    measurement_id: str,
) -> EtsRow:
    return EtsRow.model_validate(
        {
            "verbatimTraitName": verdict.cited["verbatimTraitName"],
            "scientificName": verdict.scientific_name,
            "verbatimScientificName": verdict.cited["verbatimScientificName"],
            "traitValue": verdict.trait_value,
            "verbatimTraitValue": verdict.cited["verbatimTraitValue"],
            "traitUnit": verdict.trait_unit,
            "verbatimTraitUnit": verdict.cited["verbatimTraitUnit"],
            "taxonRank": verdict.taxon_rank,
            "kingdom": verdict.cited["kingdom"],
            "phylum": verdict.cited["phylum"],
            "class": verdict.cited["class"],
            "order": verdict.cited["order"],
            "family": verdict.cited["family"],
            "genus": verdict.cited["genus"],
            "sex": verdict.sex,
            "lifeStage": verdict.cited["lifeStage"],
            "age": verdict.age,
            "morphotype": verdict.cited["morphotype"],
            "basisOfRecord": verdict.basis_of_record,
            "basisOfRecordDescription": verdict.cited["basisOfRecordDescription"],
            "measurementMethod": verdict.cited["measurementMethod"],
            "measurementResolution": verdict.cited["measurementResolution"],
            "measurementRemarks": verdict.cited["measurementRemarks"],
            "measurementDeterminedBy": verdict.cited["measurementDeterminedBy"],
            "measurementDeterminedDate": verdict.measurement_determined_date,
            "aggregateMeasure": verdict.aggregate_measure,
            "statisticalMethod": verdict.cited["statisticalMethod"],
            "individualCount": verdict.individual_count,
            "dispersion": verdict.dispersion,
            "measurementValue_min": verdict.measurement_value_min,
            "measurementValue_max": verdict.measurement_value_max,
            "measurementAccuracy": verdict.cited["measurementAccuracy"],
            "occurrenceID": verdict.occurrence_id,
            "eventID": verdict.cited["eventID"],
            "preparations": verdict.cited["preparations"],
            "samplingProtocol": verdict.cited["samplingProtocol"],
            "year": verdict.year,
            "month": verdict.month,
            "day": verdict.day,
            "eventDate": verdict.event_date,
            "locationID": verdict.cited["locationID"],
            "habitat": verdict.cited["habitat"],
            "decimalLongitude": verdict.decimal_longitude,
            "decimalLatitude": verdict.decimal_latitude,
            "elevation": verdict.elevation,
            "geodeticDatum": verdict.cited["geodeticDatum"],
            "verbatimLocality": verdict.cited["verbatimLocality"],
            "country": verdict.cited["country"],
            "countryCode": verdict.country_code,
            "occurrenceRemarks": verdict.cited["occurrenceRemarks"],
            "measurementID": measurement_id,
            "warnings": " | ".join(format_warning(warning) for warning in verdict.warnings),
            "references": verdict.cited["references"],
        }
    )
