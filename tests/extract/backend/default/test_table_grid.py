from bioparser.extract.backend.default.table_grid import (
    build_table_grids,
    cell_lines,
    name_pattern,
    row_numbers,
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


def test_build_table_grids_expands_spans_and_attaches_caption_and_footnotes() -> None:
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
                        block_id="c0",
                        order=0,
                        kind=BlockKind.TEXT,
                        role=BlockRole.CAPTION,
                        content=TextContent(text="Table 1. Cranial measurements."),
                    ),
                    ContentBlock(
                        block_id="t0",
                        order=1,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Trait", rowspan=2),
                                TableCell(row=0, column=1, text="Myotis ater", colspan=2),
                                TableCell(row=1, column=1, text="Male"),
                                TableCell(row=1, column=2, text="Female"),
                                TableCell(row=2, column=0, text="FA (mm)"),
                                TableCell(row=2, column=1, text="37.4"),
                                TableCell(row=2, column=2, text="38.1"),
                            ]
                        ),
                    ),
                    ContentBlock(
                        block_id="f0",
                        order=2,
                        kind=BlockKind.TEXT,
                        role=BlockRole.FOOTNOTE,
                        content=TextContent(text="* Adults only."),
                    ),
                ],
            )
        ],
    )
    grids = build_table_grids(artifact)
    grid = grids["t0"]
    assert (grid.n_rows, grid.n_cols) == (3, 3)
    assert grid.caption == "Table 1. Cranial measurements."
    assert grid.footnotes == [("f0", "* Adults only.")]
    assert grid.anchor_at(0, 2) == (0, 1)
    assert grid.text_at(0, 2) == "Myotis ater"
    col_labels, row_labels = cell_lines(grid, 2, 2)
    assert col_labels == ["Myotis ater", "Female"]
    assert row_labels == ["FA"]


def test_name_pattern_and_row_numbers_match_abbreviations_and_decimals() -> None:
    pat = name_pattern("Myotis ater", subspecies=True)
    assert pat is not None
    assert pat.search("Measured M. ater in Borneo") is not None
    assert pat.search("M.ater (n=5)") is not None
    assert row_numbers({"verbatimTraitValue": "2.0", "dispersion": "0.50"}) == {"2", "0.5"}
