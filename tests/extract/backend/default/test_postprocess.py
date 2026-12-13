from bioparser.extract.backend.default.postprocess import refine_linked_items
from bioparser.extract.backend.default.table_grid import LinkedItem, build_table_grids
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


def _table_artifact() -> ParserArtifact:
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
                        block_id="c0",
                        order=0,
                        kind=BlockKind.TEXT,
                        role=BlockRole.CAPTION,
                        content=TextContent(
                            text="Table 1. Adult measurements (mean ± SD) of Myotis ater."
                        ),
                    ),
                    ContentBlock(
                        block_id="t0",
                        order=1,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Trait"),
                                TableCell(row=0, column=1, text="M. ater (♀)"),
                                TableCell(row=1, column=0, text="FA (mm)"),
                                TableCell(row=1, column=1, text="37.4 ± 0.8"),
                            ]
                        ),
                    ),
                ],
            )
        ],
    )


def test_refine_linked_items_restores_verbatim_names_derives_scientific_name_and_context() -> None:
    artifact = _table_artifact()
    grids = build_table_grids(artifact)
    full_text = "Myotis ater was captured in Borneo. Table 1. Adult measurements (mean ± SD)."
    item = LinkedItem(
        record={
            "verbatimScientificName": "Myotis ater",
            "verbatimTraitName": "Forearm length (FA)",
            "verbatimTraitValue": "37.4",
            "dispersion": "0.8",
            "verbatimTraitUnit": "mm",
            "sex": "Male",
            "lifeStage": "Juvenile",
            "associatedReferences": "Original study",
        },
        block_id="t0",
        table_id="t0",
        cells=((1, 1),),
    )
    refined = refine_linked_items([item, item], grids, full_text)
    assert len(refined) == 1
    rec = refined[0].record
    assert rec["verbatimTraitName"] == "FA"
    assert rec["verbatimScientificName"] == "M. ater"
    assert rec["scientificName"] == "Myotis ater"
    assert rec["sex"] == "Female"
    assert rec["lifeStage"] == "Adult"
    assert rec["statisticalMethod"] == "SD"
    assert "associatedReferences" not in rec


def test_correct_table_taxa_fixes_column_taxon_drift_and_strips_unitless() -> None:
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
                        block_id="t0",
                        order=0,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Trait"),
                                TableCell(row=0, column=1, text="N. macrotis"),
                                TableCell(row=1, column=0, text="Ratio"),
                                TableCell(row=1, column=1, text="1.45"),
                            ]
                        ),
                    )
                ],
            )
        ],
    )
    grids = build_table_grids(artifact)
    item = LinkedItem(
        record={
            "verbatimScientificName": "Nyctinomops femorosaccus",
            "verbatimTraitName": "Ratio",
            "verbatimTraitValue": "1.45",
            "verbatimTraitUnit": "UNITLESS",
        },
        block_id="t0",
        table_id="t0",
        cells=((1, 1),),
    )
    refined = refine_linked_items(
        [item], grids, "Nyctinomops macrotis and Nyctinomops femorosaccus."
    )
    assert refined[0].record["verbatimScientificName"] == "N. macrotis"
    assert refined[0].record["scientificName"] == "Nyctinomops macrotis"
    assert "verbatimTraitUnit" not in refined[0].record


def test_postprocess_strips_footnote_marks_ignores_citation_headers_and_expands_unique_genus() -> (
    None
):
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
                        block_id="t0",
                        order=0,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Trait"),
                                TableCell(
                                    row=0,
                                    column=1,
                                    text="North Field Station, 10th of May, 2016",
                                ),
                                TableCell(row=1, column=0, text="W*"),
                                TableCell(row=1, column=1, text="14.5"),
                                TableCell(row=2, column=0, text="1ph5MT"),
                                TableCell(row=2, column=1, text="15.0"),
                            ]
                        ),
                    )
                ],
            )
        ],
    )
    grids = build_table_grids(artifact)
    items = [
        LinkedItem(
            record={
                "verbatimScientificName": "Myotis ater",
                "verbatimTraitName": "body weight (W)",
                "verbatimTraitValue": "14.5",
            },
            block_id="t0",
            table_id="t0",
            cells=((1, 1),),
        ),
        LinkedItem(
            record={
                "verbatimScientificName": "M. nigra",
                "verbatimTraitName": "1ph5MT - First phalanx of the fifth metacarpal",
                "verbatimTraitValue": "15.0",
            },
            block_id="t0",
            table_id="t0",
            cells=((2, 1),),
        ),
    ]
    refined = refine_linked_items(items, grids, "Myotis ater and M. nigra.")
    assert refined[0].record["verbatimTraitName"] == "W"
    assert refined[1].record["verbatimTraitName"] == "1ph5MT"
    assert refined[1].record["scientificName"] == "Myotis nigra"


def test_derive_scientific_names_second_pass_and_trait_names() -> None:
    artifact = ParserArtifact(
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
                        block_id="t0",
                        order=0,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Taxon"),
                                TableCell(row=0, column=1, text="FA"),
                                TableCell(row=0, column=2, text="SN"),
                                TableCell(row=1, column=0, text="Ch. p. pygerythrus"),
                                TableCell(row=1, column=1, text="40.1"),
                                TableCell(row=1, column=2, text="12.0"),
                                TableCell(row=2, column=0, text="Ch. p. hilgerti"),
                                TableCell(row=2, column=1, text="41.2"),
                                TableCell(row=2, column=2, text="13.0"),
                            ]
                        ),
                    )
                ],
            )
        ],
    )
    grids = build_table_grids(artifact)
    full_text = "Chlorocebus pygerythrus was studied. FA = forearm length."
    items = [
        LinkedItem(
            record={
                "verbatimScientificName": "Ch. p. pygerythrus",
                "verbatimTraitName": "Forearm length",
                "verbatimTraitValue": "40.1",
            },
            block_id="t0",
            table_id="t0",
            cells=((1, 1),),
        ),
        LinkedItem(
            record={
                "verbatimScientificName": "Ch. p. hilgerti",
                "verbatimTraitName": "Body mass",
                "verbatimTraitValue": "13.0",
            },
            block_id="t0",
            table_id="t0",
            cells=((2, 2),),
        ),
    ]
    refined = refine_linked_items(items, grids, full_text)
    assert refined[0].record["scientificName"] == "Chlorocebus pygerythrus pygerythrus"
    assert refined[0].record["verbatimTraitName"] == "FA"
    assert refined[0].record["traitName"] == "forearm length"
    assert refined[1].record["scientificName"] == "Chlorocebus pygerythrus hilgerti"
    # Step-3 guard refuses unrelated header "SN" for "Body mass".
    assert refined[1].record["verbatimTraitName"] == "Body mass"
    assert refined[1].record["traitName"] == "Body mass"


def test_defined_trait_name_ignores_hyphenated_words_and_preserves_ordinals() -> None:
    from bioparser.extract.backend.default.postprocess import (
        defined_trait_name,
        is_trait_abbreviation,
    )

    assert not is_trait_abbreviation("5th")
    assert is_trait_abbreviation("5MT")
    assert defined_trait_name("5th Metacarpal length (5MT)", "") == "5th Metacarpal length (5MT)"
    assert defined_trait_name("E", "E-mail: author@example.com") == ""
    assert defined_trait_name("E", "E - ear length; FA - forearm length.") == "ear length"
