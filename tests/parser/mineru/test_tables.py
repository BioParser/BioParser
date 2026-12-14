"""Table cell geometry from ``extensions.bioparser_tables``, mapped onto each cell."""

from typing import Any

import pytest
from stubs import boxes_for_range

from bioparser.parser.backend.mineru.mapper import artifact_from_middle_json
from bioparser.parser.backend.mineru.schema import MINERU_VERSION
from bioparser.parser.models import TableContent
from bioparser.parser_names import MINERU_PARSER_NAME, PARSER_VERSIONS


def _middle(html: str) -> dict[str, Any]:
    bbox = [0.1, 0.2, 0.8, 0.6]
    return {
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "metadata": {
            "file_suffix": "pdf",
            "producer": {"name": "mineru", "version": MINERU_VERSION},
        },
        "extensions": {
            "docvortex_layout": {
                "version": 1,
                "pages": [{"page_idx": 0, "width_pt": 600.0, "height_pt": 800.0}],
            }
        },
        "pages": [
            {
                "page_idx": 0,
                "blocks": [
                    {
                        "type": "table",
                        "index": 3,
                        "bbox": bbox,
                        "content": [
                            {
                                "type": "table_body",
                                "index": 3,
                                "bbox": bbox,
                                "content": html,
                            }
                        ],
                    }
                ],
            }
        ],
        "is_full_document": True,
    }


def test_a_cell_superscript_highlights_from_its_own_edges() -> None:
    html = "<table><tr><td>H<sup>2</sup>O</td><td>plain</td></tr></table>"
    middle = _middle(html)
    middle["extensions"]["bioparser_tables"] = {
        "version": 1,
        "pages": [
            {
                "page_idx": 0,
                "blocks": [
                    {
                        "index": 3,
                        "cells": [
                            {
                                "row": 0,
                                "col": 0,
                                "bbox": [0.12, 0.25, 0.40, 0.40],
                                "lines": [
                                    {
                                        "y0": 0.30,
                                        "y1": 0.34,
                                        "glyphs": [{"t": "H", "x0": 0.12, "x1": 0.16}],
                                    },
                                    {
                                        "y0": 0.26,
                                        "y1": 0.30,
                                        "glyphs": [{"t": "2", "x0": 0.16, "x1": 0.19}],
                                    },
                                    {
                                        "y0": 0.30,
                                        "y1": 0.34,
                                        "glyphs": [{"t": "O", "x0": 0.19, "x1": 0.23}],
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
    }
    artifact = artifact_from_middle_json(
        middle,
        checksum="b" * 64,
        parser_name=MINERU_PARSER_NAME,
        parser_version=PARSER_VERSIONS[MINERU_PARSER_NAME],
        configuration={"tier": "basic"},
    )
    content = artifact.pages[0].blocks[0].content
    assert isinstance(content, TableContent)
    raised, plain = content.cells
    assert raised.text == "H²O"
    assert raised.bbox is not None
    assert (raised.bbox.x0, raised.bbox.y1) == (0.12, 0.40)
    at = raised.text.index("²")
    boxes = boxes_for_range(raised.lines, at, at + 1)
    assert len(boxes) == 1
    assert boxes[0].x0 == pytest.approx(0.16)
    assert boxes[0].y0 == pytest.approx(0.26)
    assert plain.bbox is None
    assert plain.lines == []


def test_a_table_without_the_extension_keeps_empty_cells() -> None:
    artifact = artifact_from_middle_json(
        _middle("<table><tr><td>only</td></tr></table>"),
        checksum="c" * 64,
        parser_name=MINERU_PARSER_NAME,
        parser_version=PARSER_VERSIONS[MINERU_PARSER_NAME],
        configuration={"tier": "basic"},
    )
    content = artifact.pages[0].blocks[0].content
    assert isinstance(content, TableContent)
    assert content.cells[0].bbox is None
    assert content.cells[0].lines == []


def test_cells_with_geometry_keeps_the_cell_when_lines_do_not_fit_the_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from bioparser.parser.backend.mineru import tables as tables_mod
    from bioparser.parser.models import TableCell, TextLine

    bad = TextLine(
        start=0,
        end=4,
        y0=0.2,
        y1=0.3,
        x0=[0.1, 0.2, 0.3, 0.4],
        x1=[0.2, 0.3, 0.4, 0.5],
    )
    monkeypatch.setattr(tables_mod, "text_lines_for_block", lambda _text, _raw: [bad])
    cell = TableCell(row=0, column=0, text="ab")
    updated = tables_mod.cells_with_geometry(
        [cell],
        {(0, 0): {"bbox": [0.1, 0.2, 0.5, 0.4], "lines": [{"glyphs": []}]}},
    )
    assert updated == [cell]


def test_cell_lines_drop_glyph_spans_wider_than_the_measured_box() -> None:
    from bioparser.parser.backend.mineru.tables import _cell_lines, _lines_fit_cell
    from bioparser.parser.models import BoundingBox

    bbox = BoundingBox(x0=0.2, y0=0.3, x1=0.35, y1=0.4)
    raw = [
        {
            "y0": 0.31,
            "y1": 0.39,
            "glyphs": [{"t": "s", "x0": 0.2, "x1": 0.8}],
        }
    ]
    assert _cell_lines("short", raw, bbox) == []
    ok_raw = [
        {
            "y0": 0.31,
            "y1": 0.39,
            "glyphs": [{"t": "ok", "x0": 0.21, "x1": 0.29}],
        }
    ]
    lines = _cell_lines("ok", ok_raw, bbox)
    assert lines
    assert _lines_fit_cell(lines, bbox)


def test_html_table_parser_preserves_script_digits_and_ordinals_and_strips_footnote_marks() -> None:
    html = (
        "<table><tr>"
        "<td>CM<sup>3</sup></td>"
        "<td>CM<sub>3</sub></td>"
        "<td>2<sup>nd</sup> metacarpal</td>"
        "<td>41.3<sup>a</sup></td>"
        "<td>12.5<sup>*</sup></td>"
        "</tr></table>"
    )
    artifact = artifact_from_middle_json(
        _middle(html),
        checksum="d" * 64,
        parser_name=MINERU_PARSER_NAME,
        parser_version=PARSER_VERSIONS[MINERU_PARSER_NAME],
        configuration={"tier": "basic"},
    )
    content = artifact.pages[0].blocks[0].content
    assert isinstance(content, TableContent)
    assert [c.text for c in content.cells] == ["CM³", "CM₃", "2nd metacarpal", "41.3", "12.5"]
