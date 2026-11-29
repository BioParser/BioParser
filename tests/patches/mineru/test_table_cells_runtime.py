"""The table cell runtime the MinerU image patch installs, run on plain data."""

import importlib.util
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


def test_vlm_grid_filter_keeps_only_matching_coordinates() -> None:
    html = "<table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table>"
    measured = [
        {"row": 0, "col": 0, "bbox": [0.1, 0.1, 0.2, 0.2], "lines": []},
        {"row": 0, "col": 9, "bbox": [0.3, 0.1, 0.4, 0.2], "lines": []},
        {"row": 1, "col": 1, "bbox": [0.5, 0.3, 0.6, 0.4], "lines": []},
    ]
    filtered = _PATCH._filter_cells_to_vlm_grid(html, measured)
    assert [((c["row"], c["col"])) for c in filtered] == [(0, 0), (1, 1)]


def test_vlm_row_col_pass_trusts_model_indices_without_iou() -> None:
    html = "<table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table>"
    records = [
        {"row": 0, "col": 0, "bbox": [0, 0, 80, 10]},
        {"row": 1, "col": 1, "bbox": [55, 22, 95, 38]},
    ]
    task = {
        "angle": 0,
        "table_bbox": [0, 0, 100, 40],
        "page_size": [200, 200],
        "vlm_html": html,
    }
    saved = _PATCH._bioparser_vlm_cells_row_col(task, records)
    assert len(saved) == 2
    assert saved[0]["bbox"] == [0.0, 0.0, 0.4, 0.05]
    assert saved[0]["lines"] == []


def test_vlm_grid_filter_drops_cells_with_no_box_or_lines() -> None:
    html = "<table><tr><td>x</td></tr></table>"
    measured = [{"row": 0, "col": 0, "lines": []}]
    assert _PATCH._filter_cells_to_vlm_grid(html, measured) == []


def test_structure_cells_remap_row_by_bbox_when_vlm_html_differs() -> None:
    html = "<table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table>"
    # Model label (0,0) but ink sits in the second row band.
    record = {"row": 0, "col": 0, "bbox": [0, 22, 45, 38]}
    upright = {
        "angle": 0,
        "table_bbox": [0, 0, 100, 40],
        "page_size": [200, 200],
        "vlm_html": html,
        "ocr_result": [([[4, 24], [20, 24], [20, 36], [4, 36]], "c", 0.9)],
    }
    saved = _PATCH._bioparser_structure_cells(upright, [record])
    assert len(saved) == 1
    assert (saved[0]["row"], saved[0]["col"]) == (1, 0)
    assert saved[0]["lines"]


def test_structure_cells_drop_a_bbox_wider_than_vlm_colspan() -> None:
    html = "<table><tr><td>a</td><td>b</td><td>c</td><td>d</td></tr></table>"
    record = {"row": 0, "col": 0, "bbox": [0, 0, 80, 10]}
    upright = {
        "angle": 0,
        "table_bbox": [0, 0, 100, 40],
        "page_size": [200, 200],
        "vlm_html": html,
        "ocr_result": [([[2, 2], [12, 2], [12, 8], [2, 8]], "a", 0.9)],
    }
    assert _PATCH._bioparser_structure_cells(upright, [record]) == []
    narrow = {"row": 0, "col": 0, "bbox": [0, 0, 22, 10]}
    saved = _PATCH._bioparser_structure_cells(upright, [narrow])
    assert len(saved) == 1
    assert saved[0]["lines"]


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
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens), None))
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
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens), None))
    assert saved[(0, 0)]["lines"][0]["y0"] < saved[(1, 0)]["lines"][0]["y0"]
    assert _cell_text(saved[(0, 0)]) == "0.5"
    assert _cell_text(saved[(1, 0)]) == "0.5"


def test_vlm_match_keeps_a_multi_line_cell_together_beside_a_neighbour() -> None:
    html = "<table><tr><td>Mean age</td><td>Yes</td></tr></table>"
    tokens = [
        _token(2, 2, 20, 8, "Mean"),
        _token(52, 2, 70, 8, "Yes"),
        _token(2, 12, 14, 18, "age"),
    ]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens), None))
    assert _cell_text(saved[(0, 0)]) == "Meanage"
    assert len(saved[(0, 0)]["lines"]) == 2
    assert _cell_text(saved[(0, 1)]) == "Yes"


def test_vlm_match_uses_the_structure_band_to_choose_between_repeats() -> None:
    html = "<table><tr><td>7</td><td>7</td></tr></table>"
    tokens = [_token(2, 2, 8, 8, "7"), _token(52, 2, 58, 8, "7")]
    records = [
        {"row": 0, "col": 0, "bbox": [0, 0, 50, 40]},
        {"row": 0, "col": 1, "bbox": [50, 0, 100, 40]},
    ]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens), records))
    assert saved[(0, 0)]["lines"][0]["glyphs"][0]["x0"] == pytest.approx(0.02)
    assert saved[(0, 1)]["lines"][0]["glyphs"][0]["x0"] == pytest.approx(0.52)
    assert saved[(0, 0)]["bbox"] == pytest.approx([0.0, 0.0, 0.5, 1.0])


def test_vlm_match_ignores_a_structure_grid_that_disagrees() -> None:
    html = "<table><tr><td>a</td><td>b</td></tr></table>"
    tokens = [_token(2, 2, 8, 8, "a"), _token(52, 2, 58, 8, "b")]
    records = [{"row": 5, "col": 5, "bbox": [0, 0, 100, 40]}]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens), records))
    assert set(saved) == {(0, 0), (0, 1)}
    # The box is the ink, not the unrelated structure box.
    assert saved[(0, 0)]["bbox"] == pytest.approx([0.02, 0.05, 0.08, 0.2])


def test_vlm_match_tolerates_a_misread_character_and_skips_missing_text() -> None:
    html = "<table><tr><td>Hemoglobin</td><td>absent</td></tr></table>"
    tokens = [_token(2, 2, 40, 8, "Hemoglobln")]
    saved = _by_cell(_PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens), None))
    assert set(saved) == {(0, 0)}
    assert _cell_text(saved[(0, 0)]) == "Hemoglobln"


def test_vlm_match_leaves_a_rotated_crop_alone() -> None:
    task = _vlm_task("<table><tr><td>a</td></tr></table>", [_token(2, 2, 8, 8, "a")])
    task["angle"] = 90
    assert _PATCH._bioparser_match_vlm_cells(task, None) == []


def test_vlm_match_lines_map_onto_the_cell_text() -> None:
    from bioparser.parser.backend.mineru.tables import cells_with_geometry, table_from_html

    html = "<table><tr><td>Age</td><td>Sex</td></tr></table>"
    tokens = [_token(2, 2, 20, 8, "Age"), _token(52, 2, 70, 8, "Sex")]
    saved = _PATCH._bioparser_match_vlm_cells(_vlm_task(html, tokens), None)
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
    key = _PATCH._bioparser_token_key(text, [0, 0, 30, 10])
    # The dot is narrow. Equal slices would give every character 10 wide.
    exact = {key: [("1", 0.0, 12.0), (".", 12.0, 16.0), ("5", 16.0, 30.0)]}
    chars = _PATCH._bioparser_ocr_chars([(quad, text, 0.9)], exact)
    assert [(c["char"], c["x0"], c["x1"]) for c in chars] == [
        ("1", 0.0, 12.0),
        (".", 12.0, 16.0),
        ("5", 16.0, 30.0),
    ]
    equal = _PATCH._bioparser_ocr_chars([(quad, text, 0.9)], None)
    assert [(c["x0"], c["x1"]) for c in equal] == [(0.0, 10.0), (10.0, 20.0), (20.0, 30.0)]


def test_note_table_chars_keeps_recognizer_columns_per_line() -> None:
    import sys

    glyphs = Path(__file__).resolve().parents[3] / "docker/patches/mineru/glyph_edges"
    sys.path.insert(0, str(glyphs))
    try:
        task: dict[str, Any] = {}
        quad = [[0, 0], [30, 0], [30, 10], [0, 10]]
        info = [30, [2.0, 13.0, 22.0]]
        _PATCH._bioparser_note_table_chars(task, "1.5", "1.5", ("1.5", 0.9, info), quad)
        stored = task["bioparser_token_chars"][_PATCH._bioparser_token_key("1.5", [0, 0, 30, 10])]
        assert [char for char, _, _ in stored] == ["1", ".", "5"]
        assert stored[1][2] - stored[1][1] < stored[0][2] - stored[0][1] + 20
        other: dict[str, Any] = {}
        _PATCH._bioparser_note_table_chars(other, "1.5", "1.5", ("1.5", 0.9), quad)
        _PATCH._bioparser_note_table_chars(other, "x", "1.5", ("1.5", 0.9, info), quad)
        assert other == {}
    finally:
        sys.path.remove(str(glyphs))


def test_adopt_medium_prefers_slanet_when_wired_cells_sparse() -> None:
    wireless = [{"row": i, "col": 0, "bbox": [0, i, 1, i + 1]} for i in range(10)]
    wired = [{"row": i, "col": 0, "bbox": [0, 0, 100, 1]} for i in range(3)]
    html, records = _PATCH._bioparser_adopt_medium_geometry(
        wireless_html="<table/>",
        html_code="<table-wired/>",
        wired_cells=wired,
        wireless_records=wireless,
    )
    assert html == "<table/>"
    assert records is wireless


def test_wireless_cells_on_task_root() -> None:
    task = {
        "table_res": {"html": "<table/>"},
        "bioparser_cells": [{"row": 0, "col": 0, "bbox": [1, 1, 2, 2]}],
    }
    found = _PATCH._bioparser_task_wireless_cells(task)
    assert found == [{"row": 0, "col": 0, "bbox": [1, 1, 2, 2]}]
