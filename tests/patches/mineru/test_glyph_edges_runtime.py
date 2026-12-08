"""The runtime half of the glyph patch, which the MinerU image installs next to MinerU."""

import contextvars
import copy
import importlib.util
import logging
import math
import pickle
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_PATCHES = Path(__file__).resolve().parents[3] / "docker" / "patches"
sys.path[:0] = [str(_PATCHES), str(_PATCHES / "mineru")]

import glyph_edges.hooks as glyph_hooks
from patchkit.guard import clear_errors

_SPEC = importlib.util.spec_from_file_location(
    "bioparser_glyphs",
    Path(__file__).resolve().parents[3]
    / "docker"
    / "patches"
    / "mineru"
    / "glyph_edges"
    / "bioparser_glyphs.py",
)
assert _SPEC is not None and _SPEC.loader is not None
glyphs: Any = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(glyphs)


def _unit(box: Any) -> list[float]:
    return [value / 100 for value in box]


def test_keep_span_glyphs_keeps_the_parse_when_a_character_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from patchkit import guard

    guard._reported.clear()

    def boom(_char: object) -> None:
        raise RuntimeError("bad character")

    monkeypatch.setattr(glyphs, "char_box", boom)
    span = SimpleNamespace(content="a", metadata={"chars": [{"char": "a", "bbox": [0, 0, 1, 1]}]})
    with caplog.at_level(logging.ERROR, logger="bioparser.patchkit"):
        glyphs.keep_span_glyphs(span)
        glyphs.keep_span_glyphs(span)
    assert span.content == "a"
    assert "bioparser_glyphs" not in span.metadata
    assert len(caplog.records) == 1


def test_scaled_column_count_returns_the_given_count_when_scaling_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(_value: float) -> float:
        raise RuntimeError("bad ceil")

    monkeypatch.setattr(glyphs.math, "ceil", boom)
    assert glyphs.scaled_column_count(80, 1.0, 2.0) == 80.0


def test_attach_lines_clears_state_when_storing_fails() -> None:
    class _Document:
        def __init__(self) -> None:
            self._extensions: dict[str, object] = {}

        @property
        def extensions(self) -> dict[str, object]:
            return self._extensions

        @extensions.setter
        def extensions(self, _value: object) -> None:
            raise RuntimeError("store failed")

    glyphs.note_native_page_blocks(
        1,
        [
            {
                "bbox": [0.1, 0.2, 0.3, 0.4],
                "lines": [{"glyphs": [{"t": "z"}]}],
            }
        ],
    )
    glyphs._native_page.set(4)
    glyphs.start_capture()
    glyphs.note_flat(
        [
            {
                "index": 0,
                "lines": [{"bbox": [0, 0.1, 1, 0.2], "glyphs": [{"t": "a"}]}],
            }
        ]
    )
    glyphs.attach_lines(_Document())
    assert glyphs._captured.get() is None
    assert glyphs._native_page.get() is None
    glyphs.set_native_page(1)
    assert glyphs._pending_lines_for_block({"bbox": [0.1, 0.2, 0.3, 0.4]}) is None


def test_registered_extra_keeps_lines_and_a_cell_only_block() -> None:
    def cells(block: dict[str, object]) -> dict[str, object] | None:
        found = block.get("bioparser_table_cells")
        if isinstance(found, list) and found:
            return {"cells": found}
        return None

    glyphs.register_block_extra(cells)
    glyphs.register_block_extra(cells)
    try:
        glyphs.start_capture()
        glyphs.note_flat(
            [
                {
                    "index": 1,
                    "lines": [
                        {"bbox": [0, 0.1, 1, 0.2], "glyphs": [{"t": "a", "x0": 0.1, "x1": 0.2}]}
                    ],
                },
                {"index": 2, "bioparser_table_cells": [{"row": 0, "col": 0}]},
                {"index": False},
                {"index": 3},
            ]
        )
        pages = glyphs.attach_lines(SimpleNamespace(extensions={})).extensions["bioparser_lines"][
            "pages"
        ]
        blocks = pages[0]["blocks"]
        assert blocks[0]["index"] == 1
        assert blocks[0]["lines"][0]["y0"] == 0.1
        assert "cells" not in blocks[0]
        assert blocks[1] == {"index": 2, "cells": [{"row": 0, "col": 0}]}
        assert len(blocks) == 2
        assert glyphs._block_extras.count(cells) == 1
    finally:
        glyphs._block_extras.remove(cells)


def test_failing_block_extra_does_not_drop_lines() -> None:
    def boom(_block: dict[str, object]) -> dict[str, object]:
        raise RuntimeError("cells")

    glyphs._block_extras.append(boom)
    try:
        glyphs.start_capture()
        glyphs.note_flat(
            [
                {
                    "index": 0,
                    "lines": [{"bbox": [0, 0.1, 1, 0.2], "glyphs": [{"t": "a"}]}],
                }
            ]
        )
        pages = glyphs.attach_lines(SimpleNamespace(extensions={})).extensions["bioparser_lines"][
            "pages"
        ]
        assert pages[0]["blocks"][0]["lines"][0]["glyphs"] == [{"t": "a"}]
    finally:
        glyphs._block_extras.remove(boom)


def test_document_extension_is_stored_beside_lines() -> None:
    def tables(_captured: object, _middle: object) -> dict[str, object]:
        return {"bioparser_tables": {"version": 1}}

    glyphs.register_document_extension(tables)
    glyphs.register_document_extension(tables)
    try:
        glyphs.start_capture()
        glyphs.note_flat(
            [
                {
                    "index": 0,
                    "lines": [{"bbox": [0, 0.1, 1, 0.2], "glyphs": [{"t": "a"}]}],
                }
            ]
        )
        document = glyphs.attach_lines(SimpleNamespace(extensions={}))
        assert "bioparser_lines" in document.extensions
        assert document.extensions["bioparser_tables"] == {"version": 1}
        assert glyphs._document_extensions.count(tables) == 1
    finally:
        glyphs._document_extensions.remove(tables)


def test_failing_document_extension_keeps_lines_and_clears_state() -> None:
    def boom(_captured: object, _middle: object) -> dict[str, object]:
        raise RuntimeError("tables")

    glyphs._document_extensions.append(boom)
    clear_errors()
    glyphs.note_native_page_blocks(
        1,
        [
            {
                "bbox": [0.1, 0.2, 0.3, 0.4],
                "lines": [{"glyphs": [{"t": "z"}]}],
            }
        ],
    )
    glyphs._native_page.set(4)
    try:
        glyphs.start_capture()
        glyphs.note_flat(
            [
                {
                    "index": 0,
                    "lines": [{"bbox": [0, 0.1, 1, 0.2], "glyphs": [{"t": "a"}]}],
                }
            ]
        )
        document = glyphs.attach_lines(SimpleNamespace(extensions={}))
        lines = document.extensions["bioparser_lines"]
        assert lines["pages"][0]["blocks"][0]["index"] == 0
        assert lines["errors"] == 1
        assert "_pending_native" not in lines
        assert glyphs._captured.get() is None
        assert glyphs._native_page.get() is None
        glyphs.set_native_page(1)
        assert glyphs._pending_lines_for_block({"bbox": [0.1, 0.2, 0.3, 0.4]}) is None
    finally:
        glyphs._document_extensions.remove(boom)


def test_char_box_rejects_unusable_characters() -> None:
    assert glyphs.char_box({"char": "a", "bbox": [1, 2, 3, 4]}) == ("a", (1.0, 2.0, 3.0, 4.0))
    for bad in (
        None,
        {"char": "", "bbox": [1, 2, 3, 4]},
        {"char": "a", "bbox": None},
        {"char": "a", "bbox": [1, 2, 3]},
        {"char": "a", "bbox": ["x", 2, 3, 4]},
    ):
        assert glyphs.char_box(bad) is None


def test_attach_rebuilt_span_chars_adds_boxes_without_touching_text() -> None:
    first = SimpleNamespace(content="ab", metadata={"chars": []})
    second = SimpleNamespace(content="c", metadata={"chars": []})
    chars = [{"char": "a"}, {"char": "b"}, {"char": "c"}]
    glyphs.attach_rebuilt_span_chars([first, second], chars, [0, 0, 1])
    assert first.metadata["chars"] == [{"char": "a"}, {"char": "b"}]
    assert second.metadata["chars"] == [{"char": "c"}]
    assert first.content == "ab"


def test_attach_rebuilt_span_chars_ignores_a_short_or_missing_assignment() -> None:
    span = SimpleNamespace(content="ab", metadata={"chars": []})
    chars = [{"char": "a"}, {"char": "b"}]
    glyphs.attach_rebuilt_span_chars([span], chars, [0])
    glyphs.attach_rebuilt_span_chars([span], chars, None)
    assert span.metadata["chars"] == []
    glyphs.attach_rebuilt_span_chars([span], chars, [True, 0])
    assert span.metadata["chars"] == [{"char": "b"}]
    assert span.content == "ab"


def test_keep_span_glyphs_copies_valid_characters_only() -> None:
    span = SimpleNamespace(
        metadata={"chars": [{"char": "a", "bbox": [0, 0, 1, 1]}, {"char": "", "bbox": []}, 7]}
    )
    glyphs.keep_span_glyphs(span)
    assert span.metadata["bioparser_glyphs"] == [{"char": "a", "bbox": [0.0, 0.0, 1.0, 1.0]}]
    empty = SimpleNamespace(metadata={"chars": []})
    glyphs.keep_span_glyphs(empty)
    assert "bioparser_glyphs" not in empty.metadata


def test_line_glyphs_uses_saved_characters_and_formula_boxes() -> None:
    text = SimpleNamespace(
        type="text",
        metadata={"bioparser_glyphs": [{"char": "a", "bbox": [10, 0, 20, 10]}]},
    )
    formula = SimpleNamespace(type="eq", metadata={}, bbox=(30, 1, 50, 9), content="\\( x^2 \\)")
    other = SimpleNamespace(type="image", metadata={}, bbox=(0, 0, 1, 1), content="")
    result = glyphs.line_glyphs([text, formula, other], _unit, "eq")
    assert result == [
        {"t": "a", "x0": 0.1, "x1": 0.2},
        {"t": "", "x0": 0.3, "x1": 0.5, "y0": 0.01, "y1": 0.09, "latex": "x^2"},
    ]


def test_output_lines_pairs_members_with_frozen_glyphs() -> None:
    items = [{"bbox": [0, 0, 1, 1]}, {"bbox": [0, 1, 1, 2]}]
    members = [SimpleNamespace(bioparser_glyphs=[{"t": "a"}]), SimpleNamespace()]
    assert glyphs.output_lines(items, members) == [
        {"bbox": [0, 0, 1, 1], "glyphs": [{"t": "a"}]},
        {"bbox": [0, 1, 1, 2], "glyphs": []},
    ]
    assert glyphs.output_lines([{"bbox": 1}], None) == [{"bbox": 1}]


def test_output_lines_attach_nothing_when_the_pairing_is_unsafe() -> None:
    items = [{"bbox": [0, 0, 1, 1]}, {"bbox": [0, 1, 1, 2]}]
    members = [SimpleNamespace(bioparser_glyphs=[{"t": "a"}])]
    assert glyphs.output_lines(items, members) == [{"bbox": [0, 0, 1, 1]}, {"bbox": [0, 1, 1, 2]}]


def test_column_centers_use_the_middle_of_each_repeated_run() -> None:
    ids = [0, 5, 5, 5, 0, 7, 7]
    assert glyphs.column_centers(ids, [1, 5]) == [2.0, 5.5]


def test_ocr_chars_split_the_box_halfway_between_centers() -> None:
    result = glyphs.ocr_chars("ab", [10, [2, 8]], [0, 0, 100, 10])
    assert result == [
        {"char": "a", "bbox": [0.0, 0.0, 50.0, 10.0]},
        {"char": "b", "bbox": [50.0, 0.0, 100.0, 10.0]},
    ]


def test_scaled_column_count_drops_padding_out_to_the_model_width() -> None:
    # A short batch used to scale by 1.5/2 and leave the count at 75.
    assert glyphs.scaled_column_count(100, 1.5, 2) == 22.5


def test_scaled_column_count_keeps_the_wide_batch_ratio() -> None:
    assert glyphs.scaled_column_count(100, 8, 10) == 80


def test_ocr_chars_grows_a_short_column_count_to_the_last_center() -> None:
    result = glyphs.ocr_chars("ab", [4, [1, 8]], [0, 0, 100, 10])
    assert result is not None
    assert result[-1]["bbox"][2] == 100.0


@pytest.mark.parametrize(
    ("text", "info", "bbox"),
    [
        ("", [10, []], [0, 0, 100, 10]),
        ("ab", [10, [1]], [0, 0, 100, 10]),
        ("ab", [10, [1, 2]], [0, 0, 10, 100]),
        ("ab", [10, [1, 2]], [0, 0, 100]),
        ("ab", None, [0, 0, 100, 10]),
    ],
)
def test_ocr_chars_leaves_unplaceable_text_alone(text: str, info: Any, bbox: Any) -> None:
    assert glyphs.ocr_chars(text, info, bbox) is None


def test_sidecar_glyphs_drop_everything_on_one_bad_box() -> None:
    def page_box(box: Any) -> Any:
        return None if box is None else list(box)

    good = [{"char": "a", "bbox": [1, 2, 3, 4]}]
    assert glyphs.sidecar_glyphs(good, page_box) == [{"char": "a", "bbox": [1, 2, 3, 4]}]
    assert glyphs.sidecar_glyphs([*good, {"char": "b", "bbox": None}], page_box) is None
    assert glyphs.sidecar_glyphs([], page_box) is None


def _tagged(char: str, x0: float, y0: float, x1: float, y1: float, **extra: Any) -> dict[str, Any]:
    return {"char": char, "bbox": [x0, y0, x1, y1], **extra}


def test_tagged_lines_start_a_new_line_for_each_visual_row() -> None:
    chars = [
        _tagged("a", 0, 0, 10, 10),
        _tagged("b", 10, 1, 20, 11),
        _tagged("c", 0, 30, 10, 40),
        _tagged("h", 5, 0, 6, 10, text_is_visible=False),
        _tagged("\n", 0, 0, 1, 1),
    ]
    lines = glyphs.tagged_lines(chars, (100, 100))
    assert [[glyph["t"] for glyph in line["glyphs"]] for line in lines] == [["a", "b"], ["c"]]
    assert lines[0]["bbox"] == [0.0, 0.0, 0.2, 0.11]


def test_tagged_lines_ignore_a_bad_page_size() -> None:
    assert glyphs.tagged_lines([_tagged("a", 0, 0, 1, 1)], (0, 5)) == []
    assert glyphs.tagged_lines([_tagged("a", 0, 0, 1, 1)], None) == []


def _flat(index: int, glyph_text: str = "a") -> dict[str, Any]:
    return {"index": index, "lines": [{"bbox": [0, 0.1, 1, 0.2], "glyphs": [{"t": glyph_text}]}]}


def test_line_items_from_text_members_build_line_boxes() -> None:
    member = SimpleNamespace(bbox=(61.0, 654.0, 120.0, 665.0))
    items = glyphs.line_items_from_text_members([member], (612.0, 792.0), 0)
    assert items == [
        {
            "bbox": [
                pytest.approx(61 / 612),
                pytest.approx(654 / 792),
                pytest.approx(120 / 612),
                pytest.approx(665 / 792),
            ]
        }
    ]


def test_ensure_member_glyphs_reads_native_characters() -> None:
    member = SimpleNamespace(chars=[{"char": "a", "bbox": [10.0, 0.0, 12.0, 10.0]}])
    glyphs.ensure_member_glyphs([member], (100.0, 100.0))
    assert member.bioparser_glyphs == [{"t": "a", "x0": 0.1, "x1": 0.12}]


def test_ensure_member_glyphs_fills_empty_default_glyph_list() -> None:
    """Table annotation lines skip ``_compact_prepared_lines`` but still carry ``chars``."""
    member = SimpleNamespace(
        chars=[{"char": "T", "bbox": [10.0, 0.0, 12.0, 10.0]}],
        bioparser_glyphs=[],
    )
    glyphs.ensure_member_glyphs([member], (100.0, 100.0))
    assert member.bioparser_glyphs == [{"t": "T", "x0": 0.1, "x1": 0.12}]


def test_private_glyph_lines_keep_public_boxes_free_of_glyphs() -> None:
    public = [{"bbox": [0.0, 0.1, 1.0, 0.2]}]
    member = SimpleNamespace(bioparser_glyphs=[{"t": "x", "x0": 0.1, "x1": 0.2}])
    private = glyphs.private_glyph_lines(public, [member], (100.0, 100.0), 0)
    assert public == [{"bbox": [0.0, 0.1, 1.0, 0.2]}]
    assert private[0]["glyphs"] == [{"t": "x", "x0": 0.1, "x1": 0.2}]


def test_private_glyph_lines_use_members_when_the_block_has_no_public_lines() -> None:
    member = SimpleNamespace(
        bbox=(10.0, 20.0, 30.0, 28.0),
        bioparser_glyphs=[{"t": "f", "x0": 0.1, "x1": 0.2}],
    )
    private = glyphs.private_glyph_lines(None, [member], (100.0, 100.0), 0)
    assert private[0]["bbox"][0] == pytest.approx(0.1)
    assert private[0]["glyphs"] == [{"t": "f", "x0": 0.1, "x1": 0.2}]


def test_glyph_blocks_match_native_lines_by_bbox() -> None:
    glyphs.note_native_page_blocks(
        3,
        [
            {
                "bbox": [0.063, 0.249, 0.875, 0.257],
                "lines": [
                    {
                        "bbox": [0.063, 0.249, 0.875, 0.257],
                        "glyphs": [{"t": "a", "x0": 0.07, "x1": 0.08}],
                    }
                ],
            }
        ],
    )
    glyphs.set_native_page(3)
    glyphs.start_capture()
    glyphs.note_flat(
        [
            {
                "index": 6,
                "type": "table_caption",
                "bbox": [0.063, 0.249, 0.875, 0.257],
            }
        ]
    )
    glyphs.set_page_idx(3)
    pages = glyphs.attach_lines(SimpleNamespace(extensions={})).extensions["bioparser_lines"][
        "pages"
    ]
    assert pages[0]["blocks"][0]["lines"][0]["glyphs"] == [{"t": "a", "x0": 0.07, "x1": 0.08}]


def test_note_flat_reads_private_lines_when_public_lines_have_no_glyphs() -> None:
    glyphs.start_capture()
    glyphs.note_flat([{"index": 5, "type": "text", "lines": []}])
    caption = {
        "index": 5,
        "type": "caption",
        "lines": [{"bbox": [0.1, 0.24, 0.9, 0.25]}],
        "_lines": [{"bbox": [0.1, 0.24, 0.9, 0.25], "glyphs": [{"t": "T"}]}],
    }
    glyphs.note_flat([caption])
    pages = glyphs.attach_lines(SimpleNamespace(extensions={})).extensions["bioparser_lines"][
        "pages"
    ]
    assert pages[0]["blocks"] == [
        {"index": 5, "lines": [{"y0": 0.24, "y1": 0.25, "glyphs": [{"t": "T"}]}]}
    ]


def test_merge_blocks_keeps_richer_glyph_capture_on_same_index() -> None:
    glyphs.start_capture()
    glyphs.note_flat([_flat(0, "a")])
    weaker = {"index": 0, "lines": []}
    glyphs.note_flat([weaker])
    pages = glyphs.attach_lines(SimpleNamespace(extensions={})).extensions["bioparser_lines"][
        "pages"
    ]
    assert pages[0]["blocks"][0]["lines"][0]["glyphs"] == [{"t": "a"}]


def test_note_finished_page_reaches_nested_visual_children() -> None:
    glyphs.start_capture()
    nested = {
        "index": 6,
        "type": "table_caption",
        "_lines": [{"bbox": [0, 0.2, 1, 0.25], "glyphs": [{"t": "T"}]}],
    }
    table = {"index": 3, "type": "table", "content": [nested]}
    glyphs.note_finished_page([table])
    glyphs.set_page_idx(0)
    pages = glyphs.attach_lines(SimpleNamespace(extensions={})).extensions["bioparser_lines"][
        "pages"
    ]
    assert pages[0]["blocks"] == [
        {"index": 6, "lines": [{"y0": 0.2, "y1": 0.25, "glyphs": [{"t": "T"}]}]}
    ]


def test_note_flat_replaces_an_earlier_capture_on_the_same_index() -> None:
    glyphs.start_capture()
    glyphs.note_flat([_flat(0, "a")])
    glyphs.note_flat([_flat(0, "b")])
    pages = glyphs.attach_lines(SimpleNamespace(extensions={})).extensions["bioparser_lines"][
        "pages"
    ]
    assert pages[0]["blocks"][0]["lines"][0]["glyphs"] == [{"t": "b"}]


def test_capture_follows_a_page_through_renumbering_and_naming() -> None:
    glyphs.start_capture()
    glyphs.note_flat([_flat(0, "a"), {"index": 1, "lines": []}, _flat(2, "c")])
    glyphs.remap_open_page([5, 6, 7])
    glyphs.set_page_idx(3)
    glyphs.note_flat([_flat(0, "z")])
    document = SimpleNamespace(extensions={"kept": True})
    result = glyphs.attach_lines(document)
    assert result.extensions["kept"] is True
    pages = result.extensions["bioparser_lines"]["pages"]
    assert [page["page_idx"] for page in pages] == [3, None]
    assert [block["index"] for block in pages[0]["blocks"]] == [5, 7]
    assert pages[0]["blocks"][0]["lines"] == [{"y0": 0.1, "y1": 0.2, "glyphs": [{"t": "a"}]}]


def test_attach_lines_ends_the_capture() -> None:
    glyphs.start_capture()
    glyphs.note_flat([_flat(0)])
    glyphs.attach_lines(SimpleNamespace(extensions={}))
    glyphs.note_flat([_flat(0)])
    assert "bioparser_lines" not in glyphs.attach_lines(SimpleNamespace(extensions={})).extensions


def test_tagged_blocks_give_their_measured_lines_from_the_private_field() -> None:
    glyphs.start_capture()
    block = {"index": 0, "lines": [{"bbox": [0, 0, 1, 1]}], "_lines": _flat(0)["lines"]}
    glyphs.note_flat([block])
    pages = glyphs.attach_lines(SimpleNamespace(extensions={})).extensions["bioparser_lines"]
    assert pages["pages"][0]["blocks"][0]["lines"][0]["glyphs"] == [{"t": "a"}]


def test_attach_lines_leaves_a_document_without_glyphs_alone() -> None:
    glyphs.start_capture()
    document = SimpleNamespace(extensions={"kept": True})
    assert glyphs.attach_lines(document).extensions == {"kept": True}


def test_tagged_characters_keep_a_line_each() -> None:
    chars = [
        _tagged("A", 10.0, 10.0, 20.0, 22.0),
        _tagged("B", 24.0, 11.0, 34.0, 23.0),
        _tagged("C", 10.0, 40.0, 20.0, 52.0),
    ]
    lines = glyphs.tagged_lines(chars, (200.0, 100.0))
    assert len(lines) == 2
    assert [glyph["t"] for glyph in lines[0]["glyphs"]] == ["A", "B"]
    assert [glyph["t"] for glyph in lines[1]["glyphs"]] == ["C"]
    assert lines[0]["bbox"][1] == pytest.approx(0.10)
    assert lines[0]["bbox"][3] == pytest.approx(0.23)
    assert lines[1]["glyphs"][0]["x0"] == pytest.approx(0.05)
    assert lines[1]["bbox"][1] == pytest.approx(0.40)
    assert glyphs.tagged_lines([_tagged("A", 0, 0, 0, 1)], (10.0, 10.0)) == []


def test_recognizer_columns_place_each_character() -> None:
    chars = glyphs.ocr_chars("AB", [10.0, [1.0, 5.0]], [0.0, 10.0, 100.0, 30.0])
    assert chars is not None
    assert [item["char"] for item in chars] == ["A", "B"]
    assert chars[0]["bbox"] == pytest.approx([0.0, 10.0, 30.0, 30.0])
    assert chars[1]["bbox"] == pytest.approx([30.0, 10.0, 100.0, 30.0])
    assert glyphs.ocr_chars("A", [4.0, [1.0]], [0.0, 0.0, 10.0, 40.0]) is None
    assert glyphs.ocr_chars("AB", [10.0, [1.0]], [0.0, 0.0, 10.0, 4.0]) is None
    kept = glyphs.ocr_chars("ABCD", [10.0, [2.0, 6.0, 12.0, 16.0]], [0.0, 0.0, 160.0, 10.0])
    assert kept is not None
    assert [item["char"] for item in kept] == ["A", "B", "C", "D"]
    assert kept[-1]["bbox"][2] == pytest.approx(160.0)
    edges = [item["bbox"][0] for item in kept] + [kept[-1]["bbox"][2]]
    assert edges == sorted(set(edges))


def _hook_source(marker: str) -> str:
    found = [hook.new for hook in glyph_hooks.OCR_HOOKS if marker in hook.new]
    assert len(found) == 1, marker
    return textwrap.dedent(found[0])


def test_recognition_unpacks_as_text_and_score() -> None:
    item = glyphs.recognition("Hi", 0.9, [4.0, [1.0, 2.0]])
    text, score = item
    assert (text, score) == ("Hi", 0.9)
    assert len(item) == 2
    assert item.columns == [4.0, [1.0, 2.0]]
    assert isinstance(item, tuple)


def test_recognizer_repairs_a_nan_score_without_dropping_columns() -> None:
    rec_res = [
        glyphs.recognition("a", float("nan"), [8.0, [1.5]]),
        glyphs.recognition("b", 0.4, [3.0, [0.2]]),
    ]
    exec(  # noqa: S102
        _hook_source("replace_score"),
        {"math": math, "bioparser_glyphs": glyphs, "rec_res": rec_res},
    )
    repaired: Any
    kept: Any
    repaired, kept = rec_res
    assert (repaired[0], repaired[1]) == ("a", 0.0)
    assert repaired.columns == [8.0, [1.5]]
    assert (kept[0], kept[1]) == ("b", 0.4)
    assert kept.columns == [3.0, [0.2]]


def test_column_scaling_updates_the_attached_columns() -> None:
    item = glyphs.recognition("a", 0.5, [100.0, [1.0]])
    namespace: dict[str, Any] = {
        "return_word_box": True,
        "text": [item],
        "kwargs": {
            "wh_ratio_list": [1.0],
            "max_wh_ratio": 2.0,
            "rec_image_shape": None,
            "limited_min_width": None,
            "limited_max_width": None,
        },
        "bioparser_glyphs": glyphs,
    }
    exec(_hook_source("scale_recognition_columns"), namespace)  # noqa: S102
    assert item.columns is not None
    assert item.columns[0] != 100.0
    assert item.columns[1] == [1.0]


def test_onnx_recognizer_stores_a_word_box_and_still_returns_a_pair() -> None:
    class _Recognizer:
        img_c, img_h, img_w = 3, 48, 320

        def _decode(
            self, _ids: object, _scores: object, return_word_box: bool = False
        ) -> tuple[Any, ...]:
            if return_word_box:
                return "ab", 0.91, 20, [1.0, 4.0]
            return "ab", 0.91

    def stored(return_word_box: bool) -> object:
        namespace: dict[str, Any] = {
            "self": _Recognizer(),
            "batch_indices": [0],
            "ids": [None],
            "scores": [None],
            "return_word_box": return_word_box,
            "width_list": [1.2],
            "max_wh_ratio": 2.0,
            "rec_res": [None],
            "bioparser_glyphs": glyphs,
        }
        exec(_hook_source("text, conf, column_count, centers = decoded"), namespace)  # noqa: S102
        return namespace["rec_res"][0]

    pair = stored(False)
    assert pair == ("ab", 0.91)
    word_box = stored(True)
    assert isinstance(word_box, glyphs.Recognition)
    text, score = word_box
    assert (text, score) == ("ab", 0.91)
    assert len(word_box) == 2
    assert word_box.columns[1] == [1.0, 4.0]


def test_recognition_copy_and_pickle_keep_columns() -> None:
    # The image installs this file as a real module. Pickle looks it up by name.
    sys.modules["bioparser_glyphs"] = glyphs
    original = glyphs.Recognition("ab", 0.9, [2, [1.0, 4.0]])
    try:
        pickled = pickle.loads(pickle.dumps(original))
    finally:
        sys.modules.pop("bioparser_glyphs", None)
    clones = (
        copy.copy(original),
        copy.deepcopy(original),
        pickled,
    )
    for clone in clones:
        assert clone == ("ab", 0.9)
        assert clone.columns == [2, [1.0, 4.0]]
    clones[1].columns[1][0] = 9.0
    assert original.columns is not None
    assert original.columns[1][0] == 1.0


def test_pending_native_lines_stay_on_their_own_document() -> None:
    """Two parses in one process must not clear each other's native lines."""

    def remember(letter: str) -> None:
        glyphs.note_native_page_blocks(
            1,
            [
                {
                    "bbox": [0.1, 0.2, 0.3, 0.4],
                    "lines": [{"glyphs": [{"t": letter}]}],
                }
            ],
        )

    def letter_on_page() -> str | None:
        glyphs.start_capture()
        glyphs.set_native_page(1)
        lines = glyphs._pending_lines_for_block({"bbox": [0.1, 0.2, 0.3, 0.4]})
        if not isinstance(lines, list) or not lines:
            return None
        glyphs_on_line = lines[0].get("glyphs")
        if not isinstance(glyphs_on_line, list) or not glyphs_on_line:
            return None
        text = glyphs_on_line[0].get("t")
        return text if isinstance(text, str) else None

    first = contextvars.Context()
    second = contextvars.Context()
    first.run(lambda: remember("a"))
    second.run(lambda: remember("b"))
    first.run(lambda: glyphs.attach_lines(SimpleNamespace(extensions={})))
    assert second.run(letter_on_page) == "b"
    second.run(lambda: glyphs.attach_lines(SimpleNamespace(extensions={})))


def test_detection_ocr_reads_text_and_score_from_a_word_box() -> None:
    block: dict[str, Any] = {"bbox": [0.0, 0.0, 100.0, 20.0]}
    namespace: dict[str, Any] = {
        "need_ocr_list": [(None, block)],
        "ocr_result_list": [glyphs.recognition("Hi", 0.876, [10.0, [1.0, 5.0]])],
        "bioparser_glyphs": glyphs,
        "items_to_remove": [],
    }
    exec(_hook_source('getattr(ocr_result, "columns"'), namespace)  # noqa: S102
    assert block["text"] == "Hi"
    assert block["score"] == 0.876
    assert block["bioparser_chars"][0]["char"] == "H"
