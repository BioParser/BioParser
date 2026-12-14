import pytest

from bioparser.extract.backend.default.blocks import (
    DEFAULT_BLOCK_CHARS,
    build_block_prompts_from_markdown,
    clean_markdown,
    render_artifact_markdown,
    split_blocks,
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


def _artifact(blocks: list[ContentBlock]) -> ParserArtifact:
    return ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="a" * 64,
        parser=ParserInfo(name="mineru", version="5", configuration={}),
        pages=[Page(page_number=1, width=1.0, height=1.0, blocks=blocks)],
    )


def _page(page_number: int, blocks: list[ContentBlock]) -> Page:
    """A page whose blocks have their place on the page as ``order``."""
    return Page(
        page_number=page_number,
        width=1.0,
        height=1.0,
        blocks=[block.model_copy(update={"order": i}) for i, block in enumerate(blocks)],
    )


def _text(
    block_id: str,
    text: str,
    *,
    role: BlockRole = BlockRole.BODY,
    continuation_of: str | None = None,
) -> ContentBlock:
    return ContentBlock(
        block_id=block_id,
        order=0,
        kind=BlockKind.TEXT,
        role=role,
        content=TextContent(text=text),
        continuation_of=continuation_of,
    )


def _table(
    block_id: str, rows: list[list[str]], *, continuation_of: str | None = None
) -> ContentBlock:
    return ContentBlock(
        block_id=block_id,
        order=0,
        kind=BlockKind.TABLE,
        role=BlockRole.BODY,
        content=TableContent(
            cells=[
                TableCell(row=row_idx, column=column_idx, text=text)
                for row_idx, row in enumerate(rows)
                for column_idx, text in enumerate(row)
            ]
        ),
        continuation_of=continuation_of,
    )


def test_render_artifact_markdown_keeps_headings_text_and_html_tables() -> None:
    artifact = _artifact(
        [
            ContentBlock(
                block_id="h0",
                order=0,
                kind=BlockKind.TEXT,
                role=BlockRole.HEADER,
                content=TextContent(text="Running header"),
            ),
            ContentBlock(
                block_id="b0",
                order=1,
                kind=BlockKind.TEXT,
                role=BlockRole.TITLE,
                content=TextContent(text="Mammals of Finland"),
            ),
            ContentBlock(
                block_id="b1",
                order=2,
                kind=BlockKind.TEXT,
                role=BlockRole.BODY,
                content=TextContent(text="Body mass was $1 2 . 5 \\pm 0 . 4$ g."),
            ),
            ContentBlock(
                block_id="t0",
                order=3,
                kind=BlockKind.TABLE,
                role=BlockRole.BODY,
                content=TableContent(
                    cells=[
                        TableCell(row=0, column=0, text="Taxon", colspan=2),
                        TableCell(row=1, column=0, text="Mus musculus"),
                        TableCell(row=1, column=1, text="12.5"),
                    ]
                ),
            ),
        ]
    )
    rendered = clean_markdown(render_artifact_markdown(artifact))
    assert "Running header" not in rendered
    assert "# Mammals of Finland" in rendered
    assert "$12.5 \\pm 0.4$" in rendered
    assert (
        '<table><tr><td colspan="2">Taxon</td></tr><tr><td>Mus musculus</td><td>12.5</td></tr></table>'
        in rendered
    )


def test_clean_markdown_strips_references_but_keeps_appendix_tables() -> None:
    md = (
        "# Results\n\nMus musculus weighed 12.5 g.\n\n"
        "# References\n\nSmith, J. 2020. Old paper.\n\n"
        "<table><tr><td>HB</td><td>81.7</td></tr></table>"
    )
    cleaned = clean_markdown(md)
    assert "Old paper" not in cleaned
    assert "<table><tr><td>HB</td><td>81.7</td></tr></table>" in cleaned


def test_build_block_prompts_splits_long_documents_with_doc_header_context() -> None:
    intro = "Adult specimens were measured in mm (mean ± SD) from Finland."
    big_table_rows = "".join(f"<tr><td>Sp {i}</td><td>{10.0 + i:.1f}</td></tr>" for i in range(60))
    artifact = _artifact(
        [
            ContentBlock(
                block_id="b0",
                order=0,
                kind=BlockKind.TEXT,
                role=BlockRole.TITLE,
                content=TextContent(text="Title of Study"),
            ),
            ContentBlock(
                block_id="b1",
                order=1,
                kind=BlockKind.TEXT,
                role=BlockRole.HEADING,
                content=TextContent(text="Methods", heading_level=2),
            ),
            ContentBlock(
                block_id="b2",
                order=2,
                kind=BlockKind.TEXT,
                role=BlockRole.BODY,
                content=TextContent(text=intro),
            ),
            ContentBlock(
                block_id="b3",
                order=3,
                kind=BlockKind.TEXT,
                role=BlockRole.BODY,
                content=TextContent(text="Table 1. Measurements of mammals."),
            ),
            ContentBlock(
                block_id="t0",
                order=4,
                kind=BlockKind.TABLE,
                role=BlockRole.BODY,
                content=TableContent(
                    cells=[
                        TableCell(row=0, column=0, text="Taxon"),
                        TableCell(row=0, column=1, text="Length"),
                        *[
                            TableCell(
                                row=r, column=c, text=f"Sp {r}" if c == 0 else f"{10.0 + r:.1f}"
                            )
                            for r in range(1, 50)
                            for c in (0, 1)
                        ],
                    ]
                ),
            ),
        ]
    )
    prompts = build_block_prompts_from_markdown(
        clean_markdown(render_artifact_markdown(artifact)),
        block_chars=1_200,
        doc_header=True,
    )
    assert len(prompts) >= 2
    assert prompts[0].startswith('<article part="1/')
    assert "# Title of Study" in prompts[1]
    assert "<context>" in prompts[1] and "measured in mm" in prompts[1]
    # Split table parts repeat header row
    blocks = split_blocks(
        f"<table><tr><td>Taxon</td><td>Length</td></tr>{big_table_rows}</table>", 1_000
    )
    assert len(blocks) >= 2 and all("<td>Taxon</td>" in b for b in blocks)


def test_render_artifact_markdown_merges_continuation_tables_and_paragraphs() -> None:
    assert DEFAULT_BLOCK_CHARS == 24_000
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
                        block_id="p1",
                        order=0,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        content=TextContent(text="Specimens were measured at"),
                    ),
                    ContentBlock(
                        block_id="t1",
                        order=1,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Trait"),
                                TableCell(row=0, column=1, text="M. ater"),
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
                        block_id="t2",
                        order=0,
                        kind=BlockKind.TABLE,
                        role=BlockRole.BODY,
                        continuation_of="t1",
                        content=TableContent(
                            cells=[
                                TableCell(row=0, column=0, text="Trait"),
                                TableCell(row=0, column=1, text="M. ater"),
                                TableCell(row=1, column=0, text="FA"),
                                TableCell(row=1, column=1, text="36.50"),
                            ]
                        ),
                    ),
                    ContentBlock(
                        block_id="p2",
                        order=1,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        content=TextContent(text="Body length was"),
                    ),
                    ContentBlock(
                        block_id="p3",
                        order=2,
                        kind=BlockKind.TEXT,
                        role=BlockRole.BODY,
                        continuation_of="p2",
                        content=TextContent(text="42.50 mm."),
                    ),
                ],
            ),
        ],
    )
    rendered = clean_markdown(render_artifact_markdown(artifact))
    assert rendered.count("| Trait | M. ater |") == 1
    assert "| HB | 41.20 |" in rendered
    assert "| FA | 36.50 |" in rendered
    assert "Body length was 42.50 mm." in rendered
    # Spanned tables remain HTML and split pipe tables repeat their header
    pipe_rows = "\n".join(f"| Sp {i} | {10.0 + i:.1f} |" for i in range(60))
    pipe_blocks = split_blocks(f"| Taxon | Length |\n| --- | --- |\n{pipe_rows}", 1_000)
    assert len(pipe_blocks) >= 2 and all("| Taxon | Length |" in b for b in pipe_blocks)


def test_render_artifact_markdown_joins_a_paragraph_past_a_caption_and_a_table() -> None:
    # MinerU cuts a paragraph where a table stands in the column. Its own Markdown joins the
    # two parts at the place of the first part, past the caption, the table and its footnote.
    page = _page(
        1,
        [
            _text("p1", "Measurements of the holotype are in Table 1, and those of the"),
            _text("c1", "Table 1. Measurements (mm) of the type series.", role=BlockRole.CAPTION),
            _table("t1", [["Trait", "Holotype"], ["HB", "41.20"]]),
            _text("n1", "HB, length of head and body.", role=BlockRole.FOOTNOTE),
            _text("p2", "paratypes are in Table 2.", continuation_of="p1"),
            _text("h1", "Discussion", role=BlockRole.HEADING),
            _text("p3", "The new species is small."),
        ],
    )
    assert render_artifact_markdown(_artifact(page.blocks)).split("\n\n") == [
        "Measurements of the holotype are in Table 1, and those of the paratypes are in Table 2.",
        "Table 1. Measurements (mm) of the type series.",
        "| Trait | Holotype |\n| --- | --- |\n| HB | 41.20 |",
        "HB, length of head and body.",
        "## Discussion",
        "The new species is small.",
    ]


def test_render_artifact_markdown_joins_a_chain_of_continuations_between_table_parts() -> None:
    artifact = ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="a" * 64,
        parser=ParserInfo(name="mineru", version="8", configuration={}),
        pages=[
            _page(
                1,
                [
                    _text("p1", "The northern form is larger, and its fore-"),
                    _text("f1", "Fig. 1. Skull of the holotype.", role=BlockRole.CAPTION),
                    _text("p2", "arm is longer than that of the", continuation_of="p1"),
                    _table("t1", [["Trait", "M. ater"], ["HB", "41.20"]]),
                ],
            ),
            _page(
                2,
                [
                    _text("c2", "Table 1 (continued)", role=BlockRole.CAPTION),
                    _text("p3", "southern form.", continuation_of="p2"),
                    _table("t2", [["Trait", "M. ater"], ["FA", "36.50"]], continuation_of="t1"),
                    _text("p4", "Both forms live in forest."),
                ],
            ),
        ],
    )
    # The last part of the paragraph does not stay between the two parts of the table, so the
    # table is one unit too.
    assert render_artifact_markdown(artifact).split("\n\n") == [
        "The northern form is larger, and its forearm is longer than that of the southern form.",
        "Fig. 1. Skull of the holotype.",
        "| Trait | M. ater |\n| --- | --- |\n| HB | 41.20 |\n| FA | 36.50 |",
        "Both forms live in forest.",
    ]


@pytest.mark.parametrize(
    ("head", "tail", "joined"),
    [
        ("Body length was", "42.50 mm.", "Body length was 42.50 mm."),
        # A word that the end of the line broke becomes one word again
        ("a clear phylo-", "genetic structure", "a clear phylogenetic structure"),
        ("a clear phylo\u00ad", "genetic structure", "a clear phylogenetic structure"),
        # The hyphen stays before a capital letter or a digit, and after an acronym or a prefix
        ("the Finnish-", "Swedish expedition", "the Finnish-Swedish expedition"),
        ("the clade Myotis-", "2 of the tree", "the clade Myotis-2 of the tree"),
        ("a DNA-", "based method", "a DNA-based method"),
        ("records of non-", "volant mammals", "records of non-volant mammals"),
        ("a state-of-", "the-art method", "a state-of-the-art method"),
        # No space in a number range, after an opening bracket or before closing punctuation
        ("forearm 36.5-", "41.2 mm", "forearm 36.5-41.2 mm"),
        ("forearm 36.5\u2013", "41.2 mm", "forearm 36.5\u201341.2 mm"),
        ("the skulls were small (", "Table 2).", "the skulls were small (Table 2)."),
        ("the skulls were small (Table 2", "), and", "the skulls were small (Table 2), and"),
        ("the skull was larger", ", as in the north.", "the skull was larger, as in the north."),
    ],
)
def test_render_artifact_markdown_joins_a_continuation_as_mineru_joins_lines(
    head: str, tail: str, joined: str
) -> None:
    page = _page(1, [_text("p1", head), _text("p2", tail, continuation_of="p1")])
    assert render_artifact_markdown(_artifact(page.blocks)) == joined


def test_render_artifact_markdown_joins_only_rendered_paragraphs() -> None:
    page = _page(
        1,
        [
            _text("r1", "Smith J. 2001. A list of", role=BlockRole.REFERENCE),
            _text("p1", "Its parent is a reference.", continuation_of="r1"),
            _text("p2", "Its parent is not in the artifact.", continuation_of="gone"),
            _text("l1", "The first entry of a list", role=BlockRole.LIST),
            _text("p3", "Its parent is a list entry.", continuation_of="l1"),
            _text("l2", "A list entry.", role=BlockRole.LIST, continuation_of="p3"),
        ],
    )
    assert render_artifact_markdown(_artifact(page.blocks)).split("\n\n") == [
        "Its parent is a reference.",
        "Its parent is not in the artifact.",
        "The first entry of a list",
        "Its parent is a list entry.",
        "A list entry.",
    ]


def test_spaced_decimal_fallback_is_gated_to_legacy_mineru_artifacts() -> None:
    blocks = [
        ContentBlock(
            block_id="p0",
            order=0,
            kind=BlockKind.TEXT,
            role=BlockRole.BODY,
            content=TextContent(
                text="Body length was 4 2 . 5 0 mm (p < 0 . 0 5.); range 1.2 3 . 4 and 5 . 1 7 5 . 4 9."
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
                    TableCell(row=0, column=1, text="Value"),
                    TableCell(row=1, column=0, text="FA"),
                    TableCell(row=1, column=1, text="4 . 7 ± 0 . 9 4.0 – 6.0 (5 . 1 7 5 .49)"),
                ]
            ),
        ),
    ]
    legacy_mineru = ParserArtifact(
        schema_version=PARSER_ARTIFACT_SCHEMA_VERSION,
        checksum="a" * 64,
        parser=ParserInfo(name="mineru", version="7", configuration={}),
        pages=[Page(page_number=1, width=1.0, height=1.0, blocks=blocks)],
    )
    mineru_v8 = legacy_mineru.model_copy(
        update={"parser": ParserInfo(name="mineru", version="8", configuration={})}
    )
    default_v3 = legacy_mineru.model_copy(
        update={"parser": ParserInfo(name="default", version="3", configuration={})}
    )

    legacy_md = clean_markdown(render_artifact_markdown(legacy_mineru))
    assert "Body length was 42.50 mm (p < 0.05.); range 1.2 3.4 and 5.17 5.49." in legacy_md
    assert "| FA | 4.7 ± 0.9 4.0 – 6.0 (5.17 5 .49) |" in legacy_md

    v8_md = clean_markdown(render_artifact_markdown(mineru_v8))
    assert "4 2 . 5 0 mm" in v8_md
    assert "(5 . 1 7 5 .49)" in v8_md

    default_md = clean_markdown(render_artifact_markdown(default_v3))
    assert "4 2 . 5 0 mm" in default_md

    # Direct clean_markdown collapses $...$ math digits without touching plain prose
    assert clean_markdown("Table 1 . 2 specimens weighed $4 2 . 5 0$ g.") == (
        "Table 1 . 2 specimens weighed $42.50$ g."
    )
