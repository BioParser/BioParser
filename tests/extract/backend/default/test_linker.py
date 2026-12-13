from bioparser.extract.backend.default.linker import index_artifact, link_records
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


def test_link_records_disambiguates_repeated_numbers_by_taxon_and_trait() -> None:
    artifact = ParserArtifact(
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
                        content=TextContent(text="Intro sentence. Sorex araneus weighed 12.5 g."),
                    ),
                    ContentBlock(
                        block_id="t0",
                        order=1,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Taxon"),
                                TableCell(row=0, column=1, text="Body mass (g)"),
                                TableCell(row=1, column=0, text="Mus musculus"),
                                TableCell(row=1, column=1, text="12.5"),
                            ]
                        ),
                    ),
                ],
            )
        ],
    )
    index = index_artifact(artifact)
    linked = link_records(
        [
            {
                "verbatimScientificName": "Mus musculus",
                "verbatimTraitName": "Body mass",
                "verbatimTraitValue": "12.5",
            },
            {
                "verbatimScientificName": "Sorex araneus",
                "verbatimTraitName": "Body mass",
                "verbatimTraitValue": "12.5",
            },
            {
                "verbatimScientificName": "Mus musculus",
                "verbatimTraitName": "Body mass",
                "verbatimTraitValue": "999.0",
            },
        ],
        index,
    )
    assert len(linked) == 2
    assert linked[0].table_id == "t0" and linked[0].cells == ((1, 1),)
    assert linked[1].table_id is None and linked[1].block_id == "p0"
    assert linked[1].sentence == "Sorex araneus weighed 12.5 g."


def test_link_records_uses_inherited_headers_from_continuation_tables() -> None:
    artifact = ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="a" * 64,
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
                        content=TextContent(text="Unrelated text mentions 36.50 as a coordinate."),
                    ),
                    ContentBlock(
                        block_id="t0",
                        order=1,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Parameter"),
                                TableCell(row=0, column=1, text="M. cf. ater"),
                                TableCell(row=1, column=0, text="HB"),
                                TableCell(row=1, column=1, text="41.20"),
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
                                TableCell(row=0, column=0, text="Forearm length"),
                                TableCell(row=0, column=1, text="36.50"),
                            ]
                        ),
                    )
                ],
            ),
        ],
    )
    index = index_artifact(artifact)
    linked = link_records(
        [
            {
                "verbatimScientificName": "Myotis cf. ater",
                "verbatimTraitName": "Forearm length",
                "verbatimTraitValue": "36.50",
            }
        ],
        index,
    )
    assert len(linked) == 1
    assert linked[0].table_id == "t1"
    assert linked[0].cells == ((0, 1),)


def test_link_records_attaches_n_cell_and_skips_back_matter() -> None:
    artifact = ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="f" * 64,
        parser=ParserInfo(name="mineru", version="9", configuration={}),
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
                                TableCell(row=0, column=0, text="Species"),
                                TableCell(row=0, column=1, text="N"),
                                TableCell(row=0, column=2, text="FA (mm)"),
                                TableCell(row=1, column=0, text="Myotis ater"),
                                TableCell(row=1, column=1, text="19"),
                                TableCell(row=1, column=2, text="40.1"),
                            ]
                        ),
                    ),
                    ContentBlock(
                        block_id="h_ack",
                        order=1,
                        kind=BlockKind.TEXT,
                        role=BlockRole.HEADING,
                        content=TextContent(text="Acknowledgements", heading_level=2),
                    ),
                    ContentBlock(
                        block_id="p_ack",
                        order=2,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        content=TextContent(text="Grant 12345 funded Myotis ater work."),
                    ),
                ],
            )
        ],
    )
    index = index_artifact(artifact)
    assert "12345" not in index.sentences_of
    linked = link_records(
        [
            {
                "verbatimScientificName": "Myotis ater",
                "verbatimTraitName": "FA",
                "verbatimTraitValue": "40.1",
                "individualCount": "19",
            }
        ],
        index,
    )
    assert len(linked) == 1
    assert linked[0].cells == ((1, 1), (1, 2))
    # Punctuation-only or non-alphabetic garbage is not linked as a categorical value.
    assert (
        link_records(
            [
                {
                    "verbatimScientificName": "Myotis ater",
                    "verbatimTraitName": "Diet",
                    "verbatimTraitValue": "---",
                }
            ],
            index,
        )
        == []
    )
