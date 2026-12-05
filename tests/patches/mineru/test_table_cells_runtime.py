"""The table cell runtime the MinerU image patch installs, run on plain data."""

import importlib.util
import logging
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bioparser.parser.models import boxes_for_range

_RUNTIME = (
    Path(__file__).resolve().parents[3]
    / "docker"
    / "patches"
    / "mineru"
    / "table_cells"
    / "bioparser_tables.py"
)
_SPEC = importlib.util.spec_from_file_location("bioparser_tables", _RUNTIME)
assert _SPEC is not None and _SPEC.loader is not None
sys.path[:0] = [
    str(_RUNTIME.parent),
    str(_RUNTIME.parents[1]),
    str(_RUNTIME.parents[2]),
]
_PATCH = importlib.util.module_from_spec(_SPEC)
sys.modules["bioparser_tables"] = _PATCH
_SPEC.loader.exec_module(_PATCH)
_MATCH = sys.modules["bioparser_table_match"]

import table_cells.hooks as table_hooks
from patchkit.guard import clear_errors, take_errors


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


def test_basic_cells_place_a_sideways_crop_back_on_the_page() -> None:
    # The crop is 40 wide and 100 tall. OCR saw it upright, 100 wide and 40 tall.
    # A leftover structure rectangle is ignored.
    turned = {
        "angle": 90,
        "table_bbox": [100, 200, 140, 300],
        "page_size": [1000, 1000],
        "table_block": {"content": "<table><tr><td>Age</td><td>Sex</td></tr></table>"},
        "ocr_result": [
            ([[10, 5], [28, 5], [28, 14], [10, 14]], "Age", 0.9),
            ([[40, 5], [70, 5], [70, 14], [40, 14]], "Sex", 0.9),
        ],
    }
    saved = _by_cell(
        _PATCH._bioparser_structure_cells(turned, [{"row": 0, "col": 0, "bbox": [10, 5, 30, 15]}])
    )
    assert set(saved) == {(0, 0), (0, 1)}
    assert _cell_text(saved[(0, 0)]) == "Age"
    assert saved[(0, 0)]["bbox"][2] > saved[(0, 0)]["bbox"][0]


def test_a_formula_marker_between_the_halves_does_not_hide_the_number() -> None:
    html = "<table><tr><td>6 3 . 1 8   \\pm   5 . 8 4</td></tr></table>"
    task = {
        "angle": 0,
        "table_bbox": [0, 0, 100, 20],
        "page_size": [100, 20],
        "vlm_html": html,
        "ocr_result": [
            _token(30, 2, 50, 8, "63.18"),
            _token(52, 2, 60, 8, "<eq>\\pm</eq>"),
            _token(62, 2, 80, 8, "5.84"),
        ],
    }
    saved = _MATCH._bioparser_match_vlm_cells(task)
    assert len(saved) == 1
    assert _cell_text(saved[0]) == "63.18\\pm5.84"


def test_a_formula_that_holds_the_whole_number_still_matches() -> None:
    html = "<table><tr><td>6 3 . 1 8   \\pm   5 . 8 4</td></tr></table>"
    task = {
        "angle": 0,
        "table_bbox": [0, 0, 100, 20],
        "page_size": [100, 20],
        "vlm_html": html,
        "ocr_result": [_token(30, 2, 80, 8, "<eq>63.18 \\pm 5.84</eq>")],
    }
    saved = _MATCH._bioparser_match_vlm_cells(task)
    assert len(saved) == 1
    assert _cell_text(saved[0]) == "63.18\\pm5.84"


def test_basic_cells_read_the_crop_and_ignore_structure_rectangles() -> None:
    html = "<table><tr><td>GLS</td><td>0.3582</td></tr></table>"
    task = {
        "angle": 0,
        "table_bbox": [0, 0, 100, 40],
        "page_size": [100, 40],
        "table_block": {"content": html},
        "ocr_result": [_token(2, 2, 20, 8, "GLS"), _token(52, 2, 80, 8, "0.3582")],
    }
    wide = {"row": 0, "col": 0, "bbox": [0, 0, 100, 10]}
    saved = _by_cell(_PATCH._bioparser_structure_cells(task, [wide]))
    assert set(saved) == {(0, 0), (0, 1)}
    assert _cell_text(saved[(0, 1)]) == "0.3582"


def test_vlm_table_html_reads_nested_table_body() -> None:
    nested = {
        "type": "table",
        "content": [
            {"type": "table_caption", "content": "Cap"},
            {
                "type": "table_body",
                "content": "<table><tr><td>1</td></tr></table>",
            },
        ],
    }
    assert _PATCH._bioparser_vlm_table_html(nested) == "<table><tr><td>1</td></tr></table>"
    assert _PATCH._bioparser_vlm_table_html({"type": "table", "content": "<table/>"}) == "<table/>"


def test_cells_on_block_keeps_a_real_cell_list() -> None:
    assert _PATCH._cells_on_block({"bioparser_table_cells": [{"row": 0, "col": 0}]}) == {
        "cells": [{"row": 0, "col": 0}]
    }
    assert _PATCH._cells_on_block({"lines": [{"bbox": [0, 0.1, 1, 0.2]}]}) is None
    assert _PATCH._cells_on_block({"bioparser_table_cells": []}) is None
    assert _PATCH._cells_on_block("nope") is None


def test_tables_extension_merges_late_page_cells() -> None:
    pages = [
        {
            "page_idx": 0,
            "blocks": [
                {
                    "type": "table",
                    "index": 2,
                    "content": [
                        {
                            "type": "table_body",
                            "index": 2,
                            "bioparser_table_cells": [
                                {"row": 0, "col": 0, "bbox": [0.0, 0.0, 0.1, 0.1]}
                            ],
                        }
                    ],
                }
            ],
        }
    ]
    ext = _PATCH._bioparser_merge_tables_from_pages(None, pages)
    assert ext is not None
    block = ext["pages"][0]["blocks"][0]
    assert block["index"] == 2
    assert block["cells"][0]["row"] == 0


def _token(x0: float, y0: float, x1: float, y1: float, text: str) -> tuple[Any, str, float]:
    return ([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], text, 0.9)


def _vlm_task(html: str, tokens: list[Any]) -> dict[str, Any]:
    return {
        "angle": 0,
        "table_bbox": [0, 0, 100, 40],
        "page_size": [100, 40],
        "vlm_html": html,
        "ocr_result": tokens,
    }


def _by_cell(saved: list[dict[str, Any]]) -> dict[tuple[int, int], dict[str, Any]]:
    return {(item["row"], item["col"]): item for item in saved}


def _cell_text(item: dict[str, Any]) -> str:
    return "".join(glyph["t"] for line in item["lines"] for glyph in line["glyphs"])


def test_vlm_match_reads_each_cell_text_off_the_crop() -> None:
    html = "<table><tr><td>Age</td><td>Sex</td></tr><tr><td>41</td><td>F</td></tr></table>"
    tokens = [
        _token(2, 2, 20, 8, "Age"),
        _token(52, 2, 70, 8, "Sex"),
        _token(2, 22, 14, 28, "41"),
        _token(52, 22, 58, 28, "F"),
    ]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert {key: _cell_text(item) for key, item in saved.items()} == {
        (0, 0): "Age",
        (0, 1): "Sex",
        (1, 0): "41",
        (1, 1): "F",
    }
    glyphs = saved[(0, 0)]["lines"][0]["glyphs"]
    assert glyphs[0]["x0"] == pytest.approx(0.02)
    assert glyphs[-1]["x1"] == pytest.approx(0.20)


def test_vlm_match_repeated_values_each_take_their_own_ink() -> None:
    html = "<table><tr><td>0.5</td></tr><tr><td>0.5</td></tr></table>"
    tokens = [_token(2, 22, 20, 28, "0.5"), _token(2, 2, 20, 8, "0.5")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert saved[(0, 0)]["lines"][0]["y0"] < saved[(1, 0)]["lines"][0]["y0"]
    assert _cell_text(saved[(0, 0)]) == "0.5"
    assert _cell_text(saved[(1, 0)]) == "0.5"


def test_vlm_match_leaves_the_column_that_sits_between_a_wrapped_header() -> None:
    html = "<table><tr><td>Raksirang 4th September</td><td>Sandakpur</td></tr></table>"
    tokens = [
        _token(2, 2, 24, 8, "Raksirang"),
        _token(60, 2, 84, 8, "Sandakpur"),
        _token(2, 12, 40, 18, "4thSeptember"),
    ]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert _cell_text(saved[(0, 0)]) == "Raksirang4thSeptember"
    assert _cell_text(saved[(0, 1)]) == "Sandakpur"


def test_vlm_match_does_not_build_a_value_out_of_other_cells() -> None:
    html = "<table><tr><td>85</td><td>UAMI14850</td></tr><tr><td>14.1</td><td>14</td></tr></table>"
    tokens = [
        _token(2, 2, 12, 8, "85"),
        _token(40, 2, 80, 8, "UAMI14850"),
        _token(2, 14, 18, 20, "14.1"),
        _token(40, 14, 52, 20, "14"),
        _token(70, 14, 76, 20, "1"),
    ]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert _cell_text(saved[(0, 0)]) == "85"
    assert _cell_text(saved[(0, 1)]) == "UAMI14850"
    assert _cell_text(saved[(1, 0)]) == "14.1"
    assert _cell_text(saved[(1, 1)]) == "14"


def test_vlm_match_keeps_a_multi_line_cell_together_beside_a_neighbour() -> None:
    html = "<table><tr><td>Mean age</td><td>Yes</td></tr></table>"
    tokens = [
        _token(2, 2, 20, 8, "Mean"),
        _token(52, 2, 70, 8, "Yes"),
        _token(2, 12, 14, 18, "age"),
    ]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert _cell_text(saved[(0, 0)]) == "Meanage"
    assert len(saved[(0, 0)]["lines"]) == 2
    assert _cell_text(saved[(0, 1)]) == "Yes"


def test_vlm_match_uses_equal_slots_to_choose_between_repeats() -> None:
    html = "<table><tr><td>7</td><td>7</td></tr></table>"
    tokens = [_token(2, 2, 8, 8, "7"), _token(52, 2, 58, 8, "7")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert saved[(0, 0)]["lines"][0]["glyphs"][0]["x0"] == pytest.approx(0.02)
    assert saved[(0, 1)]["lines"][0]["glyphs"][0]["x0"] == pytest.approx(0.52)
    assert saved[(0, 0)]["bbox"] == pytest.approx([0.02, 0.05, 0.08, 0.2])


def test_vlm_match_aligns_repeated_values_in_order_without_anchors() -> None:
    # Every value repeats, so no row can be fitted. Rows 1 to 3 sit far above equal slots.
    html = "<table><tr><td>q</td></tr><tr><td>q</td></tr><tr><td>q</td></tr></table>"
    tokens = [_token(2, 2, 8, 6, "q"), _token(2, 8, 8, 12, "q"), _token(2, 14, 8, 18, "q")]
    task = _vlm_task(html, tokens)
    task["table_bbox"] = [0, 0, 100, 60]
    task["page_size"] = [100, 60]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(task))
    assert [saved[(row, 0)]["bbox"][1] for row in range(3)] == pytest.approx(
        [2 / 60, 8 / 60, 14 / 60]
    )


def test_vlm_match_fits_uneven_rows_from_unique_cells() -> None:
    # Equal rows would be 20 tall. The two 5.2 values sit 6 apart in the middle one.
    html = (
        "<table><tr><td>Name</td><td>M. cil UAMI 2738</td></tr>"
        "<tr><td>x1</td><td>5.2</td></tr><tr><td>x2</td><td>5.2</td></tr></table>"
    )
    tokens = [
        _token(52, 2, 70, 6, "M.cil"),
        _token(2, 8, 20, 12, "Name"),
        _token(52, 8, 70, 12, "UAMI"),
        _token(52, 14, 70, 18, "2738"),
        _token(2, 24, 10, 28, "x1"),
        _token(52, 24, 60, 28, "5.2"),
        _token(2, 30, 10, 34, "x2"),
        _token(52, 30, 60, 34, "5.2"),
    ]
    task = _vlm_task(html, tokens)
    task["table_bbox"] = [0, 0, 100, 60]
    task["page_size"] = [100, 60]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(task))
    assert _cell_text(saved[(0, 1)]) == "M.cilUAMI2738"
    assert len(saved[(0, 1)]["lines"]) == 3
    assert saved[(1, 1)]["bbox"][1] == pytest.approx(24 / 60)
    assert saved[(2, 1)]["bbox"][1] == pytest.approx(30 / 60)


def test_vlm_match_finds_a_wrapped_unique_header_outside_a_wrong_band() -> None:
    # Only the header column's words are read, so the neighbour between the lines is skipped.
    html = "<table><tr><td>Name</td><td>M. cil UAMI</td></tr></table>"
    tokens = [
        _token(52, 2, 70, 6, "M.cil"),
        _token(2, 8, 20, 12, "Name"),
        _token(52, 8, 70, 12, "UAMI"),
    ]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert _cell_text(saved[(0, 1)]) == "M.cilUAMI"
    assert _cell_text(saved[(0, 0)]) == "Name"


def test_vlm_match_reads_a_header_letter_the_vision_model_put_in_the_next_cell() -> None:
    html = "<table><tr><td>Country S</td><td>tart frequency</td></tr></table>"
    tokens = [_token(2, 2, 40, 8, "Country"), _token(52, 2, 96, 8, "Startfrequency")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert _cell_text(saved[(0, 0)]) == "Country"
    assert _cell_text(saved[(0, 1)]) == "tartfrequency"


def test_vlm_match_never_cuts_a_short_value_out_of_a_longer_token() -> None:
    html = "<table><tr><td>tart</td><td>x</td></tr></table>"
    tokens = [_token(2, 2, 30, 8, "Start"), _token(52, 2, 58, 8, "x")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert (0, 0) not in saved


def test_vlm_match_reads_a_superscript_digit_as_the_plain_digit() -> None:
    html = "<table><tr><td>M<sup>3</sup>-M<sup>3</sup></td><td>CM<sub>3</sub>L</td></tr></table>"
    tokens = [_token(2, 2, 40, 8, "M³-M³"), _token(52, 2, 80, 8, "CM₃L")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert set(saved) == {(0, 0), (0, 1)}


def test_vlm_match_reads_a_capital_i_the_recognizer_took_for_a_lowercase_l() -> None:
    html = "<table><tr><td>AEI</td><td>HFI</td></tr></table>"
    tokens = [_token(2, 2, 20, 8, "AEl"), _token(52, 2, 70, 8, "HFl")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert set(saved) == {(0, 0), (0, 1)}


def test_vlm_match_fits_rows_from_wrapped_cells_so_repeated_lines_keep_their_row() -> None:
    html = (
        "<table><tr><td>Name</td><td>Guild</td></tr>"
        "<tr><td>Alpha Beta Gamma</td><td>AEI AEI AEI</td></tr>"
        "<tr><td>Delta</td><td>AEI</td></tr>"
        "<tr><td>Eps Zeta</td><td>AEI AEI</td></tr></table>"
    )
    tokens = [
        _token(2, 2, 20, 6, "Name"),
        _token(52, 2, 70, 6, "Guild"),
        _token(2, 12, 20, 16, "Alpha"),
        _token(52, 12, 70, 16, "AEI"),
        _token(2, 18, 20, 22, "Beta"),
        _token(52, 18, 70, 22, "AEl"),
        _token(2, 24, 20, 28, "Gamma"),
        _token(52, 24, 70, 28, "AEI"),
        _token(2, 34, 20, 38, "Delta"),
        _token(52, 34, 70, 38, "AEI"),
        _token(2, 44, 20, 48, "Eps"),
        _token(52, 44, 70, 48, "AEI"),
        _token(2, 50, 20, 54, "Zeta"),
        _token(52, 50, 70, 54, "AEl"),
    ]
    task = _vlm_task(html, tokens)
    task["table_bbox"] = [0, 0, 100, 100]
    task["page_size"] = [100, 100]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(task))
    tops = {key: [line["y0"] for line in saved[key]["lines"]] for key in [(1, 1), (2, 1), (3, 1)]}
    assert tops[(1, 1)] == pytest.approx([0.12, 0.18, 0.24])
    assert tops[(2, 1)] == pytest.approx([0.34])
    assert tops[(3, 1)] == pytest.approx([0.44, 0.50])


def test_vlm_match_drops_latex_marks_the_crop_does_not_print() -> None:
    html = (
        "<table><tr><td>M^2-M^2</td><td>K_{mult}</td>"
        "<td>\\DeltaAICc</td><td>mvOUM_{prey\\_properties}</td></tr></table>"
    )
    tokens = [
        _token(2, 2, 30, 8, "M2-M2"),
        _token(40, 2, 70, 8, "Kmult"),
        _token(80, 2, 120, 8, "\u0394AICc"),
        _token(130, 2, 220, 8, "mvOUMprey_properties"),
    ]
    task = _vlm_task(html, tokens)
    task["table_bbox"] = [0, 0, 240, 40]
    task["page_size"] = [240, 40]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(task))
    assert set(saved) == {(0, 0), (0, 1), (0, 2), (0, 3)}


def test_vlm_match_reads_plus_minus_and_a_dagger_printed_as_a_plus() -> None:
    html = (
        "<table><tr><td>6.0\\dagger^{a,b} \\pm 1.1</td>"
        "<td>4.7^{b,c} \\pm 0.9</td><td>\\tau_{00}</td></tr></table>"
    )
    tokens = [
        _token(2, 2, 80, 8, "6.0+a,b \u00b1 1.1"),
        _token(90, 2, 150, 8, "4.7b,c \u00b1 0.9"),
        _token(160, 2, 190, 8, "\u03c400"),
    ]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert set(saved) == {(0, 0), (0, 1), (0, 2)}


def test_vlm_match_fits_a_column_from_its_body_when_the_header_wraps_wide() -> None:
    html = (
        "<table>"
        "<tr><td>Annual Precipitation</td><td>Seasonality</td></tr>"
        "<tr><td>Alpha</td><td>394</td></tr>"
        "<tr><td>Beta</td><td>220</td></tr>"
        "<tr><td>Gamma</td><td>220</td></tr>"
        "</table>"
    )
    tokens = [
        _token(10, 2, 230, 12, "Annual Precipitation"),
        _token(20, 2, 210, 12, "Seasonality"),
        _token(10, 32, 40, 42, "Alpha"),
        _token(160, 32, 190, 42, "394"),
        _token(10, 62, 40, 72, "Beta"),
        _token(160, 62, 190, 72, "220"),
        _token(10, 92, 40, 102, "Gamma"),
        _token(160, 92, 190, 102, "220"),
    ]
    task = _vlm_task(html, tokens)
    task["table_bbox"] = [0, 0, 300, 120]
    task["page_size"] = [300, 120]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(task))
    assert _cell_text(saved[(2, 1)]) == "220"
    assert _cell_text(saved[(3, 1)]) == "220"


def test_vlm_match_fills_a_fitted_hole_from_its_one_leftover_token() -> None:
    html = (
        "<table>"
        "<tr><td>Alpha</td><td>Beta</td><td>Gamma</td></tr>"
        "<tr><td>Delta</td><td>4.4-4.6</td><td>29.4^c \\pm 1.2</td></tr>"
        "<tr><td>Zeta</td><td>Eta</td><td>Theta</td></tr>"
        "</table>"
    )
    tokens = [
        _token(10, 2, 40, 10, "Alpha"),
        _token(100, 2, 140, 10, "Beta"),
        _token(220, 2, 280, 10, "Gamma"),
        _token(10, 32, 40, 40, "Delta"),
        _token(100, 32, 150, 40, "4.44.6"),
        _token(220, 32, 300, 40, "29.4\u00b0 \u00b1 1.2"),
        _token(10, 62, 40, 70, "Zeta"),
        _token(100, 62, 140, 70, "Eta"),
        _token(220, 62, 270, 70, "Theta"),
    ]
    task = _vlm_task(html, tokens)
    task["table_bbox"] = [0, 0, 320, 90]
    task["page_size"] = [320, 90]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(task))
    assert _cell_text(saved[(1, 1)]) == "4.44.6"
    assert _cell_text(saved[(1, 2)]) == "29.4\u00b0\u00b11.2"


def test_vlm_match_leaves_a_hole_when_its_leftover_token_is_a_different_word() -> None:
    html = (
        "<table>"
        "<tr><td>Alpha</td><td>Beta</td><td>Gamma</td></tr>"
        "<tr><td>Delta</td><td>Width</td><td>Epsilon</td></tr>"
        "<tr><td>Zeta</td><td>Eta</td><td>Theta</td></tr>"
        "</table>"
    )
    tokens = [
        _token(10, 2, 40, 10, "Alpha"),
        _token(100, 2, 140, 10, "Beta"),
        _token(220, 2, 280, 10, "Gamma"),
        _token(10, 32, 40, 40, "Delta"),
        _token(100, 32, 150, 40, "hello"),
        _token(220, 32, 280, 40, "Epsilon"),
        _token(10, 62, 40, 70, "Zeta"),
        _token(100, 62, 140, 70, "Eta"),
        _token(220, 62, 270, 70, "Theta"),
    ]
    task = _vlm_task(html, tokens)
    task["table_bbox"] = [0, 0, 320, 90]
    task["page_size"] = [320, 90]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(task))
    assert (1, 1) not in saved


def test_vlm_match_reads_a_dagger_the_crop_printed_as_a_dagger() -> None:
    html = "<table><tr><td>6.0\\dagger^{a,b}</td></tr></table>"
    tokens = [_token(2, 2, 50, 8, "6.0\u2020a,b")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert set(saved) == {(0, 0)}


def test_vlm_match_keeps_a_caret_the_ocr_also_printed() -> None:
    html = "<table><tr><td>R^2(lm)</td></tr></table>"
    tokens = [_token(2, 2, 40, 8, "R^\u00b2 (lm)")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert _cell_text(saved[(0, 0)]) == "R^\u00b2(lm)"


def test_a_sideways_line_keeps_one_band_per_letter() -> None:
    from bioparser.parser.backend.mineru.tables import cells_with_geometry, table_from_html

    cells = [
        {
            "row": 0,
            "col": 0,
            "bbox": [0.1, 0.1, 0.5, 0.2],
            "lines": [
                {
                    "y0": 0.1,
                    "y1": 0.2,
                    "glyphs": [
                        {"t": "A", "x0": 0.1, "x1": 0.3},
                        {"t": "B", "x0": 0.3, "x1": 0.5},
                    ],
                }
            ],
        }
    ]
    placed = _PATCH._bioparser_place_upright_cells(cells, 90, [100, 200, 140, 300], [1000, 1000])
    (line,) = placed[0]["lines"]
    assert [glyph["t"] for glyph in line["glyphs"]] == ["A", "B"]
    assert line["glyphs"][0]["y0"] != line["glyphs"][1]["y0"]
    table = table_from_html("<table><tr><td>AB</td></tr></table>")
    assert table is not None
    stored = cells_with_geometry(table.cells, {(0, 0): placed[0]})
    assert stored[0].lines[0].glyph_y0 is not None
    assert stored[0].lines[0].glyph_y0[0] != stored[0].lines[0].glyph_y0[1]


def test_vlm_cells_turn_a_sideways_table_back_onto_the_page() -> None:
    # The crop is 40 wide and 100 tall. OCR saw it on its side, 100 wide and 40 tall.
    html = "<table><tr><td>Age</td></tr></table>"
    task = _vlm_task(html, [_token(10, 5, 30, 15, "Age")])
    task["table_bbox"] = [100, 200, 140, 300]
    task["page_size"] = [1000, 1000]
    task["angle"] = 90
    task["table_block"] = {"content": [{"type": "table_body", "content": html}]}
    _PATCH._bioparser_attach_vlm_cells(task)
    cells = task["table_block"]["content"][0]["bioparser_table_cells"]
    assert cells[0]["bbox"] == pytest.approx([0.125, 0.210, 0.135, 0.230])


def test_vlm_match_reads_a_digit_one_the_recognizer_took_for_a_letter_l() -> None:
    html = "<table><tr><td>i1m3</td><td>11</td></tr></table>"
    tokens = [_token(2, 2, 30, 8, "ilm3"), _token(52, 2, 70, 8, "ll")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert set(saved) == {(0, 0), (0, 1)}


def test_vlm_match_reads_an_accented_i_as_i() -> None:
    html = "<table><tr><td>Tail</td><td>na\u00efve</td></tr></table>"
    tokens = [_token(2, 2, 30, 8, "Ta\u00ecl"), _token(52, 2, 90, 8, "naive")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert set(saved) == {(0, 0), (0, 1)}


def test_snap_leaves_an_unknown_column_on_the_fitted_edge() -> None:
    # Column 1 has no anchor, and its digits fill the gap. The white sliver beside
    # them is not a column boundary.
    chars = [item for i in range(8) for item in _line_chars(i, 30, 50)]
    edges = _MATCH._bioparser_snap_to_gutters([0, 20, 40, 80], {0: (0, 10), 2: (60, 80)}, chars)
    assert edges[1:] == [20, 40, 80]


def test_vlm_match_folds_unicode_twins() -> None:
    html = "<table><tr><td>5 \u00b5g</td><td>it\u2019s 10\u00ba</td></tr></table>"
    tokens = [_token(2, 2, 30, 8, "5 \u03bcg"), _token(52, 2, 90, 8, "it's 10\u00b0")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert set(saved) == {(0, 0), (0, 1)}


def _line_chars(token: int, x0: float, x1: float) -> list[dict[str, Any]]:
    return [{"token": token, "x0": x0, "x1": x1}]


def test_snap_moves_an_edge_into_the_gutter_when_a_header_hides_the_column_start() -> None:
    # Column 1's header sits at 60 to 90 but its body text starts at 30.
    chars = [item for i in range(10) for item in _line_chars(i, 30 + i % 3, 60)]
    chars += _line_chars(20, 0, 20) + _line_chars(21, 60, 90)
    edges = _MATCH._bioparser_snap_to_gutters([0, 45, 100], {0: (0, 20), 1: (60, 90)}, chars)
    assert 20 <= edges[1] <= 30


def test_snap_leaves_an_edge_alone_when_only_a_header_reaches_into_the_gap() -> None:
    chars = _line_chars(0, 0, 20) + _line_chars(1, 60, 90) + _line_chars(2, 30, 50)
    edges = _MATCH._bioparser_snap_to_gutters([0, 40, 100], {0: (0, 20), 1: (60, 90)}, chars)
    assert edges[1] == 40


def test_axis_edges_fit_gaps_between_known_lines() -> None:
    edges = _MATCH._bioparser_axis_edges({0: (10, 20), 2: (60, 70)}, 3, 100)
    assert edges == pytest.approx([0, 30, 50, 100])
    assert _MATCH._bioparser_axis_edges({0: (10, 20)}, 4, 100) is None


def test_vlm_match_tolerates_a_misread_character_and_skips_missing_text() -> None:
    html = "<table><tr><td>Hemoglobin</td><td>absent</td></tr></table>"
    tokens = [_token(2, 2, 40, 8, "Hemoglobln")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens)))
    assert set(saved) == {(0, 0)}
    assert _cell_text(saved[(0, 0)]) == "Hemoglobln"


def test_vlm_match_leaves_a_rotated_crop_alone() -> None:
    task = _vlm_task("<table><tr><td>a</td></tr></table>", [_token(2, 2, 8, 8, "a")])
    task["angle"] = 90
    assert _PATCH._bioparser_match_vlm_cells(task) == []


def test_vlm_match_lines_map_onto_the_cell_text() -> None:
    from bioparser.parser.backend.mineru.tables import cells_with_geometry, table_from_html

    html = "<table><tr><td>Age</td><td>Sex</td></tr></table>"
    tokens = [_token(2, 2, 20, 8, "Age"), _token(52, 2, 70, 8, "Sex")]
    saved = _PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens))
    table = table_from_html(html)
    assert table is not None
    cells = cells_with_geometry(table.cells, {(i["row"], i["col"]): i for i in saved})
    assert all(cell.lines and cell.bbox is not None for cell in cells)
    boxes = boxes_for_range(cells[0].lines, 0, 2)
    assert boxes[0].x0 == pytest.approx(0.02)
    assert boxes[0].x1 == pytest.approx(0.14)


def test_the_vlm_hook_is_marked_so_it_never_stacks() -> None:
    import sys

    patches = Path(__file__).resolve().parents[3] / "docker" / "patches"
    sys.path[:0] = [str(patches / "mineru"), str(patches)]
    from table_cells.hooks import VLM_GEOMETRY_HOOKS

    hook = VLM_GEOMETRY_HOOKS[0]
    assert hook.marker and hook.marker in hook.new


def test_ocr_chars_use_the_recognizer_edges_when_the_line_has_them() -> None:
    quad = [[0, 0], [30, 0], [30, 10], [0, 10]]
    text = "1.5"
    key = _MATCH._bioparser_token_key(text, [0, 0, 30, 10])
    # The dot is narrow. Equal slices would give every character 10 wide.
    exact = {key: [("1", 0.0, 12.0), (".", 12.0, 16.0), ("5", 16.0, 30.0)]}
    chars = _MATCH._bioparser_ocr_chars([(quad, text, 0.9)], exact)
    assert [(c["char"], c["x0"], c["x1"]) for c in chars] == [
        ("1", 0.0, 12.0),
        (".", 12.0, 16.0),
        ("5", 16.0, 30.0),
    ]
    equal = _MATCH._bioparser_ocr_chars([(quad, text, 0.9)], None)
    assert [(c["x0"], c["x1"]) for c in equal] == [(0.0, 10.0), (10.0, 20.0), (20.0, 30.0)]


def test_note_table_chars_keeps_recognizer_columns_per_line() -> None:
    import sys

    glyphs = Path(__file__).resolve().parents[3] / "docker/patches/mineru/glyph_edges"
    sys.path.insert(0, str(glyphs))
    try:
        task: dict[str, Any] = {}
        quad = [[0, 0], [30, 0], [30, 10], [0, 10]]
        info = [30, [2.0, 13.0, 22.0]]
        recognized = SimpleNamespace(columns=info)
        _MATCH._bioparser_note_table_chars(task, "1.5", "1.5", recognized, quad)
        stored = task["bioparser_token_chars"][_MATCH._bioparser_token_key("1.5", [0, 0, 30, 10])]
        assert [char for char, _, _ in stored] == ["1", ".", "5"]
        assert stored[1][2] - stored[1][1] < stored[0][2] - stored[0][1] + 20
        other: dict[str, Any] = {}
        _MATCH._bioparser_note_table_chars(other, "1.5", "1.5", ("1.5", 0.9), quad)
        _MATCH._bioparser_note_table_chars(other, "1.5", "1.5", ("1.5", 0.9, info), quad)
        _MATCH._bioparser_note_table_chars(other, "x", "1.5", recognized, quad)
        assert other == {}
    finally:
        sys.path.remove(str(glyphs))


def test_entry_points_return_no_cells_when_they_fail(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from patchkit import guard

    guard._reported.clear()

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("cells")

    monkeypatch.setattr(_PATCH, "_bioparser_cells_from_native", boom)
    monkeypatch.setattr(_PATCH, "_bioparser_match_vlm_cells", boom)
    monkeypatch.setattr(_MATCH, "_bioparser_quad_rect", boom)
    html = "<table><tr><td>A</td></tr></table>"
    block: dict[str, object] = {"content": html}
    task = {"table_block": block, "angle": 0, "table_res": {"html": html}}
    with caplog.at_level(logging.ERROR, logger="bioparser.patchkit"):
        _PATCH._bioparser_remember_native_cells(html, object(), object())
        _PATCH._bioparser_remember_native_cells(html, object(), object())
        monkeypatch.setattr(_PATCH, "_bioparser_native_cells", SimpleNamespace(get=boom, set=boom))
        assert _PATCH._bioparser_cells_matching(html) == []
        assert _PATCH._bioparser_structure_cells(task) == []
        _PATCH._bioparser_attach_vlm_cells(task)
        assert (
            _PATCH._bioparser_tagged_cells(
                [(0, 0, 1, object())], [0], boom, boom, boom, (1, 1), set()
            )
            == []
        )
        _MATCH._bioparser_note_table_chars({}, "A", "A", ("A", 1.0), [0, 0, 1, 1])
        _PATCH._bioparser_forget_native_cells()
    assert block["content"] == html
    assert "bioparser_table_cells" not in block
    messages = [record.getMessage() for record in caplog.records]
    for name in (
        "_bioparser_remember_native_cells",
        "_bioparser_cells_matching",
        "_bioparser_structure_cells",
        "_bioparser_attach_vlm_cells",
        "_bioparser_tagged_cells",
        "_bioparser_note_table_chars",
        "_bioparser_forget_native_cells",
    ):
        assert messages.count(f"patch function {name} failed") == 1


def test_span_keys_match_the_stored_table_parser() -> None:
    from bioparser.parser.backend.mineru.tables import table_from_html

    html = (
        "<table>"
        "<tr><th rowspan='2'>A</th><td>B</td><td colspan='2'>C</td></tr>"
        "<tr><td>D</td><td>E</td><td>F</td></tr>"
        "<tr><td colspan='2'>G</td><td>H</td><td>I</td></tr>"
        "</table>"
    )
    parser = _MATCH._VlmCellTexts()
    parser.feed(html)
    parser.close()
    table = table_from_html(html)
    assert table is not None
    stored = [(cell.row, cell.column) for cell in table.cells]
    assert stored == parser.order
    assert set(stored) == parser.keys


def test_vlm_geometry_error_stays_in_the_patch(caplog: pytest.LogCaptureFixture) -> None:
    def boom(*_args: object) -> None:
        raise RuntimeError("crop")

    window = next(
        hook for hook in table_hooks.VLM_GEOMETRY_HOOKS if hook.path.endswith("window.py")
    )
    fragment = textwrap.dedent(window.new)
    start = fragment.index("if effort")
    fragment = fragment[start:].replace(
        "bioparser_tables._bioparser_apply_vlm_table_cell_geometry(",
        "_boom(",
    )
    namespace: dict[str, Any] = {
        "_boom": boom,
        "effort": "high",
        "local_model_context": None,
        "window_model_list": [],
        "np_images": [],
    }
    exec("def _run():\n" + textwrap.indent(fragment, "    "), namespace)  # noqa: S102
    clear_errors()
    with caplog.at_level(logging.ERROR, logger="bioparser.patchkit"):
        assert namespace["_run"]() == []
    assert take_errors() == 1
    assert any(
        record.getMessage() == "patch function _bioparser_apply_vlm_table_cell_geometry failed"
        for record in caplog.records
    )
