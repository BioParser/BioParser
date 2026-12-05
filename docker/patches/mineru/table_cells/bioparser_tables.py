"""Table cell geometry MinerU measures, kept for ``extensions.bioparser_tables``.

Runs after the glyph patch. Each hook in ``hooks.py`` is a call into this module.
Every route below ends in ``bioparser_table_match``, which reads the cell text off
the upright crop. A turned table is matched there and mapped back onto the page.
For 90 and 270 degrees each letter keeps its own vertical band.

The routes, in the order the pinned packages run:

1. Native PDF table. DocVortex recovers the HTML and tagged cell rectangles.
   ``_bioparser_tagged_cells`` stores those rectangles. They often have no glyph
   lines. Medium recognition still OCRs the crop. A match replaces the rectangles.
   The structure model does not run, so the native HTML stays.
2. Basic tier, when native recovery did not accept the table. The structure model
   writes the HTML. Its rectangles are not used. ``_bioparser_structure_cells``
   reads that HTML from the same crop OCR.
3. Standard and advanced. The vision HTML stays. A second pass OCRs the crop, and
   ``_bioparser_attach_vlm_cells`` calls the same matcher. No structure model runs.

``_bioparser_tables_extension`` stores the cells beside the glyph lines. An entry point
that raises is logged once and returns no cells. The HTML MinerU already wrote stays.
``extensions.bioparser_tables`` is version 1. ``pages`` is a list of
``{"page_idx", "blocks"}``. A block is ``{"index", "cells"}``. A cell is
``{"row", "col", "bbox", "lines"}``. A line is ``{"y0", "y1", "glyphs"}``. A glyph
is ``{"t", "x0", "x1"}``, and on a sideways line each glyph also has ``y0`` and ``y1``.
Coordinates are fractions of the page.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextvars import ContextVar
from typing import Any, cast

from bioparser_table_match import (  # type: ignore[import-not-found]
    _bioparser_match_vlm_cells,
    _bioparser_note_table_chars,  # noqa: F401
)
from patchkit.guard import empty, isolated, nothing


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


def _bioparser_basic_html(table_task: dict[str, Any]) -> str:
    """The HTML the basic tier just wrote for this table."""
    block = table_task.get("table_block")
    if isinstance(block, dict):
        content = block.get("content")
        if isinstance(content, str) and content.strip():
            return content
    result = table_task.get("table_res")
    if isinstance(result, dict):
        html = result.get("html")
        if isinstance(html, str) and html.strip():
            return html
    return ""


@isolated(empty)
def _bioparser_structure_cells(table_task: Any, _records: Any = None) -> list[dict[str, object]]:
    """Cells of a table whose HTML is already written, read from the crop OCR.

    Basic tier uses the structure model's HTML. A native table uses the PDF's HTML.
    Rectangles from either source are not used. The OCR ran on the upright crop.
    A turned table is mapped back onto the page afterwards.
    """
    if not isinstance(table_task, dict):
        return []
    try:
        angle = int(table_task.get("angle") or 0) % 360
    except (TypeError, ValueError):
        return []
    origin = table_task.get("table_bbox")
    page_size = table_task.get("page_size")
    if (
        angle in {90, 180, 270}
        and isinstance(origin, (list, tuple))
        and len(origin) == 4
        and isinstance(page_size, (list, tuple))
        and len(page_size) == 2
    ):
        upright_width, upright_height = _bioparser_upright_size(origin, angle)
        upright = dict(table_task)
        upright["angle"] = 0
        upright["table_bbox"] = [0.0, 0.0, upright_width, upright_height]
        upright["page_size"] = [upright_width, upright_height]
        cells = _bioparser_structure_cells(upright)
        return _bioparser_place_upright_cells(cells, angle, origin, page_size)
    if angle != 0:
        return []
    basic_html = _bioparser_basic_html(table_task)
    if not basic_html:
        return []
    reading = dict(table_task)
    reading["angle"] = 0
    reading["vlm_html"] = basic_html
    return cast(list[dict[str, object]], _bioparser_match_vlm_cells(reading))


_bioparser_native_cells: ContextVar[tuple[str, list[dict[str, object]]] | None] = ContextVar(
    "bioparser_native_cells", default=None
)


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


@isolated(nothing)
def _bioparser_forget_native_cells() -> None:
    _bioparser_native_cells.set(None)


@isolated(nothing)
def _bioparser_remember_native_cells(content: str, result: Any, table_input: Any) -> None:
    """Keep the cells of a native recovery for the HTML it produced."""
    _bioparser_native_cells.set((content, _bioparser_cells_from_native(result, table_input)))


@isolated(empty)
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
                # One line, read down the page. Each letter keeps the band the turn gave it.
                vertical_glyphs: list[dict[str, object]] = []
                vertical_bands: list[list[float]] = []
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
                    vertical_glyphs.append(
                        {
                            "t": glyph.get("t", ""),
                            "x0": turned[0],
                            "x1": turned[2],
                            "y0": turned[1],
                            "y1": turned[3],
                        }
                    )
                    vertical_bands.append(turned)
                if vertical_glyphs:
                    lines.append(
                        {
                            "y0": min(band[1] for band in vertical_bands),
                            "y1": max(band[3] for band in vertical_bands),
                            "glyphs": vertical_glyphs,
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


def _bioparser_collect_vlm_table_geometry_tasks(
    model_list: Any, np_images: Any
) -> list[dict[str, Any]]:
    """Tables that already have vision HTML but no measured cell boxes."""
    from mineru.backend.analysis.pdf.tables import (  # type: ignore[import-not-found]
        BlockType,
        _bbox_to_pixel_bbox,
        _has_non_empty_table_content,
        _normalize_visual_block_angle,
        _rotate_visual_block_image_to_upright,
        normalize_to_int_bbox,
    )

    table_tasks: list[dict[str, Any]] = []
    for page_idx, (page_model_list, np_image) in enumerate(
        zip(model_list, np_images, strict=False)
    ):
        if not isinstance(page_model_list, list):
            continue
        image_h, image_w = np_image.shape[:2]
        page_size = (image_w, image_h)
        for block in page_model_list:
            if not isinstance(block, dict) or block.get("type") != BlockType.TABLE:
                continue
            if not _has_non_empty_table_content(block):
                continue
            existing = block.get("bioparser_table_cells")
            if isinstance(existing, list) and existing:
                continue
            vlm_html = _bioparser_vlm_table_html(block)
            if not vlm_html:
                continue
            pixel_bbox = _bbox_to_pixel_bbox(block.get("bbox"), page_size)
            table_bbox = normalize_to_int_bbox(pixel_bbox, image_size=(image_h, image_w))
            if table_bbox is None:
                continue
            x0, y0, x1, y1 = table_bbox
            table_crop = np_image[y0:y1, x0:x1].copy()
            if table_crop.size == 0:
                continue
            angle = _normalize_visual_block_angle(block.get("angle", 0))
            rotated_crop = _rotate_visual_block_image_to_upright(table_crop, angle)
            table_tasks.append(
                {
                    "page_idx": page_idx,
                    "table_block": block,
                    "table_bbox": table_bbox,
                    "angle": angle,
                    "table_img": rotated_crop,
                    "wired_table_img": rotated_crop,
                    "page_size": page_size,
                    "ocr_result": [],
                    "atomic_token_indices": frozenset(),
                    "table_res": {},
                    "inline_objects": [],
                    "vlm_html": vlm_html,
                }
            )
    return table_tasks


def _bioparser_apply_vlm_table_cell_geometry(
    local_model_context: Any,
    model_list: Any,
    np_images: Any,
) -> None:
    """Second pass: keep the vision HTML and find each cell's ink on the crop.

    No structure model runs. The matcher fits its own row and column bands from the OCR.
    """
    from mineru.backend.analysis.pdf.tables import _prepare_medium_table_ocr_results

    table_tasks = _bioparser_collect_vlm_table_geometry_tasks(model_list, np_images)
    if not table_tasks:
        return
    _prepare_medium_table_ocr_results(local_model_context, table_tasks)
    for table_task in table_tasks:
        if isinstance(table_task.get("table_block"), dict):
            _bioparser_attach_vlm_cells(table_task)


@isolated(nothing)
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


@isolated(empty)
def _bioparser_cells_matching(content: str) -> list[dict[str, object]]:
    """Cells stored for this HTML. A later projection of the same table does not reuse them."""
    stored = _bioparser_native_cells.get()
    if not isinstance(stored, tuple) or stored[0] != content:
        return []
    cells = stored[1]
    return cells if isinstance(cells, list) else []


def _bioparser_split_tables(harvested: dict[str, object]) -> dict[str, object] | None:
    """Move cell geometry out of the glyph snapshot into its own extension.

    This pops ``cells`` off the live capture. ``attach_lines`` runs it before copying
    ``bioparser_lines``, so that copy does not keep the cell payload.
    """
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


def _cells_on_block(block: Any) -> dict[str, object] | None:
    """Cell list for one flat block, under the key the table extension harvests."""
    if not isinstance(block, dict):
        return None
    cells = block.get("bioparser_table_cells")
    if isinstance(cells, list) and cells:
        return {"cells": cells}
    return None


def _tables_on_document(captured: Any, middle_json: Any) -> dict[str, object] | None:
    """``extensions.bioparser_tables`` for this document, or nothing when it has no cells."""
    tables = _bioparser_tables_extension(captured, middle_json)
    if not tables:
        return None
    return {"bioparser_tables": tables}


def _register_with_glyphs() -> None:
    """Register into the glyph runtime. A glyph-only install has nothing to register with."""
    try:
        from bioparser_glyphs import register_block_extra, register_document_extension
    except ImportError:
        return
    register_block_extra(_cells_on_block)
    register_document_extension(_tables_on_document)


_register_with_glyphs()
