from bioparser.ets.adapter import to_ets_dataset
from bioparser.extract.backend.default.grounding import ground_records
from bioparser.extract.citations import reject_mismatched_ranges
from bioparser.extract.models import Citation, ExtractionArtifact, Interpretation, stored_text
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


def _paper() -> ParserArtifact:
    return ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="a" * 64,
        parser=ParserInfo(name="mineru", version="5", configuration={}),
        pages=[
            Page(
                page_number=1,
                width=1.0,
                height=1.0,
                blocks=[
                    ContentBlock(
                        block_id="p0",
                        order=0,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        content=TextContent(
                            text=(
                                "Myotis ater was measured by K. Smith in Borneo. "
                                "Adults had body mass 5.8 g (range 5.1-6.4 g, n = 4)."
                            )
                        ),
                    ),
                    ContentBlock(
                        block_id="c0",
                        order=1,
                        kind=BlockKind.TEXT,
                        role=BlockRole.CAPTION,
                        content=TextContent(
                            text="Table 1. Adult measurements (mean ± SD) from Smith 1990."
                        ),
                    ),
                    ContentBlock(
                        block_id="t0",
                        order=2,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Trait"),
                                TableCell(row=0, column=1, text="M. ater (♀)", colspan=2),
                                TableCell(row=1, column=0, text="FA (mm)"),
                                TableCell(row=1, column=1, text="37.4 ± 0.8"),
                                TableCell(row=1, column=2, text="n = 12"),
                            ]
                        ),
                    ),
                ],
            )
        ],
    )


def test_ground_records_grounds_table_and_text_observations_and_passes_checks() -> None:
    paper = _paper()
    records = [
        {
            "verbatimScientificName": "Myotis ater",
            "verbatimTraitName": "Forearm length (FA)",
            "verbatimTraitValue": "37.4",
            "dispersion": "0.8",
            "statisticalMethod": "SD",
            "individualCount": "12",
            "verbatimTraitUnit": "mm",
            "sex": "Female",
            "lifeStage": "Adult",
            "measurementDeterminedBy": "K. Smith",
            "verbatimLocality": "Borneo",
            "associatedReferences": "Smith 1990",
        },
        {
            "verbatimScientificName": "Myotis ater",
            "verbatimTraitName": "body mass",
            "verbatimTraitValue": "5.8",
            "measurementValue_min": "5.1",
            "measurementValue_max": "6.4",
            "individualCount": "4",
            "verbatimTraitUnit": "g",
            "lifeStage": "Adult",
            "associatedReferences": "Original study",
        },
        {
            # Hallucinated value absent from the document: must be dropped
            "verbatimScientificName": "Myotis ater",
            "verbatimTraitName": "Tail length",
            "verbatimTraitValue": "999.9",
        },
    ]
    observations = ground_records(paper, records)
    assert len(observations) == 2
    reject_mismatched_ranges(observations, paper)

    artifact = ExtractionArtifact(
        extractor="default", extractor_version="4", observations=observations
    )
    result = to_ets_dataset(artifact)
    assert result.bibliographicCitation is None
    rows = result.rows
    table_row, text_row = rows[0], rows[1]

    assert table_row.verbatimScientificName == "M. ater"
    assert table_row.scientificName == "Myotis ater"
    assert table_row.taxonRank == "species"
    assert table_row.verbatimTraitName == "FA"
    assert table_row.verbatimTraitValue == "37.4"
    assert table_row.dispersion == "0.8"
    assert table_row.statisticalMethod == "SD"
    assert table_row.individualCount == "12"
    assert table_row.verbatimTraitUnit == "mm"
    assert table_row.sex == "female"
    assert table_row.lifeStage == "Adult"
    assert table_row.measurementDeterminedBy == "K. Smith"
    assert table_row.verbatimLocality == "Borneo"
    assert table_row.references == "Smith 1990"
    assert "not_in_vocabulary:sex" not in table_row.warnings

    assert text_row.verbatimTraitValue == "5.8"
    assert text_row.measurementValue_min == "5.1"
    assert text_row.measurementValue_max == "6.4"
    assert text_row.references is None


def test_ground_records_cites_negative_unicode_minus_numbers() -> None:
    paper = ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="b" * 64,
        parser=ParserInfo(name="mineru", version="5", configuration={}),
        pages=[
            Page(
                page_number=1,
                width=1.0,
                height=1.0,
                blocks=[
                    ContentBlock(
                        block_id="p0",
                        order=0,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        content=TextContent(
                            text="Alopex lagopus torpor temperature averaged −5.2 °C (range −8.0 to −1.5)."
                        ),
                    )
                ],
            )
        ],
    )
    records = [
        {
            "verbatimScientificName": "Alopex lagopus",
            "verbatimTraitName": "torpor temperature",
            "verbatimTraitValue": "-5.2",
            "measurementValue_min": "-8.0",
            "measurementValue_max": "-1.5",
            "verbatimTraitUnit": "°C",
        }
    ]
    observations = ground_records(paper, records)
    assert len(observations) == 1
    reject_mismatched_ranges(observations, paper)
    assert observations[0].verbatimTraitValue is not None
    assert observations[0].verbatimTraitValue.text == "−5.2"


def test_ground_records_cites_continuation_headers_and_rejects_unbounded_substring_matches() -> (
    None
):
    paper = ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="c" * 64,
        parser=ParserInfo(name="mineru", version="8", configuration={}),
        pages=[
            Page(
                page_number=1,
                width=1.0,
                height=1.0,
                blocks=[
                    ContentBlock(
                        block_id="p0",
                        order=0,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        content=TextContent(
                            text=(
                                "In the original description of Myotis ater, tail length was 42.5."
                            )
                        ),
                    ),
                    ContentBlock(
                        block_id="t0",
                        order=1,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Parameter"),
                                TableCell(row=0, column=1, text="M. cf. ater, Sample Site"),
                                TableCell(row=1, column=0, text="W*"),
                                TableCell(row=1, column=1, text="10.8"),
                            ]
                        ),
                    ),
                ],
            ),
            Page(
                page_number=2,
                width=1.0,
                height=1.0,
                blocks=[
                    ContentBlock(
                        block_id="t1",
                        order=0,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        continuation_of="t0",
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Forearm length*"),
                                TableCell(row=0, column=1, text="36.50"),
                            ]
                        ),
                    )
                ],
            ),
        ],
    )
    records = [
        {
            "verbatimScientificName": "Myotis cf. ater",
            "verbatimTraitName": "Forearm length",
            "verbatimTraitValue": "36.50",
            "verbatimTraitUnit": "g",
        },
        {
            "verbatimScientificName": "Myotis cf. ater",
            "verbatimTraitName": "body weight (W)",
            "verbatimTraitValue": "10.8",
        },
    ]
    observations = ground_records(paper, records)
    assert len(observations) == 2
    reject_mismatched_ranges(observations, paper)

    cont_obs, first_obs = observations
    assert cont_obs.verbatimScientificName is not None
    assert cont_obs.verbatimScientificName.text == "M. cf. ater"
    assert cont_obs.verbatimScientificName.evidence[0].block_id == "t0"
    assert cont_obs.scientificName is not None
    assert cont_obs.scientificName.value == "Myotis cf. ater"
    assert isinstance(cont_obs.verbatimTraitName, Citation)
    assert cont_obs.verbatimTraitName.text == "Forearm length"
    # "g" must not match unboundedly inside "original".
    assert cont_obs.verbatimTraitUnit is None
    assert isinstance(first_obs.verbatimTraitName, Citation)
    assert first_obs.verbatimTraitName.text == "W"


def test_ground_records_handles_categorical_commas_trait_fallback_and_context_fallbacks() -> None:
    paper = ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="d" * 64,
        parser=ParserInfo(name="mineru", version="9", configuration={}),
        pages=[
            Page(
                page_number=1,
                width=1.0,
                height=1.0,
                blocks=[
                    ContentBlock(
                        block_id="p0",
                        order=0,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        content=TextContent(
                            text=(
                                "All measured Eptesicus furinalis specimens were adult females. "
                                "Skull measurements are in millimetres (mean ± standard deviation), "
                                "following Birney et al. (1974). FA = forearm length."
                            )
                        ),
                    ),
                    ContentBlock(
                        block_id="c0",
                        order=1,
                        kind=BlockKind.TEXT,
                        role=BlockRole.CAPTION,
                        content=TextContent(
                            text="Table 1. Measurements of adult females of Eptesicus furinalis."
                        ),
                    ),
                    ContentBlock(
                        block_id="t0",
                        order=2,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Taxon"),
                                TableCell(row=0, column=1, text="g"),
                                TableCell(row=0, column=2, text="Diet"),
                                TableCell(row=1, column=0, text="Eptesicus furinalis"),
                                TableCell(row=1, column=1, text="15,5 ± 0,65 (14,2–16,8)"),
                                TableCell(row=1, column=2, text="Insectivorous"),
                            ]
                        ),
                    ),
                ],
            )
        ],
    )
    records = [
        {
            "verbatimScientificName": "Eptesicus furinalis",
            "verbatimTraitName": "Ungrounded body weight",
            "verbatimTraitValue": "15.5",
            "measurementValue_min": "14.2",
            "measurementValue_max": "16.8",
            "dispersion": "0.65",
            "statisticalMethod": "SD",
            "verbatimTraitUnit": "mm",
            "sex": "Female",
            "lifeStage": "Adult",
            "verbatimLocality": "Hallucinated Forest",
            "associatedReferences": "Birney et al., 1974",
        },
        {
            "verbatimScientificName": "Eptesicus furinalis",
            "verbatimTraitName": "Diet",
            "verbatimTraitValue": "Insectivorous",
        },
    ]
    observations = ground_records(paper, records)
    assert len(observations) == 2
    reject_mismatched_ranges(observations, paper)

    rows = to_ets_dataset(
        ExtractionArtifact(
            extractor="default",
            extractor_version="7",
            bibliographicCitation="doc-2",
            observations=observations,
        )
    ).rows
    num_row, cat_row = rows
    # Ungrounded trait keeps Interpretation rather than dropping row or falling back to unit header "g".
    assert isinstance(observations[0].verbatimTraitName, Interpretation)
    assert stored_text(observations[0].verbatimTraitName) == "Ungrounded body weight"
    assert num_row.scientificName == "Eptesicus furinalis"
    assert num_row.verbatimTraitValue == "15,5"
    assert num_row.measurementValue_min == "14.2"
    assert num_row.measurementValue_max == "16.8"
    assert num_row.dispersion == "0.65"
    assert isinstance(observations[0].verbatimTraitUnit, Citation)
    assert observations[0].verbatimTraitUnit.text == "millimetres"
    assert observations[0].traitUnit is not None
    assert observations[0].traitUnit.value == "mm"
    assert observations[0].traitUnit.passage.text == "millimetres"
    assert num_row.verbatimTraitUnit == "millimetres"
    assert num_row.traitUnit == "mm"
    assert "not_verified:traitUnit" in num_row.warnings
    assert num_row.statisticalMethod == "SD"
    assert num_row.sex == "female"
    assert num_row.lifeStage == "adult"
    assert num_row.references == "Birney et al. (1974)"
    assert num_row.verbatimLocality is None
    assert "not_numeric" not in num_row.warnings

    # Categorical record is linked and grounded.
    assert cat_row.verbatimTraitName == "Diet"
    assert cat_row.verbatimTraitValue == "Insectivorous"
    assert cat_row.scientificName == "Eptesicus furinalis"


def test_cite_text_preserves_exact_offsets_after_unicode_casefold_expansion() -> None:
    paper = ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="e" * 64,
        parser=ParserInfo(name="mineru", version="9", configuration={}),
        pages=[
            Page(
                page_number=1,
                width=1.0,
                height=1.0,
                blocks=[
                    ContentBlock(
                        block_id="p0",
                        order=0,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        content=TextContent(
                            text=(
                                "Collected along Großstraße near BERLIN: "
                                "Myotis myotis forearm length 61.5 mm."
                            )
                        ),
                    ),
                ],
            )
        ],
    )
    observations = ground_records(
        paper,
        [
            {
                "verbatimScientificName": "Myotis myotis",
                "verbatimTraitName": "forearm length",
                "verbatimTraitValue": "61.5",
                "verbatimTraitUnit": "mm",
                "verbatimLocality": "berlin",
            }
        ],
    )
    assert len(observations) == 1
    reject_mismatched_ranges(observations, paper)
    assert isinstance(observations[0].verbatimLocality, Citation)
    assert observations[0].verbatimLocality.text == "BERLIN"
