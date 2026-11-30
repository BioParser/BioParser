"""Table cell geometry MinerU measures, kept for ``extensions.bioparser_tables``.

Runs after the glyph patch. Each hook in ``hooks.py`` is a call into this module.
Vision cells are read in ``bioparser_table_match``.
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from contextvars import ContextVar
from html.parser import HTMLParser
from typing import Any

from bioparser_table_match import (  # type: ignore[import-not-found]
    _bioparser_crop_box,
    _bioparser_match_vlm_cells,
    _bioparser_note_table_chars,  # noqa: F401
    _bioparser_quad_rect,
    _vlm_equal_crop_slots,
    _vlm_html_grid_meta,
    _vlm_parse_span,
    _VlmHtmlGridMeta,
)


def _bioparser_page_box(
    local: Any,
    table_bbox: Any,
    page_size: Any,
    angle: Any,
) -> list[float] | None:
    """A table-local box, turned back onto the page and normalized to it."""
    try:
        x0, y0, x1, y1 = (float(value) for value in local)
        left, top, right, bottom = (float(value) for value in table_bbox)
        width, height = (float(value) for value in page_size)
        turn = int(angle or 0) % 360
    except (TypeError, ValueError):
        return None
    table_width = right - left
    table_height = bottom - top
    if width <= 0 or height <= 0 or table_width <= 0 or table_height <= 0 or x1 < x0 or y1 < y0:
        return None
    if turn == 90:
        rel = (table_width - y1, x0, table_width - y0, x1)
    elif turn == 270:
        rel = (y0, table_height - x1, y1, table_height - x0)
    elif turn == 180:
        rel = (table_width - x1, table_height - y1, table_width - x0, table_height - y0)
    else:
        rel = (x0, y0, x1, y1)
    page = (left + rel[0], top + rel[1], left + rel[2], top + rel[3])
    box = (
        min(max(page[0] / width, 0.0), 1.0),
        min(max(page[1] / height, 0.0), 1.0),
        min(max(page[2] / width, 0.0), 1.0),
        min(max(page[3] / height, 0.0), 1.0),
    )
    if box[2] < box[0] or box[3] < box[1]:
        return None
    return [box[0], box[1], box[2], box[3]]


def _bioparser_cells_from_native(result: Any, table_input: Any) -> list[dict[str, object]]:
    """Cell boxes, and glyph lines when the table is upright."""
    cells = getattr(result, "cells", None)
    text = getattr(result, "text", None)
    glyphs = getattr(text, "glyphs", ()) if text is not None else ()
    table_bbox = getattr(table_input, "table_bbox", None)
    page_size = getattr(table_input, "page_size", None)
    angle = getattr(table_input, "angle", 0)
    if not isinstance(cells, (list, tuple)):
        return []
    by_source: dict[int, object] = {}
    for glyph in glyphs or ():
        source = getattr(glyph, "source_index", None)
        if isinstance(source, int) and not isinstance(source, bool):
            by_source.setdefault(source, glyph)
    try:
        turn = int(angle or 0) % 360
    except (TypeError, ValueError):
        turn = 0
    saved: list[dict[str, object]] = []
    for cell in cells:
        row = getattr(cell, "row", None)
        column = getattr(cell, "col", None)
        if (
            isinstance(row, bool)
            or isinstance(column, bool)
            or not isinstance(row, int)
            or not isinstance(column, int)
        ):
            continue
        local = getattr(cell, "bbox", None)
        item: dict[str, object] = {"row": row, "col": column, "lines": []}
        box = _bioparser_page_box(local, table_bbox, page_size, turn)
        if box is not None:
            item["bbox"] = box
        if turn == 0:
            chosen: list[object] = []
            indexes = getattr(cell, "source_char_indices", ()) or ()
            for source in indexes:
                glyph = by_source.get(source)
                if glyph is not None:
                    chosen.append(glyph)
            if not chosen and local is not None and isinstance(local, Sequence):
                for glyph in glyphs or ():
                    glyph_box = getattr(glyph, "bbox", None)
                    if not isinstance(glyph_box, Sequence) or len(glyph_box) < 4:
                        continue
                    try:
                        center_x = (float(glyph_box[0]) + float(glyph_box[2])) / 2
                        center_y = (float(glyph_box[1]) + float(glyph_box[3])) / 2
                        inside = float(local[0]) <= center_x <= float(local[2]) and float(
                            local[1]
                        ) <= center_y <= float(local[3])
                    except (TypeError, ValueError, IndexError):
                        continue
                    if inside:
                        chosen.append(glyph)
            lines: list[dict[str, object]] = []
            glyph_items: list[dict[str, object]] = []
            tops: list[float] = []
            bottoms: list[float] = []
            current_visual: int | None = None
            for glyph in chosen:
                visual = getattr(glyph, "visual_row", 0)
                if isinstance(visual, bool) or not isinstance(visual, int):
                    visual = 0
                if current_visual is not None and visual != current_visual and glyph_items:
                    lines.append({"y0": min(tops), "y1": max(bottoms), "glyphs": glyph_items})
                    glyph_items = []
                    tops = []
                    bottoms = []
                current_visual = visual
                glyph_text = getattr(glyph, "text", "")
                if not isinstance(glyph_text, str) or glyph_text == "":
                    continue
                page_box = _bioparser_page_box(
                    getattr(glyph, "bbox", None), table_bbox, page_size, 0
                )
                if page_box is None:
                    continue
                glyph_items.append({"t": glyph_text, "x0": page_box[0], "x1": page_box[2]})
                tops.append(page_box[1])
                bottoms.append(page_box[3])
            if glyph_items:
                lines.append({"y0": min(tops), "y1": max(bottoms), "glyphs": glyph_items})
            item["lines"] = lines
        if "bbox" in item or item["lines"]:
            saved.append(item)
    return saved


def _bioparser_slanet_cells(cell_bboxes: Any, logic_points: Any) -> list[dict[str, object]]:
    """One crop-space box per structure cell that the wireless model actually drew."""
    try:
        boxes = list(cell_bboxes)
        points = list(logic_points)
    except TypeError:
        return []
    if len(boxes) != len(points):
        return []
    records: list[dict[str, object]] = []
    for box, point in zip(boxes, points, strict=True):
        try:
            values = [float(value) for value in box]
            point_values = [int(value) for value in point]
        except (TypeError, ValueError):
            continue
        if len(values) == 8:
            rect = [min(values[0::2]), min(values[1::2]), max(values[0::2]), max(values[1::2])]
        elif len(values) >= 4:
            rect = values[:4]
        else:
            continue
        if rect[2] <= rect[0] or rect[3] <= rect[1] or all(abs(value) < 1e-6 for value in rect):
            continue
        if len(point_values) < 4:
            continue
        records.append({"row": point_values[0], "col": point_values[2], "bbox": rect})
    return records


def _bioparser_rect_overlap_fraction(inner: Sequence[float], outer: Sequence[float]) -> float:
    """Share of ``inner`` area that lies inside ``outer``."""
    try:
        ix0, iy0, ix1, iy1 = (float(v) for v in inner[:4])
        ox0, oy0, ox1, oy1 = (float(v) for v in outer[:4])
    except (TypeError, ValueError, IndexError):
        return 0.0
    iw, ih = ix1 - ix0, iy1 - iy0
    if iw <= 0 or ih <= 0:
        return 0.0
    overlap_w = max(0.0, min(ix1, ox1) - max(ix0, ox0))
    overlap_h = max(0.0, min(iy1, oy1) - max(iy0, oy0))
    return (overlap_w * overlap_h) / (iw * ih)


def _bioparser_max_cell_size(
    colspan: int,
    rowspan: int,
    ncols: int,
    nrows: int,
    table_width: float,
    table_height: float,
    *,
    slack: float = 1.2,
) -> tuple[float, float]:
    if ncols < 1 or nrows < 1 or table_width <= 0 or table_height <= 0:
        return table_width * slack, table_height * slack
    return (
        (colspan / ncols) * table_width * slack,
        (rowspan / nrows) * table_height * slack,
    )


def _bioparser_crop_bbox_plausible(
    raw: Sequence[float],
    colspan: int,
    rowspan: int,
    ncols: int,
    nrows: int,
    table_width: float,
    table_height: float,
) -> bool:
    try:
        w = float(raw[2]) - float(raw[0])
        h = float(raw[3]) - float(raw[1])
    except (TypeError, ValueError, IndexError):
        return False
    if w <= 0 or h <= 0:
        return False
    max_w, max_h = _bioparser_max_cell_size(
        colspan, rowspan, ncols, nrows, table_width, table_height
    )
    return w <= max_w and h <= max_h


def _bioparser_rect_iou(left: Sequence[float], right: Sequence[float]) -> float:
    try:
        ax0, ay0, ax1, ay1 = (float(v) for v in left[:4])
        bx0, by0, bx1, by1 = (float(v) for v in right[:4])
    except (TypeError, ValueError, IndexError):
        return 0.0
    ix0 = max(ax0, bx0)
    iy0 = max(ay0, by0)
    ix1 = min(ax1, bx1)
    iy1 = min(ay1, by1)
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax1 - ax0) * max(0.0, ay1 - ay0)
    area_b = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
    union = area_a + area_b - inter
    if union <= 0:
        return 0.0
    return inter / union


def _vlm_anchor_for_crop_bbox(
    raw: Sequence[float],
    meta: _VlmHtmlGridMeta,
    table_width: float,
    table_height: float,
) -> tuple[int, int] | None:
    """Pick the VLM anchor whose nominal slot best overlaps a measured crop box."""
    slots = _vlm_equal_crop_slots(meta, table_width, table_height)
    if not slots:
        return None
    best: tuple[int, int] | None = None
    best_iou = 0.0
    for key, slot in slots.items():
        iou = _bioparser_rect_iou(raw, slot)
        if iou > best_iou:
            best_iou = iou
            best = key
    return best if best_iou >= 0.08 else None


def _bioparser_vlm_cells_row_col(table_task: Any, records: Any) -> list[dict[str, object]]:
    """VLM geometry pass: model ``(row,col)`` + crop boxes, filtered to the vision HTML grid."""
    if not isinstance(table_task, dict) or not isinstance(records, list) or not records:
        return []
    try:
        angle = int(table_task.get("angle") or 0) % 360
    except (TypeError, ValueError):
        return []
    if angle != 0:
        return []
    origin = table_task.get("table_bbox")
    page_size = table_task.get("page_size")
    if not isinstance(origin, (list, tuple)) or len(origin) != 4:
        return []
    if not isinstance(page_size, (list, tuple)) or len(page_size) != 2:
        return []
    vlm_html = table_task.get("vlm_html")
    if not isinstance(vlm_html, str) or not vlm_html.strip():
        return []
    keys = _vlm_html_cell_keys(vlm_html)
    if not keys:
        return []
    saved: list[dict[str, object]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        row = record.get("row")
        column = record.get("col")
        raw = record.get("bbox")
        if (
            isinstance(row, bool)
            or isinstance(column, bool)
            or not isinstance(row, int)
            or not isinstance(column, int)
            or not isinstance(raw, Sequence)
            or len(raw) < 4
        ):
            continue
        if (row, column) not in keys:
            continue
        unit = _bioparser_crop_box(raw, origin, page_size)
        if unit is None:
            continue
        saved.append({"row": row, "col": column, "bbox": unit, "lines": []})
    return saved


def _bioparser_structure_cells(table_task: Any, records: Any) -> list[dict[str, object]]:
    """Upright structure-model cells, with one line per OCR token that landed inside."""
    if not isinstance(table_task, dict) or not isinstance(records, list) or not records:
        return []
    try:
        angle = int(table_task.get("angle") or 0) % 360
    except (TypeError, ValueError):
        return []
    if angle != 0:
        return []
    origin = table_task.get("table_bbox")
    page_size = table_task.get("page_size")
    if not isinstance(origin, (list, tuple)) or len(origin) != 4:
        return []
    if not isinstance(page_size, (list, tuple)) or len(page_size) != 2:
        return []
    vlm_html = table_task.get("vlm_html")
    grid_meta = (
        _vlm_html_grid_meta(vlm_html) if isinstance(vlm_html, str) and vlm_html.strip() else None
    )
    try:
        table_width = float(origin[2]) - float(origin[0])
        table_height = float(origin[3]) - float(origin[1])
    except (TypeError, ValueError, IndexError):
        table_width = 0.0
        table_height = 0.0
    tokens = []
    for item in table_task.get("ocr_result") or []:
        if not isinstance(item, (list, tuple)) or len(item) < 2 or not isinstance(item[1], str):
            continue
        rect = _bioparser_quad_rect(item[0])
        text = html.unescape(item[1])
        if rect is None or text == "":
            continue
        tokens.append((rect, text))
    saved: list[dict[str, object]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        row = record.get("row")
        column = record.get("col")
        raw = record.get("bbox")
        if (
            isinstance(row, bool)
            or isinstance(column, bool)
            or not isinstance(row, int)
            or not isinstance(column, int)
            or not isinstance(raw, Sequence)
            or len(raw) < 4
        ):
            continue
        if grid_meta is not None:
            model_key = (row, column)
            slots = _vlm_equal_crop_slots(grid_meta, table_width, table_height)
            model_slot = slots.get(model_key) if model_key in grid_meta.keys else None
            model_iou = (
                _bioparser_rect_iou(raw, model_slot) if isinstance(model_slot, list) else 0.0
            )
            remapped = False
            if model_key in grid_meta.keys and model_iou >= 0.12:
                row, column = model_key
            else:
                placed = _vlm_anchor_for_crop_bbox(raw, grid_meta, table_width, table_height)
                if placed is not None:
                    row, column = placed
                    remapped = placed != model_key
            key = (row, column)
            if key not in grid_meta.keys:
                continue
            rowspan, colspan = grid_meta.spans.get(key, (1, 1))
            slot = slots.get(key)
            slot_iou = _bioparser_rect_iou(raw, slot) if isinstance(slot, list) else 0.0
            plausible = _bioparser_crop_bbox_plausible(
                raw,
                colspan,
                rowspan,
                grid_meta.ncols,
                grid_meta.nrows,
                table_width,
                table_height,
            )
            if remapped:
                if not plausible and ((colspan == 1 and rowspan == 1) or slot_iou < 0.12):
                    continue
            elif not plausible and model_iou < 0.45:
                continue
        lines = []
        for rect, text in tokens:
            if _bioparser_rect_overlap_fraction(rect, raw) < 0.55:
                continue
            token_unit = _bioparser_crop_box(rect, origin, page_size)
            if token_unit is None:
                continue
            crop_unit = _bioparser_crop_box(raw, origin, page_size)
            if crop_unit is None:
                continue
            gx0 = max(token_unit[0], crop_unit[0])
            gx1 = min(token_unit[2], crop_unit[2])
            if gx1 <= gx0:
                continue
            lines.append(
                {
                    "y0": max(token_unit[1], crop_unit[1]),
                    "y1": min(token_unit[3], crop_unit[3]),
                    "glyphs": [{"t": text, "x0": gx0, "x1": gx1}],
                }
            )
        unit = _bioparser_crop_box(raw, origin, page_size)
        if unit is None:
            continue
        saved.append({"row": row, "col": column, "bbox": unit, "lines": lines})
    return saved


_bioparser_native_cells: ContextVar[tuple[str, list[dict[str, object]]] | None] = ContextVar(
    "bioparser_native_cells", default=None
)


class _VlmTableGridParser(HTMLParser):
    """Occupied ``(row, column)`` anchors for each ``<td>/<th>`` in VLM HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.keys: set[tuple[int, int]] = set()
        self._table_depth = 0
        self._row = -1
        self._col = 0
        self._in_cell = False
        self._rowspan = 1
        self._colspan = 1
        self._occupied: set[tuple[int, int]] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._table_depth += 1
            return
        if self._table_depth != 1:
            return
        if tag == "tr":
            self._row += 1
            self._col = 0
            return
        if tag not in {"td", "th"}:
            return
        while (self._row, self._col) in self._occupied:
            self._col += 1
        attr = {key: value for key, value in attrs if value is not None}
        self._rowspan = _vlm_parse_span(attr.get("rowspan"))
        self._colspan = _vlm_parse_span(attr.get("colspan"))
        self._in_cell = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            self._table_depth = max(0, self._table_depth - 1)
            return
        if self._table_depth != 1 or tag not in {"td", "th"} or not self._in_cell:
            return
        self.keys.add((self._row, self._col))
        for row_off in range(self._rowspan):
            for col_off in range(self._colspan):
                self._occupied.add((self._row + row_off, self._col + col_off))
        self._col += self._colspan
        self._in_cell = False


def _bioparser_task_wireless_cells(table_task: Any) -> list[dict[str, object]] | None:
    """SLANet batch_predict stores ``bioparser_cells`` on the task dict, not inside ``table_res``."""
    if not isinstance(table_task, dict):
        return None
    root = table_task.get("bioparser_cells")
    if isinstance(root, list) and root:
        return root
    nested = table_task.get("table_res")
    if isinstance(nested, dict):
        inner = nested.get("bioparser_cells")
        if isinstance(inner, list) and inner:
            return inner
    return None


def _bioparser_vlm_table_html(block: Any) -> str | None:
    """Grid string for a vision table block (string body or nested ``table_body``)."""
    if not isinstance(block, dict):
        return None
    content = block.get("content")
    if isinstance(content, str) and content.strip():
        return content
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "table_body":
                continue
            body = item.get("content")
            if isinstance(body, str) and body.strip():
                return body
    return None


def _vlm_html_cell_keys(html_code: str) -> set[tuple[int, int]]:
    parser = _VlmTableGridParser()
    parser.feed(html_code)
    parser.close()
    return parser.keys


def _filter_cells_to_vlm_grid(
    html_code: str, measured: list[dict[str, object]]
) -> list[dict[str, object]]:
    """Keep structure cells whose ``(row, col)`` exists in the VLM HTML grid."""
    meta = _vlm_html_grid_meta(html_code)
    keys = meta.keys
    if not keys:
        return []
    kept: list[dict[str, object]] = []
    for raw in measured:
        if not isinstance(raw, dict):
            continue
        row = raw.get("row")
        column = raw.get("col")
        if (
            isinstance(row, bool)
            or isinstance(column, bool)
            or not isinstance(row, int)
            or not isinstance(column, int)
        ):
            continue
        if (row, column) not in keys:
            continue
        if raw.get("bbox") is None and not raw.get("lines"):
            continue
        kept.append(raw)
    return kept


def _flatten_middle_blocks(pages: Any) -> list[tuple[int | None, dict[str, object]]]:
    found: list[tuple[int | None, dict[str, object]]] = []

    def walk(items: Any, page_idx: int | None) -> None:
        if not isinstance(items, list):
            return
        for block in items:
            if not isinstance(block, dict):
                continue
            found.append((page_idx, block))
            walk(block.get("blocks"), page_idx)
            walk(block.get("content"), page_idx)

    if isinstance(pages, list):
        for page in pages:
            if not isinstance(page, dict):
                continue
            page_idx = page.get("page_idx")
            idx = page_idx if isinstance(page_idx, int) and not isinstance(page_idx, bool) else None
            walk(page.get("blocks"), idx)
    return found


def _bioparser_merge_tables_from_pages(
    extension: dict[str, object] | None,
    pages: Any,
) -> dict[str, object] | None:
    """Merge ``bioparser_table_cells`` left on finished pages into the extension."""
    by_page: dict[int, dict[int, list[dict[str, object]]]] = {}
    if isinstance(extension, dict):
        raw_pages = extension.get("pages")
        if not isinstance(raw_pages, list):
            raw_pages = []
        for page in raw_pages:
            if not isinstance(page, dict):
                continue
            page_idx = page.get("page_idx")
            if isinstance(page_idx, bool) or not isinstance(page_idx, int):
                continue
            blocks = {}
            for block in page.get("blocks") or []:
                if not isinstance(block, dict):
                    continue
                index = block.get("index")
                cells = block.get("cells")
                if (
                    isinstance(index, int)
                    and not isinstance(index, bool)
                    and isinstance(cells, list)
                    and cells
                ):
                    blocks[index] = cells
            if blocks:
                by_page[page_idx] = blocks
    for page_idx, block in _flatten_middle_blocks(pages):
        cells = block.get("bioparser_table_cells")
        if not isinstance(cells, list) or not cells:
            continue
        if page_idx is None:
            continue
        index = block.get("index")
        if isinstance(index, bool) or not isinstance(index, int):
            continue
        page_blocks = by_page.setdefault(page_idx, {})
        if index not in page_blocks:
            page_blocks[index] = cells
    if not by_page:
        return extension
    merged_pages = [
        {
            "page_idx": page_idx,
            "blocks": [{"index": index, "cells": cells} for index, cells in sorted(blocks.items())],
        }
        for page_idx, blocks in sorted(by_page.items())
    ]
    return {"version": 1, "pages": merged_pages}


def _bioparser_tables_extension(captured: Any, middle_json: Any) -> dict[str, object] | None:
    harvested = (
        _bioparser_split_tables(captured)
        if isinstance(captured, dict) and captured.get("pages")
        else None
    )
    pages = getattr(middle_json, "pages", None)
    if pages is None and isinstance(middle_json, dict):
        pages = middle_json.get("pages")
    return _bioparser_merge_tables_from_pages(harvested, pages)


def _bioparser_forget_native_cells() -> None:
    _bioparser_native_cells.set(None)


def _bioparser_remember_native_cells(content: str, result: Any, table_input: Any) -> None:
    """Keep the cells of a native recovery for the HTML it produced."""
    _bioparser_native_cells.set((content, _bioparser_cells_from_native(result, table_input)))


def _bioparser_tagged_cells(
    cells: Sequence[tuple[int, int, int, Any]],
    selected_rows: Sequence[int],
    objects_of: Any,
    box_of: Any,
    normalized_box: Any,
    page_size: Any,
    suppressed_spaces: Any,
) -> list[dict[str, object]]:
    """Cell boxes and glyph lines of a tagged PDF table.

    ``cells`` holds ``(row_index, column, row_span, cell)``. The other callables are
    DocVortex's own, so this module does not import its tagged parser.
    """
    from bioparser_glyphs import tagged_lines  # type: ignore[import-not-found]

    saved: list[dict[str, object]] = []
    for row_index, column, row_span, cell in cells:
        covered = [index for index in selected_rows if row_index <= index < row_index + row_span]
        if not covered:
            continue
        members = objects_of(cell)
        box = normalized_box(box_of(members), page_size)
        measured: list[dict[str, object]] = []
        if cell.actual_text is None:
            measured = [
                char
                for obj in members
                for char in getattr(obj, "chars", ())
                if isinstance(char, dict) and char.get("char_idx") not in suppressed_spaces
            ]
        lines: list[dict[str, object]] = []
        for line in tagged_lines(measured, page_size):
            bbox = line.get("bbox")
            glyphs = line.get("glyphs")
            if isinstance(bbox, list) and len(bbox) == 4 and isinstance(glyphs, list):
                lines.append({"y0": bbox[1], "y1": bbox[3], "glyphs": glyphs})
        item: dict[str, object] = {
            "row": list(selected_rows).index(covered[0]),
            "col": column,
            "lines": lines,
        }
        if isinstance(box, (list, tuple)) and len(box) == 4:
            item["bbox"] = list(box)
        saved.append(item)
    return saved


def _bioparser_upright_size(origin: Sequence[float], angle: int) -> tuple[float, float]:
    """Width and height of the crop after it is turned upright for OCR."""
    width = float(origin[2]) - float(origin[0])
    height = float(origin[3]) - float(origin[1])
    if angle in {90, 270}:
        return height, width
    return width, height


def _bioparser_place_upright_cells(
    cells: list[dict[str, object]],
    angle: int,
    origin: Sequence[float],
    page_size: Sequence[float],
) -> list[dict[str, object]]:
    """Turn upright-crop boxes back onto the page.

    The matcher reads the crop after it was rotated upright. A sideways table is tall
    on the page and wide in that crop. Painting the wide coordinates into the tall box
    piles every cell at the top and clamps the rest on the right edge.
    """
    if angle == 0:
        return cells
    upright_width, upright_height = _bioparser_upright_size(origin, angle)
    placed: list[dict[str, object]] = []
    for cell in cells:
        raw = cell.get("bbox")
        if not isinstance(raw, list) or len(raw) != 4:
            continue
        local = [
            float(raw[0]) * upright_width,
            float(raw[1]) * upright_height,
            float(raw[2]) * upright_width,
            float(raw[3]) * upright_height,
        ]
        page = _bioparser_page_box(local, origin, page_size, angle)
        if page is None:
            continue
        lines: list[dict[str, object]] = []
        raw_lines = cell.get("lines")
        if not isinstance(raw_lines, list):
            raw_lines = []
        for line in raw_lines:
            if not isinstance(line, dict):
                continue
            top = float(line["y0"]) * upright_height
            bottom = float(line["y1"]) * upright_height
            glyphs = line.get("glyphs")
            if not isinstance(glyphs, list):
                continue
            if angle in {90, 270}:
                for glyph in glyphs:
                    if not isinstance(glyph, dict):
                        continue
                    turned = _bioparser_page_box(
                        [
                            float(glyph["x0"]) * upright_width,
                            top,
                            float(glyph["x1"]) * upright_width,
                            bottom,
                        ],
                        origin,
                        page_size,
                        angle,
                    )
                    if turned is None:
                        continue
                    lines.append(
                        {
                            "y0": turned[1],
                            "y1": turned[3],
                            "glyphs": [{"t": glyph.get("t", ""), "x0": turned[0], "x1": turned[2]}],
                        }
                    )
                continue
            turned_glyphs: list[dict[str, object]] = []
            band: list[float] | None = None
            for glyph in glyphs:
                if not isinstance(glyph, dict):
                    continue
                turned = _bioparser_page_box(
                    [
                        float(glyph["x0"]) * upright_width,
                        top,
                        float(glyph["x1"]) * upright_width,
                        bottom,
                    ],
                    origin,
                    page_size,
                    angle,
                )
                if turned is None:
                    continue
                band = turned
                turned_glyphs.append({"t": glyph.get("t", ""), "x0": turned[0], "x1": turned[2]})
            if band is not None and turned_glyphs:
                lines.append({"y0": band[1], "y1": band[3], "glyphs": turned_glyphs})
        placed.append({"row": cell["row"], "col": cell["col"], "bbox": page, "lines": lines})
    return placed


def _bioparser_attach_vlm_cells(table_task: Any) -> None:
    """Find each cell of a VLM table on its crop and store the result on the block.

    The OCR ran on the upright crop. The matcher reads that upright image. A turned
    table is mapped back onto the page afterwards.
    """
    block = table_task["table_block"]
    try:
        angle = int(table_task.get("angle") or 0) % 360
    except (TypeError, ValueError):
        angle = 0
    origin = table_task.get("table_bbox")
    page_size = table_task.get("page_size")
    if angle in {90, 180, 270} and isinstance(origin, (list, tuple)) and len(origin) == 4:
        upright_width, upright_height = _bioparser_upright_size(origin, angle)
        table_task["table_bbox"] = [0.0, 0.0, upright_width, upright_height]
        table_task["page_size"] = [upright_width, upright_height]
    table_task["angle"] = 0
    cells = _bioparser_match_vlm_cells(table_task)
    if (
        cells
        and angle in {90, 180, 270}
        and isinstance(origin, (list, tuple))
        and isinstance(page_size, (list, tuple))
    ):
        cells = _bioparser_place_upright_cells(cells, angle, origin, page_size)
    if not cells:
        return
    content = block.get("content")
    if not isinstance(content, list):
        block["bioparser_table_cells"] = cells
        return
    for item in content:
        if isinstance(item, dict) and item.get("type") == "table_body":
            item["bioparser_table_cells"] = cells


def _bioparser_cells_matching(content: str) -> list[dict[str, object]]:
    """Cells stored for this HTML. A later projection of the same table does not reuse them."""
    stored = _bioparser_native_cells.get()
    if not isinstance(stored, tuple) or stored[0] != content:
        return []
    cells = stored[1]
    return cells if isinstance(cells, list) else []


def _bioparser_split_tables(harvested: dict[str, object]) -> dict[str, object] | None:
    """Move cell geometry out of the glyph snapshot into its own extension."""
    pages = harvested.get("pages")
    if not isinstance(pages, list):
        return None
    table_pages: list[dict[str, object]] = []
    for page in pages:
        if not isinstance(page, dict):
            continue
        blocks = page.get("blocks")
        if not isinstance(blocks, list):
            continue
        kept_cells: list[dict[str, object]] = []
        kept_blocks: list[object] = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            cells = block.pop("cells", None)
            if isinstance(cells, list) and cells:
                kept_cells.append({"index": block.get("index"), "cells": cells})
            if isinstance(block.get("lines"), list) and block.get("lines"):
                kept_blocks.append(block)
        page["blocks"] = kept_blocks
        if kept_cells:
            table_pages.append({"page_idx": page.get("page_idx"), "blocks": kept_cells})
    if not table_pages:
        return None
    return {"version": 1, "pages": table_pages}
