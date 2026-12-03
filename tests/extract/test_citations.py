import pytest

from bioparser.extract.citations import reject_mismatched_ranges
from bioparser.extract.errors import ExtractionFailedError
from bioparser.extract.models import (
    Citation,
    Correction,
    Interpretation,
    Observation,
    TextRange,
)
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

BASE = "Mus musculus 12.5 g"


def _blocks(*texts: str) -> list[ContentBlock]:
    return [
        ContentBlock(
            block_id=f"b{index}",
            order=index,
            kind=BlockKind.TEXT,
            role=BlockRole.BODY,
            content=TextContent(text=text),
        )
        for index, text in enumerate(texts)
    ]


def _paper(*texts: str) -> ParserArtifact:
    if not texts:
        texts = (BASE,)
    return ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="a" * 64,
        parser=ParserInfo(name="default", version="1", configuration={}),
        pages=[
            Page(
                page_number=1,
                width=1.0,
                height=1.0,
                blocks=_blocks(*texts),
            )
        ],
    )


def _range(text: str, block_id: str, start: int) -> Citation:
    end = start + len(text)
    return Citation(text=text, evidence=[TextRange(block_id=block_id, start=start, end=end)])


def _observation(**changes: object) -> Observation:
    observation = Observation(
        traitCode=Interpretation(value="body_mass", passage=_range(BASE, "b0", 0)),
        verbatimTraitName=_range(BASE[:9], "b0", 0),
        verbatimScientificName=_range("Mus musculus", "b0", 0),
        verbatimTraitValue=_range("12.5", "b0", 13),
        verbatimTraitUnit=_range("g", "b0", 18),
    )
    return observation.model_copy(update=changes)


def test_a_range_that_matches_the_block_is_stored() -> None:
    reject_mismatched_ranges([_observation()], _paper())


def test_a_range_into_a_missing_block_is_rejected() -> None:
    observation = _observation(
        verbatimTraitValue=Citation(
            text="12.5", evidence=[TextRange(block_id="missing", start=13, end=17)]
        )
    )

    with pytest.raises(ExtractionFailedError):
        reject_mismatched_ranges([observation], _paper())


def test_a_range_past_the_end_of_the_block_is_rejected() -> None:
    observation = _observation(
        verbatimTraitValue=Citation(
            text="12.5", evidence=[TextRange(block_id="b0", start=13, end=10_000)]
        )
    )

    with pytest.raises(ExtractionFailedError):
        reject_mismatched_ranges([observation], _paper())


def test_a_range_whose_text_differs_from_the_slice_is_rejected() -> None:
    observation = _observation(
        verbatimTraitValue=Citation(
            text="99", evidence=[TextRange(block_id="b0", start=13, end=15)]
        )
    )

    with pytest.raises(ExtractionFailedError):
        reject_mismatched_ranges([observation], _paper())


def test_a_passage_split_across_a_column_joins_in_order() -> None:
    observation = _observation(
        individualCount=Interpretation(
            value="12",
            passage=Citation(
                text="8 males4 females",
                evidence=[
                    TextRange(block_id="b1", start=0, end=7),
                    TextRange(block_id="b2", start=0, end=9),
                ],
            ),
        ),
    )

    reject_mismatched_ranges([observation], _paper(BASE, "8 males", "4 females"))


def test_ranges_that_skip_backward_are_rejected() -> None:
    observation = _observation(
        individualCount=Interpretation(
            value="12",
            passage=Citation(
                text="ignored",
                evidence=[
                    TextRange(block_id="b2", start=0, end=2),
                    TextRange(block_id="b1", start=0, end=7),
                ],
            ),
        ),
    )

    with pytest.raises(ExtractionFailedError):
        reject_mismatched_ranges([observation], _paper(BASE, "8 males", "10 females"))


def test_a_correction_checks_the_narrow_citation() -> None:
    observation = _observation(
        lifeStage=Correction(
            citation=Citation(text="adult", evidence=[TextRange(block_id="b0", start=0, end=5)]),
            interpretation=Interpretation(value="adult", passage=_range(BASE, "b0", 0)),
        ),
    )

    with pytest.raises(ExtractionFailedError):
        reject_mismatched_ranges([observation], _paper())


def _table_paper() -> ParserArtifact:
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
                        block_id="t0",
                        order=0,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Taxon"),
                                TableCell(row=0, column=1, text="Body mass (g)"),
                                TableCell(row=1, column=0, text="Mus musculus"),
                                TableCell(row=1, column=1, text="12.5 ± 0.4"),
                            ]
                        ),
                    )
                ],
            )
        ],
    )


def _cell_cite(text: str, row: int, column: int, start: int = 0) -> Citation:
    return Citation(
        text=text,
        evidence=[
            TextRange(block_id="t0", row=row, column=column, start=start, end=start + len(text))
        ],
    )


def test_table_cell_ranges_are_verified_against_cell_text() -> None:
    obs = Observation(
        verbatimTraitName=_cell_cite("Body mass", 0, 1, 0),
        verbatimScientificName=_cell_cite("Mus musculus", 1, 0, 0),
        verbatimTraitValue=_cell_cite("12.5", 1, 1, 0),
        verbatimTraitUnit=_cell_cite("g", 0, 1, 11),
        dispersion=_cell_cite("0.4", 1, 1, 7),
    )
    reject_mismatched_ranges([obs], _table_paper())


def test_table_cell_mismatches_and_wrong_block_kinds_are_rejected() -> None:
    valid = Observation(
        verbatimTraitName=_cell_cite("Body mass", 0, 1, 0),
        verbatimTraitValue=_cell_cite("12.5", 1, 1, 0),
    )
    # Missing cell coordinate
    with pytest.raises(ExtractionFailedError):
        reject_mismatched_ranges(
            [valid.model_copy(update={"verbatimTraitValue": _cell_cite("12.5", 9, 9, 0)})],
            _table_paper(),
        )
    # Text-style range targeting a table block
    with pytest.raises(ExtractionFailedError):
        reject_mismatched_ranges(
            [valid.model_copy(update={"verbatimTraitValue": _range("12.5", "t0", 0)})],
            _table_paper(),
        )
    # Table-style range targeting a text block
    with pytest.raises(ExtractionFailedError):
        reject_mismatched_ranges(
            [
                _observation(
                    verbatimTraitValue=Citation(
                        text="12.5",
                        evidence=[TextRange(block_id="b0", row=0, column=0, start=13, end=17)],
                    )
                )
            ],
            _paper(),
        )
    # Out-of-order multi-cell passage
    with pytest.raises(ExtractionFailedError):
        reject_mismatched_ranges(
            [
                valid.model_copy(
                    update={
                        "individualCount": Interpretation(
                            value="2",
                            passage=Citation(
                                text="12.5Taxon",
                                evidence=[
                                    TextRange(block_id="t0", row=1, column=1, start=0, end=4),
                                    TextRange(block_id="t0", row=0, column=0, start=0, end=5),
                                ],
                            ),
                        )
                    }
                )
            ],
            _table_paper(),
        )


def test_observation_references_range_is_checked() -> None:
    text = "Mus musculus 12.5 g (Smith 2020)"
    paper = _paper(text)
    start = text.index("Smith 2020")
    valid = _observation(references=_range("Smith 2020", "b0", start))
    reject_mismatched_ranges([valid], paper)

    invalid = _observation(references=_range("Wrong", "b0", start))
    with pytest.raises(ExtractionFailedError):
        reject_mismatched_ranges([invalid], paper)
