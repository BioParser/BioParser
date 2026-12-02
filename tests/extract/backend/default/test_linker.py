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
