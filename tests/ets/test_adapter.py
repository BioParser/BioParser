import pytest
from pydantic import ValidationError

from bioparser.ets.adapter import DEFAULT_DATASET_AUTHOR, to_canonical_ets_rows, to_ets_dataset
from bioparser.ets.assess import Assessment, assess
from bioparser.ets.dates import parse_date
from bioparser.ets.models import CanonicalEtsRow
from bioparser.ets.notices import NotNumeric
from bioparser.extract.models import (
    Citation,
    Correction,
    ExtractionArtifact,
    Interpretation,
    Observation,
    TextRange,
)

_DOCUMENT_ID = "abc123"


def _cited(text: str, *, start: int = 0) -> Citation:
    return Citation(
        text=text, evidence=[TextRange(block_id="b0", start=start, end=start + len(text))]
    )


def _read(value: str, passage: str, *, start: int) -> Interpretation:
    return Interpretation(value=value, passage=_cited(passage, start=start))


def _observation(**changes: object) -> Observation:
    observation = Observation(
        traitCode=_read("body_mass", "body mass", start=10),
        verbatimTraitName=_cited("body mass", start=10),
        verbatimScientificName=_cited("M. musculus", start=0),
        verbatimTraitValue=_cited("12.5", start=20),
        verbatimTraitUnit=_cited("kg", start=25),
        individualCount=_cited("25", start=30),
    )
    if not changes:
        return observation
    return observation.model_copy(update=changes)


def _artifact(
    *observations: Observation, bibliographic_citation: str | None = None
) -> ExtractionArtifact:
    return ExtractionArtifact(
        extractor="default",
        extractor_version="1",
        observations=list(observations),
        bibliographicCitation=bibliographic_citation,
    )


def _row(**changes: object) -> CanonicalEtsRow:
    values: dict[str, object] = {
        "verbatimScientificName": "Mus musculus",
        "verbatimTraitName": "body mass",
        "verbatimTraitValue": "12.5",
        "verbatimTraitUnit": "kg",
        "references": None,
        "measurementID": "1",
        "basisOfRecord": "literatureData",
        "warnings": "",
    }
    values.update(changes)
    return CanonicalEtsRow.model_validate(values)


def test_a_located_observation_becomes_one_ets_row() -> None:
    observation = _observation()
    artifact = _artifact(observation, bibliographic_citation=_DOCUMENT_ID)
    before = artifact.model_dump()

    result = to_ets_dataset(artifact)

    assert artifact.model_dump() == before
    assert result.bibliographicCitation == _DOCUMENT_ID
    assert result.author == DEFAULT_DATASET_AUTHOR == "BioParser"
    assert len(result.rows) == 1
    row = result.rows[0]
    dumped = row.model_dump()
    assert dumped["traitValue"] is None
    assert dumped["traitUnit"] is None
    assert dumped["verbatimTraitValue"] == "12.5"
    assert dumped["verbatimTraitUnit"] == "kg"
    assert dumped["scientificName"] is None
    assert dumped["verbatimScientificName"] == "M. musculus"
    assert dumped["taxonID"] is None
    assert dumped["traitName"] is None
    assert dumped["traitID"] is None
    assert dumped["basisOfRecord"] is None
    assert dumped["references"] is None
    assert dumped["measurementID"] == "1"
    assert dumped["occurrenceID"] is None
    assert dumped["individualCount"] == "25"
    assert dumped["measurementValue_min"] is None
    assert dumped["dispersion"] is None
    assert dumped["warnings"] == "not_verified:taxonRank"
    assert "evidence" not in dumped
    assert "trait" not in dumped
    aliases = {field.alias or name for name, field in CanonicalEtsRow.model_fields.items()}
    assert set(dumped) == aliases


def test_a_measurement_without_a_printed_name_is_a_row() -> None:
    data = _observation().model_dump()
    del data["verbatimScientificName"]
    observation = Observation.model_validate(data)
    artifact = ExtractionArtifact.model_validate(_artifact(observation).model_dump())

    row = to_canonical_ets_rows(artifact)[0]

    assert row.verbatimScientificName is None
    assert row.verbatimTraitName == "body mass"
    assert row.verbatimTraitValue == "12.5"
    with pytest.raises(ValidationError):
        CanonicalEtsRow.model_validate(row.model_dump() | {"verbatimScientificName": ""})


def test_a_stored_name_is_copied_and_not_verified() -> None:
    """The model's name is the column until a taxonomy hit replaces it."""
    observation = _observation(scientificName=_read("Mus musculus", "M. musculus", start=0))

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.scientificName == "Mus musculus"
    assert row.taxonID is None
    assert row.verbatimScientificName == "M. musculus"
    assert row.warnings == "not_verified:scientificName | not_verified:taxonRank"


def test_a_stored_trait_part_does_not_fill_the_standardized_value() -> None:
    """A trait list fills the standardized value. A stored unit is copied unverified."""
    stored = _observation(
        traitValue=_read("13", "12.5 kg", start=20),
        traitUnit=_read("kg", "12.5 kg", start=20),
    )

    row = to_canonical_ets_rows(_artifact(stored))[0]

    assert row.traitValue is None
    assert row.traitID is None
    assert row.traitUnit == "kg"
    assert "not_verified:traitUnit" in row.warnings
    assert row.verbatimTraitValue == "12.5"
    assert row.verbatimTraitUnit == "kg"


def test_a_correction_supplies_the_column_and_the_citation_stays_stored() -> None:
    observation = _observation(
        lifeStage=Correction(
            citation=_cited("juv.", start=50),
            interpretation=_read("juvenile", "juvenile males", start=50),
        )
    )
    before = observation.lifeStage

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.lifeStage == "juvenile"
    assert observation.lifeStage == before
    assert isinstance(before, Correction)
    assert before.citation.text == "juv."


def test_a_printed_value_is_kept_as_printed() -> None:
    observation = _observation(
        traitCode=_read("tail_length", "tail", start=10),
        verbatimTraitValue=_cited("2", start=20),
        verbatimTraitUnit=_cited("cm", start=25),
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.traitValue is None
    assert row.traitUnit is None
    assert row.verbatimTraitValue == "2"
    assert row.verbatimTraitUnit == "cm"
    assert row.traitName is None


def test_basis_and_aggregate_are_read_from_a_passage() -> None:
    observation = _observation(
        basisOfRecord=_read("FossilSpecimen", "fossil", start=50),
        aggregateMeasure=_read("TRUE", "mean of 12", start=60),
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.basisOfRecord == "FossilSpecimen"
    assert row.aggregateMeasure is True


def test_sex_tries_the_reading_before_the_printed_word() -> None:
    preferred = _observation(
        sex=Correction(
            citation=_cited("males", start=70),
            interpretation=_read("male", "males", start=70),
        )
    )
    fallback = _observation(
        sex=Correction(
            citation=_cited("male", start=70),
            interpretation=_read("M", "male", start=70),
        )
    )

    preferred_row = to_canonical_ets_rows(_artifact(preferred))[0]
    fallback_row = to_canonical_ets_rows(_artifact(fallback))[0]

    assert preferred_row.sex == "male"
    assert preferred_row.warnings == "not_verified:taxonRank"
    assert fallback_row.sex == "male"
    assert fallback_row.warnings == "not_verified:taxonRank"


def test_a_country_code_is_written_in_uppercase() -> None:
    observation = _observation(countryCode=_cited("de", start=100))

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.countryCode == "DE"
    assert "not_in_vocabulary:countryCode" not in row.warnings


def test_an_occurrence_id_can_be_read_from_a_wider_phrase() -> None:
    observation = _observation(occurrenceID=_read("145732", "FMNH 145732", start=70))

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.occurrenceID == "145732"
    assert row.taxonRank == "species"


def test_a_vocabulary_miss_leaves_the_column_empty() -> None:
    observation = _observation(
        sex=_cited("M", start=70),
        basisOfRecord=_read("fossil", "fossil", start=50),
        aggregateMeasure=_read("yes", "mean of 12", start=60),
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.sex == "M"
    assert row.basisOfRecord is None
    assert row.aggregateMeasure is None
    assert "not_in_vocabulary:sex" in row.warnings
    assert "not_in_vocabulary:basisOfRecord" in row.warnings
    assert "not_in_vocabulary:aggregateMeasure" in row.warnings


def test_a_paper_can_state_occurrence_place_and_time() -> None:
    observation = _observation(
        occurrenceID=_cited("FMNH 145732", start=70),
        year=_read("1963", "collected in 1963", start=80),
        countryCode=_read("DE", "Germany", start=100),
        eventDate=_cited("8 Mar 1963", start=110),
        measurementDeterminedDate=_cited("March 8, 1963", start=140),
        month=_cited("13", start=130),
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.occurrenceID == "FMNH 145732"
    assert row.year == "1963"
    assert row.countryCode == "DE"
    assert row.eventDate == "1963-03-08"
    assert row.measurementDeterminedDate == "1963-03-08"
    assert row.month == "13"
    assert "out_of_range:month" in row.warnings


def test_a_numeric_date_is_kept_when_one_number_cannot_be_a_month() -> None:
    assert parse_date("13/03/1963") == "1963-03-13"
    assert parse_date("03/13/1963") == "1963-03-13"
    assert parse_date("13.03.1963") == "1963-03-13"
    assert parse_date("03.13.1963") == "1963-03-13"
    assert parse_date("29.02.1964") == "1964-02-29"
    assert parse_date("1963.03.08") == "1963-03-08"
    assert parse_date("08/03/1963") is None
    assert parse_date("08.03.1963") is None
    assert parse_date("13/13/1963") is None
    assert parse_date("31/04/1963") is None
    assert parse_date("29/02/1963") is None
    assert parse_date("29.02.1963") is None
    assert parse_date("8 Mar 63") is None
    assert parse_date("19630308") is None
    assert parse_date("1963-03-08T10:00:00") is None


def test_a_written_date_keeps_a_comma_an_ordinal_and_september() -> None:
    assert parse_date("8 March, 1963") == "1963-03-08"
    assert parse_date("8 Mar, 1963") == "1963-03-08"
    assert parse_date("8. March 1963") == "1963-03-08"
    assert parse_date("8th March 1963") == "1963-03-08"
    assert parse_date("March 8th, 1963") == "1963-03-08"
    assert parse_date("8 Sept 1963") == "1963-09-08"
    assert parse_date("8 Sept. 1963") == "1963-09-08"
    assert parse_date("8 September 1963") == "1963-09-08"
    assert parse_date("5 Jan. 2020") == "2020-01-05"
    assert parse_date("Aug. 5, 2020") == "2020-08-05"
    assert parse_date("8. Mar. 1963") == "1963-03-08"


def test_a_written_date_accepts_prose_and_other_separators() -> None:
    assert parse_date("8th of March 1963") == "1963-03-08"
    assert parse_date("8th of March, 1963") == "1963-03-08"
    assert parse_date("the 8th March 1963") == "1963-03-08"
    assert parse_date("8/Mar/1963") == "1963-03-08"
    assert parse_date("8/March/1963") == "1963-03-08"
    assert parse_date("1963 Mar 8") == "1963-03-08"
    assert parse_date("1963 March 8") == "1963-03-08"
    assert parse_date("1963-Mar-08") == "1963-03-08"
    assert parse_date("August 5. 2020") == "2020-08-05"
    assert parse_date("Aug. 5. 2020") == "2020-08-05"
    assert parse_date("8\u2013Mar\u20131963") == "1963-03-08"
    assert parse_date("  8 Mar 1963  ") == "1963-03-08"
    assert parse_date("March 1963") == "1963-03"
    assert parse_date("8\u201310 March 1963") is None


def test_a_zero_padded_number_keeps_its_spelling() -> None:
    observation = _observation(
        verbatimTraitValue=_cited("08.5", start=20),
        verbatimTraitUnit=_cited("g", start=25),
        month=_cited("03", start=130),
        day=_cited("08", start=140),
        individualCount=_cited("03", start=30),
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.traitValue is None
    assert row.verbatimTraitValue == "08.5"
    assert row.verbatimTraitUnit == "g"
    assert row.month == "03"
    assert row.day == "08"
    assert row.individualCount == "03"
    assert row.warnings == "not_verified:taxonRank"


def test_an_empty_observation_list_returns_no_rows() -> None:
    result = to_ets_dataset(_artifact())

    assert result.rows == []
    assert result.bibliographicCitation is None
    assert result.author == DEFAULT_DATASET_AUTHOR


def test_a_unit_that_does_not_match_the_trait_is_still_a_row() -> None:
    """The printed unit is copied. A trait list checks it against the trait."""
    odd = _observation(verbatimTraitUnit=_cited("mm", start=25))
    before = odd.model_dump()

    verdict = assess(odd)
    result = to_ets_dataset(_artifact(odd, _observation()))

    assert odd.model_dump() == before
    assert isinstance(verdict, Assessment)
    assert result.rows[0].verbatimTraitUnit == "mm"
    assert result.rows[0].measurementID == "1"
    assert result.rows[1].measurementID == "2"


def test_a_measurement_without_a_code_is_a_row() -> None:
    observation = _observation(traitCode=None)

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.verbatimTraitName == "body mass"
    assert row.verbatimTraitValue == "12.5"
    assert row.traitName is None
    assert row.traitID is None
    assert row.traitValue is None
    assert row.traitUnit is None


def test_a_range_without_a_central_value_stays_on_the_row() -> None:
    observation = _observation(
        verbatimTraitValue=None,
        measurementValueMin=_cited("10", start=20),
        measurementValueMax=_cited("15", start=24),
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.verbatimTraitValue is None
    assert row.measurementValue_min == "10"
    assert row.measurementValue_max == "15"


def test_an_unknown_trait_is_still_a_row() -> None:
    observation = _observation(traitCode=_read("wing_length", "wing", start=10))

    verdict = assess(observation)
    result = to_ets_dataset(_artifact(observation))

    assert isinstance(verdict, Assessment)
    assert result.rows[0].verbatimTraitName == "body mass"


def test_a_citation_without_a_range_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ExtractionArtifact.model_validate(
            {
                "schema_version": "2",
                "extractor": "default",
                "extractor_version": "1",
                "observations": [
                    {
                        "traitCode": {
                            "kind": "interpretation",
                            "value": "body_mass",
                            "passage": {"kind": "citation", "text": "body mass"},
                        },
                        "verbatimTraitName": {"kind": "citation", "text": "body mass"},
                        "verbatimScientificName": {"kind": "citation", "text": "Mus musculus"},
                        "verbatimTraitValue": {"kind": "citation", "text": "12.5"},
                    }
                ],
            }
        )


def test_the_row_keeps_a_sex_abbreviation_and_rejects_an_exponent() -> None:
    assert _row(sex="M").sex == "M"
    with pytest.raises(ValidationError):
        _row(traitValue="1.5e2")


def test_an_unparsed_unit_stays_printed() -> None:
    observation = _observation(verbatimTraitUnit=_cited("grams", start=25))
    before = observation.model_dump()

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert observation.model_dump() == before
    assert row.verbatimTraitUnit == "grams"
    assert row.traitUnit is None


def test_a_missing_unit_stays_empty() -> None:
    observation = _observation(verbatimTraitUnit=None)

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.verbatimTraitUnit is None
    assert row.warnings == "not_verified:taxonRank"


def test_a_negative_age_is_parsed_and_reversed_bounds_are_kept() -> None:
    observation = _observation(
        age=_cited("-1", start=60),
        measurementValueMin=_cited("4", start=40),
        measurementValueMax=_cited("2", start=50),
    )

    verdict = assess(observation)
    result = to_ets_dataset(_artifact(observation, _observation()))

    assert isinstance(verdict, Assessment)
    assert verdict.age == "-1"
    assert verdict.measurement_value_min == "4"
    assert verdict.measurement_value_max == "2"
    assert not any(
        isinstance(warning, NotNumeric) and warning.field == "age" for warning in verdict.warnings
    )
    assert result.rows[0].measurementValue_min == "4"
    assert result.rows[0].measurementValue_max == "2"
    assert "bounds_reversed:measurementValue_min,measurementValue_max" in result.rows[0].warnings
    assert result.rows[1].measurementID == "2"


def test_a_printed_token_stays_when_it_fails_its_check() -> None:
    observation = _observation(
        month=_cited("February", start=130),
        eventDate=_cited("08/03/1963", start=110),
        countryCode=_cited("Germany", start=100),
        decimalLongitude=_cited("200", start=150),
        individualCount=_cited("0", start=30),
        dispersion=_cited("-0.2", start=40),
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.month == "February"
    assert row.eventDate == "08/03/1963"
    assert row.countryCode == "Germany"
    assert row.decimalLongitude == "200"
    assert row.individualCount == "0"
    assert row.dispersion == "-0.2"
    assert "out_of_range:individualCount" in row.warnings
    assert "out_of_range:dispersion" in row.warnings
    assert "not_numeric:month" in row.warnings
    assert "ambiguous_date:eventDate" in row.warnings
    assert "out_of_range:decimalLongitude" in row.warnings
    assert "not_in_vocabulary:countryCode" in row.warnings


def test_a_long_number_does_not_fail_the_other_rows() -> None:
    long_month = _observation(month=_cited("1" * 40, start=130))
    long_value = _observation(verbatimTraitValue=_cited("8" * 40, start=20))

    rows = to_canonical_ets_rows(_artifact(long_month, long_value, _observation()))

    assert rows[0].month == "1" * 40
    assert "not_numeric:month" in rows[0].warnings
    assert rows[1].measurementID == "2"
    assert rows[1].verbatimTraitValue == "8" * 40
    assert rows[1].traitValue is None
    assert rows[2].measurementID == "3"


def test_an_impossible_day_stays_and_a_leap_day_is_kept() -> None:
    impossible = _observation(
        year=_cited("2021", start=80),
        month=_cited("2", start=90),
        day=_cited("31", start=100),
    )
    leap = _observation(
        year=_cited("2020", start=80),
        month=_cited("2", start=90),
        day=_cited("29", start=100),
    )

    bad = to_canonical_ets_rows(_artifact(impossible))[0]
    good = to_canonical_ets_rows(_artifact(leap))[0]

    assert (bad.year, bad.month, bad.day) == ("2021", "2", "31")
    assert "not_a_date:year,month,day" in bad.warnings
    assert (good.year, good.month, good.day) == ("2020", "2", "29")
    assert good.warnings == "not_verified:taxonRank"


def test_a_range_and_a_dispersion_stay_printed() -> None:
    observation = _observation(
        statisticalMethod=_cited("mean ± SD, range", start=60),
        dispersion=_cited("0.2", start=70),
        measurementValueMin=_cited("10", start=40),
        measurementValueMax=_cited("14", start=50),
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.traitValue is None
    assert row.dispersion == "0.2"
    assert row.measurementValue_min == "10"
    assert row.measurementValue_max == "14"
    assert row.statisticalMethod == "mean ± SD, range"
    assert row.warnings == "not_verified:taxonRank"


def test_a_missing_method_stays_empty() -> None:
    observation = _observation(dispersion=_cited("0.2", start=70))

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.dispersion == "0.2"
    assert row.statisticalMethod is None
    assert row.warnings == "not_verified:taxonRank"


def test_a_missing_count_and_dispersion_stay_empty() -> None:
    observation = _observation(individualCount=None)

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.individualCount is None
    assert row.dispersion is None
    assert row.warnings == "not_verified:taxonRank"


def test_a_decimal_keeps_the_printed_spelling() -> None:
    observation = _observation(
        measurementValueMin=_cited("0.20", start=40),
        measurementValueMax=_cited("10", start=50),
        dispersion=_cited("0.00", start=70),
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.measurementValue_min == "0.20"
    assert row.measurementValue_max == "10"
    assert row.dispersion == "0.00"
    assert row.warnings == "not_verified:taxonRank"


def test_a_minimum_stays_printed() -> None:
    observation = _observation(measurementValueMin=_cited("1.5", start=40))

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.measurementValue_min == "1.5"
    assert row.measurementValue_max is None
    assert row.warnings == "not_verified:taxonRank"


def test_an_empty_maximum_stays_empty() -> None:
    observation = _observation(measurementValueMin=_cited("10", start=40))

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.measurementValue_min == "10"
    assert row.measurementValue_max is None
    assert row.statisticalMethod is None
    assert row.dispersion is None
    assert row.warnings == "not_verified:taxonRank"


def test_a_missing_bibliographic_citation_is_null_and_a_blank_author_is_rejected() -> None:
    assert to_ets_dataset(_artifact(_observation())).bibliographicCitation is None
    assert (
        to_ets_dataset(
            _artifact(_observation(), bibliographic_citation="   ")
        ).bibliographicCitation
        is None
    )
    with pytest.raises(ValueError, match="author is empty"):
        to_ets_dataset(_artifact(_observation()), author=" ")


def test_cited_source_sets_row_references_while_original_study_stays_empty() -> None:
    original = _observation()
    cited_from_paper = _observation(references=_cited("Smith (2020)", start=40))
    corrected = _observation(
        references=Correction(
            citation=_cited("Smith 2020", start=40),
            interpretation=_read("Smith (2020)", "data from Smith 2020", start=30),
        )
    )

    result = to_ets_dataset(
        _artifact(
            original,
            cited_from_paper,
            corrected,
            bibliographic_citation="Doe, J. (2024) 'Boreal mammals', J. Zool., 12(3), pp. 10-20.",
        ),
        author="BioParser",
    )

    dataset_citation = result.bibliographicCitation
    assert dataset_citation is not None
    assert dataset_citation.startswith("Doe, J. (2024)")
    assert result.author == "BioParser"
    assert result.rows[0].references is None
    assert result.rows[1].references == "Smith (2020)"
    assert result.rows[2].references == "Smith (2020)"
    with pytest.raises(ValidationError):
        CanonicalEtsRow.model_validate(result.rows[0].model_dump() | {"references": ""})


@pytest.mark.parametrize(
    ("name", "expected_rank"),
    [
        ("Muroidea", "superfamily"),
        ("Muridae", "family"),
        ("Murinae", "subfamily"),
        ("Murini", "tribe"),
        ("Murina", "genus"),
        ("Blarina", "genus"),
        ("Mus", "genus"),
        ("Mus musculus", "species"),
        ("M. musculus", "species"),
        ("Mus musculus domesticus", "subspecies"),
        ("Mus musculus domesticus extra", None),
        ("Martes foina", "species"),
        ("Macaca nemestrina", "species"),
        ("Marmosa murina", "species"),
        ("Sicista betulina", "species"),
        ("MURIDAE", "family"),
        ("Muridae ", "family"),
        ("Mus sp.", "genus"),
        ("Mus spp.", "genus"),
        ("Soriculus sp. 3", "species"),
        ("Oligoryzomys sp1", "species"),
        ("Rhinolophus sp. nov.", "species"),
        ("Myotis cf. myotis", "species"),
        ("Myotis aff. myotis", "species"),
        ("Microtus (Terricola) subterraneus", "species"),
        ("Mus musculus L.", "species"),
    ],
)
def test_taxon_rank_is_inferred_from_the_printed_name(name: str, expected_rank: str | None) -> None:
    observation = _observation(
        verbatimScientificName=_cited(name),
    )
    before = observation.model_dump()

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.taxonRank == expected_rank
    assert row.warnings == ("not_verified:taxonRank" if expected_rank is not None else "")
    assert assess(observation).taxon_rank == expected_rank
    assert row.verbatimScientificName == name
    assert observation.model_dump() == before


@pytest.mark.parametrize("field", ["eventDate", "measurementDeterminedDate"])
@pytest.mark.parametrize(
    ("printed", "expected", "warning"),
    [
        ("08/03/1963", "08/03/1963", "ambiguous_date"),
        ("08.03.1963", "08.03.1963", "ambiguous_date"),
        ("32/13/1963", "32/13/1963", "not_a_date"),
        ("not a date", "not a date", "not_a_date"),
        ("00/03/1963", "00/03/1963", "not_a_date"),
        ("08/03/0000", "08/03/0000", "not_a_date"),
        ("13/03/1963", "1963-03-13", None),
        ("03/13/1963", "1963-03-13", None),
        ("1963-03-08", "1963-03-08", None),
        ("8 March 1963", "1963-03-08", None),
    ],
)
def test_date_warnings_distinguish_ambiguous_and_invalid_dates(
    field: str, printed: str, expected: str, warning: str | None
) -> None:
    observation = _observation(**{field: _cited(printed)})

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert getattr(row, field) == expected
    assert row.warnings == "not_verified:taxonRank" + (f" | {warning}:{field}" if warning else "")


def test_parse_partial_dates() -> None:
    assert parse_date("1971") == "1971"
    assert parse_date("1906-06") == "1906-06"
    assert parse_date("1906-06-15") == "1906-06-15"
    assert parse_date("0000") is None
    assert parse_date("1906-00") is None
    assert parse_date("1906-13") is None


@pytest.mark.parametrize("field", ["eventDate", "measurementDeterminedDate"])
@pytest.mark.parametrize("interpreted", [False, True])
@pytest.mark.parametrize(
    ("date", "expected_parts"),
    [
        ("1971", ("1971", None, None)),
        ("1906-06", ("1906", "06", None)),
        ("15 June 1906", ("1906", "06", "15")),
    ],
)
def test_dates_fill_only_event_parts_at_the_reported_precision(
    field: str, interpreted: bool, date: str, expected_parts: tuple[str | None, ...]
) -> None:
    value = _read(date, "date reported in the paper", start=80) if interpreted else _cited(date)
    observation = _observation(**{field: value})
    artifact = _artifact(observation)
    before = artifact.model_dump()

    row = to_canonical_ets_rows(artifact)[0]

    assert getattr(row, field) == ("1906-06-15" if date == "15 June 1906" else date)
    assert (row.year, row.month, row.day) == (
        expected_parts if field == "eventDate" else (None, None, None)
    )
    assert row.warnings == "not_verified:taxonRank"
    assert artifact.model_dump() == before


@pytest.mark.parametrize(
    ("date", "stored", "warnings"),
    [
        ("1971", ("1972", "6", "15"), "date_mismatch:year"),
        ("1971", ("1971", "6", "15"), ""),
        ("1906-06", ("1907", "7", "15"), "date_mismatch:year | date_mismatch:month"),
        ("1906-06", ("1906", "6", "15"), ""),
        (
            "1906-06-15",
            ("1907", "7", "16"),
            "date_mismatch:year | date_mismatch:month | date_mismatch:day",
        ),
        ("1906-06-15", ("1906", "6", "015"), ""),
    ],
)
def test_event_date_keeps_stored_parts_and_warns_only_at_its_precision(
    date: str, stored: tuple[str, str, str], warnings: str
) -> None:
    observation = _observation(
        eventDate=_cited(date),
        **{
            field: _cited(value)
            for field, value in zip(("year", "month", "day"), stored, strict=True)
        },
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert (row.year, row.month, row.day) == stored
    assert row.eventDate == date
    assert row.warnings == "not_verified:taxonRank" + (f" | {warnings}" if warnings else "")


@pytest.mark.parametrize("date", ["0000", "1906-00", "1906-13", "08/03/1963"])
def test_invalid_or_ambiguous_event_date_does_not_fill_parts(date: str) -> None:
    observation = _observation(eventDate=_cited(date))

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.eventDate == date
    assert (row.year, row.month, row.day) == (None, None, None)
    kind = "ambiguous_date" if date == "08/03/1963" else "not_a_date"
    assert row.warnings == f"not_verified:taxonRank | {kind}:eventDate"


@pytest.mark.parametrize(
    ("date", "day", "warnings"),
    [
        ("2023-02", "31", "not_a_date:year,month,day"),
        ("2023-02", "29", "not_a_date:year,month,day"),
        ("2024-02", "29", ""),
    ],
)
def test_completed_event_parts_are_checked_as_a_calendar_day(
    date: str, day: str, warnings: str
) -> None:
    observation = _observation(eventDate=_cited(date), day=_cited(day))

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert (row.year, row.month, row.day) == (date[:4], "02", day)
    assert row.warnings == "not_verified:taxonRank" + (f" | {warnings}" if warnings else "")


def test_event_date_fills_missing_parts_beside_a_conflicting_stored_part() -> None:
    observation = _observation(eventDate=_cited("1906-06-15"), month=_cited("07"))

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert (row.year, row.month, row.day) == ("1906", "07", "15")
    assert row.warnings == "not_verified:taxonRank | date_mismatch:month"


def test_measurement_date_does_not_conflict_with_event_parts() -> None:
    observation = _observation(
        eventDate=_cited("1906-06-15"), measurementDeterminedDate=_cited("1971-08")
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert (row.year, row.month, row.day) == ("1906", "06", "15")
    assert row.measurementDeterminedDate == "1971-08"
    assert row.warnings == "not_verified:taxonRank"


def test_taxon_rank_uses_scientific_name_when_verbatim_name_is_absent_or_open() -> None:
    observation = _observation(
        verbatimScientificName=None,
        scientificName=_read("Myotis ater", "M. ater", start=0),
    )

    row = to_canonical_ets_rows(_artifact(observation))[0]

    assert row.scientificName == "Myotis ater"
    assert row.taxonRank == "species"
    assert row.warnings == "not_verified:scientificName | not_verified:taxonRank"


def test_standalone_article_derived_trait_name_warns_not_verified() -> None:
    observation = _observation(
        traitName=_read("forearm length", "FA", start=10),
        verbatimTraitName=_cited("FA", start=10),
    )
    row = to_canonical_ets_rows(_artifact(observation))[0]
    assert row.traitName == "forearm length"
    assert row.traitID is None
    assert row.traitValue is None
    assert "not_verified:traitName" in row.warnings

    # Setting traitID without traitValue still violates thesaurus standardization.
    with pytest.raises(ValidationError, match="traitID, traitName, and traitValue"):
        _row(traitID="T1", traitName="forearm length", traitValue=None)


def test_decimal_commas_on_standardized_numeric_columns_normalize_without_warning() -> None:
    observation = _observation(
        verbatimTraitValue=_cited("15,5", start=20),
        measurementValueMin=_cited("16,2", start=30),
        measurementValueMax=_cited("14,8", start=40),
        dispersion=_cited("0,65", start=50),
    )
    row = to_canonical_ets_rows(_artifact(observation))[0]
    assert row.verbatimTraitValue == "15,5"
    assert row.measurementValue_min == "16.2"
    assert row.measurementValue_max == "14.8"
    assert row.dispersion == "0.65"
    assert "not_numeric" not in row.warnings
    assert "bounds_reversed:measurementValue_min,measurementValue_max" in row.warnings
    from bioparser.ets.numbers import normalize_decimal_text

    assert normalize_decimal_text("foo, bar") == "foo, bar"
    assert normalize_decimal_text("1,234") == "1,234"
    assert normalize_decimal_text("0,125") == "0.125"
    assert normalize_decimal_text("−15,5") == "-15.5"
