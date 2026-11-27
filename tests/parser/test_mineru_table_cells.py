"""Table cell boxes copied out of MinerU, then mapped onto each cell."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bioparser.parser.backend.mineru.mapper import artifact_from_middle_json
from bioparser.parser.backend.mineru.schema import MINERU_VERSION
from bioparser.parser.models import TableContent, boxes_for_range
from bioparser.parser_names import MINERU_PARSER_NAME, PARSER_VERSIONS

_RUNTIME = (
    Path(__file__).resolve().parents[2]
    / "docker"
    / "patches"
    / "mineru"
    / "table_cells"
    / "bioparser_tables.py"
)
_SPEC = importlib.util.spec_from_file_location("bioparser_tables", _RUNTIME)
assert _SPEC is not None and _SPEC.loader is not None
_PATCH = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_PATCH)


def _forward(
    box: tuple[float, float, float, float], width: float, height: float, angle: int
) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = box
    if angle == 270:
        return height - y1, x0, height - y0, x1
    if angle == 90:
        return y0, width - x1, y1, width - x0
    if angle == 180:
        return width - x1, height - y1, width - x0, height - y0
    return box


def test_page_box_inverts_the_table_rotation() -> None:
    table = (100.0, 200.0, 500.0, 600.0)
    page = (1000.0, 1000.0)
    local = (10.0, 20.0, 40.0, 50.0)
    width, height = 400.0, 400.0
    for angle in (0, 90, 180, 270):
        upright = _forward(local, width, height, angle)
        restored = _PATCH._bioparser_page_box(upright, table, page, angle)
        assert restored is not None
        assert restored == pytest.approx(
            [
                (100.0 + local[0]) / 1000.0,
                (200.0 + local[1]) / 1000.0,
                (100.0 + local[2]) / 1000.0,
                (200.0 + local[3]) / 1000.0,
            ]
        )
    assert _PATCH._bioparser_page_box((0, 0, 1, 1), table, (0, 1000), 0) is None


def test_native_cell_keeps_a_superscript_between_its_letters() -> None:
    glyphs = [
        SimpleNamespace(source_index=0, text="H", bbox=(0, 10, 10, 20), visual_row=0),
        SimpleNamespace(source_index=1, text="2", bbox=(10, 2, 16, 10), visual_row=1),
        SimpleNamespace(source_index=2, text="O", bbox=(16, 10, 28, 20), visual_row=0),
    ]
    cell = SimpleNamespace(row=0, col=1, bbox=(0, 0, 40, 24), source_char_indices=(0, 1, 2))
    result = SimpleNamespace(cells=(cell,), text=SimpleNamespace(glyphs=glyphs))
    table = SimpleNamespace(table_bbox=(100, 200, 500, 600), page_size=(1000, 1000), angle=0)
    saved = _PATCH._bioparser_cells_from_native(result, table)
    assert [(item["row"], item["col"]) for item in saved] == [(0, 1)]
    lines = saved[0]["lines"]
    assert [[glyph["t"] for glyph in line["glyphs"]] for line in lines] == [["H"], ["2"], ["O"]]
    assert lines[1]["y0"] < lines[0]["y0"]


def test_a_turned_native_cell_keeps_its_box_without_lines() -> None:
    cell = SimpleNamespace(row=0, col=0, bbox=(0, 0, 40, 24), source_char_indices=(0,))
    glyph = SimpleNamespace(source_index=0, text="A", bbox=(0, 0, 10, 10), visual_row=0)
    result = SimpleNamespace(cells=(cell,), text=SimpleNamespace(glyphs=(glyph,)))
    table = SimpleNamespace(table_bbox=(0, 0, 100, 100), page_size=(100, 100), angle=180)
    saved = _PATCH._bioparser_cells_from_native(result, table)
    assert saved[0]["bbox"] == pytest.approx([0.6, 0.76, 1.0, 1.0])
    assert saved[0]["lines"] == []


def test_structure_cells_skip_a_rotated_crop_and_place_an_upright_token() -> None:
    record = {"row": 0, "col": 0, "bbox": [0, 0, 20, 10]}
    turned = {
        "angle": 90,
        "table_bbox": [10, 20, 40, 50],
        "page_size": [100, 100],
        "ocr_result": [],
    }
    assert _PATCH._bioparser_structure_cells(turned, [record]) == []
    upright = {
        "angle": 0,
        "table_bbox": [10, 20, 40, 50],
        "page_size": [100, 100],
        "ocr_result": [([[2, 2], [8, 2], [8, 6], [2, 6]], "Na&amp;", 0.9)],
    }
    saved = _PATCH._bioparser_structure_cells(upright, [record])
    assert saved[0]["bbox"] == pytest.approx([0.1, 0.2, 0.3, 0.3])
    assert saved[0]["lines"][0]["glyphs"] == [{"t": "Na&", "x0": 0.12, "x1": 0.18}]


def test_slanet_cells_drop_a_placeholder_box() -> None:
    records = _PATCH._bioparser_slanet_cells(
        [[0, 0, 0, 0], [1, 2, 5, 6]],
        [[0, 0, 0, 0], [1, 1, 2, 2]],
    )
    assert records == [{"row": 1, "col": 2, "bbox": [1.0, 2.0, 5.0, 6.0]}]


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
    assert raised.text == "H2O"
    assert raised.bbox is not None
    assert (raised.bbox.x0, raised.bbox.y1) == (0.12, 0.40)
    at = raised.text.index("2")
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
