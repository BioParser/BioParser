import pytest
from pydantic import ValidationError

from bioparser.extract.backend.default.schema import (
    BlockExtraction,
    BlockObservation,
    Extraction,
    ModelObservation,
)


def test_block_extraction_keeps_its_per_call_observation_cap() -> None:
    observation = BlockObservation(
        taxon="Mus musculus",
        trait_name="body mass",
        value="12.5",
        unit="g",
        quotation="12.5 g",
    )

    with pytest.raises(ValidationError):
        BlockExtraction(observations=[observation for _ in range(9)])


def test_block_observation_coerces_none_unit_to_empty_string() -> None:
    observation = BlockObservation.model_validate(
        {
            "taxon": "Mus musculus",
            "trait_name": "litter size",
            "value": 6,
            "unit": None,
            "quotation": "litter size 6",
        }
    )

    assert observation.value == "6"
    assert observation.unit == ""
    assert (
        BlockExtraction.model_json_schema()["$defs"]["BlockObservation"]["properties"]["unit"][
            "type"
        ]
        == "string"
    )


def test_document_extraction_allows_more_than_eight_observations_across_blocks() -> None:
    observations = [
        ModelObservation(
            taxon="Mus musculus",
            trait_name="body mass",
            value="12.5",
            unit="",
            evidence_block_id=f"b{index}",
            quotation="12.5",
        )
        for index in range(12)
    ]

    extracted = Extraction(observations=observations)
    assert len(extracted.observations) == 12
    assert all(item.unit is None for item in extracted.observations)
