"""Table cell geometry MinerU measures, kept for ``extensions.bioparser_tables``.

Runs after the glyph patch. DocVortex and MinerU call into this module where hooks add an
import; native PDF recovery still inlines a copy of the helpers it needs.
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from contextvars import ContextVar
from typing import Any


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


def _bioparser_slanet_cells(
    cell_bboxes: Any, logic_points: Any
) -> list[dict[str, object]]:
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


def _bioparser_quad_rect(quad: Any) -> list[float] | None:
    try:
        points = [(float(point[0]), float(point[1])) for point in quad]
    except (TypeError, ValueError, IndexError):
        return None
    if len(points) < 2:
        return None
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    rect = [min(xs), min(ys), max(xs), max(ys)]
    if rect[2] <= rect[0] or rect[3] <= rect[1]:
        return None
    return rect


def _bioparser_crop_box(box: Any, origin: Any, page_size: Any) -> list[float] | None:
    try:
        x0, y0, x1, y1 = (float(value) for value in box[:4])
        origin_x, origin_y = float(origin[0]), float(origin[1])
        width, height = float(page_size[0]), float(page_size[1])
    except (TypeError, ValueError, IndexError):
        return None
    if width <= 0 or height <= 0 or x1 < x0 or y1 < y0:
        return None
    unit = (
        min(max((origin_x + x0) / width, 0.0), 1.0),
        min(max((origin_y + y0) / height, 0.0), 1.0),
        min(max((origin_x + x1) / width, 0.0), 1.0),
        min(max((origin_y + y1) / height, 0.0), 1.0),
    )
    if unit[2] < unit[0] or unit[3] < unit[1]:
        return None
    return [unit[0], unit[1], unit[2], unit[3]]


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
    tokens = []
    for item in table_task.get("ocr_result") or []:
        if not isinstance(item, (list, tuple)) or len(item) < 2 or not isinstance(item[1], str):
            continue
        rect = _bioparser_quad_rect(item[0])
        text = html.unescape(item[1])
        if rect is None or text == "":
            continue
        tokens.append((rect, text))
    saved = []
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
        unit = _bioparser_crop_box(raw, origin, page_size)
        if unit is None:
            continue
        lines = []
        for rect, text in tokens:
            try:
                center_x = (rect[0] + rect[2]) / 2
                center_y = (rect[1] + rect[3]) / 2
                inside = float(raw[0]) <= center_x <= float(raw[2]) and float(
                    raw[1]
                ) <= center_y <= float(raw[3])
            except (TypeError, ValueError, IndexError):
                continue
            if not inside:
                continue
            token_unit = _bioparser_crop_box(rect, origin, page_size)
            if token_unit is None:
                continue
            lines.append(
                {
                    "y0": token_unit[1],
                    "y1": token_unit[3],
                    "glyphs": [{"t": text, "x0": token_unit[0], "x1": token_unit[2]}],
                }
            )
        saved.append({"row": row, "col": column, "bbox": unit, "lines": lines})
    return saved


_bioparser_native_cells: ContextVar[tuple[str, list[dict[str, object]]] | None] = ContextVar(
    "bioparser_native_cells", default=None
)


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
