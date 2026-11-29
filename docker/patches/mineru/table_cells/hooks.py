"""Keep measured table cell boxes through MinerU and DocVortex.

Each table block gains ``bioparser_table_cells``: row, column, normalized box, and
glyph lines when the pipeline still has geometry. Applies after ``glyph_edges``, which
must install ``bioparser_glyphs.py`` first. The finished document stores tables in
``extensions.bioparser_tables``; see ``bioparser_tables`` for that shape.
"""

from __future__ import annotations

from pathlib import Path

from patchkit.hooks import Feature, Hook
from versions import DOCVORTEX_VERSION, MINERU_VERSION

_MATERIAL = "docvortex/analyzers/native/pdf/table_materialization.py"
_PIPELINE = "docvortex/analyzers/native/pdf/pipeline.py"
_ANALYZERS = "docvortex/analyzers/pdf.py"
_TAGGED = "docvortex/analyzers/native/pdf/tagged.py"
_PAGES = "docvortex/postprocess/pages.py"
_TABLES = "mineru/backend/analysis/pdf/tables.py"
_SLANET = "mineru/model/table/rec/slanet_plus/main.py"
_RECOVER = "mineru/model/table/rec/unet_table/utils_table_recover.py"
_WIRED = "mineru/model/table/rec/unet_table/main.py"
_GLYPHS = "bioparser_glyphs.py"

# -- 1. DocVortex native recovery: cells on the HTML and through PDFTableResult ------


MATERIAL_HOOKS = (
    Hook(
        _MATERIAL,
        "from __future__ import annotations\n",
        "from __future__ import annotations\n\nfrom contextvars import ContextVar\n",
    ),
    Hook(
        _MATERIAL,
        "def recover_table_result(\n",
        'def _bioparser_page_box(local, table_bbox, page_size, angle):\n    """A table-local box, turned back onto the page and normalized to it."""\n    try:\n        x0, y0, x1, y1 = (float(value) for value in local)\n        left, top, right, bottom = (float(value) for value in table_bbox)\n        width, height = (float(value) for value in page_size)\n        turn = int(angle or 0) % 360\n    except (TypeError, ValueError):\n        return None\n    table_width = right - left\n    table_height = bottom - top\n    if width <= 0 or height <= 0 or table_width <= 0 or table_height <= 0 or x1 < x0 or y1 < y0:\n        return None\n    if turn == 90:\n        rel = (table_width - y1, x0, table_width - y0, x1)\n    elif turn == 270:\n        rel = (y0, table_height - x1, y1, table_height - x0)\n    elif turn == 180:\n        rel = (table_width - x1, table_height - y1, table_width - x0, table_height - y0)\n    else:\n        rel = (x0, y0, x1, y1)\n    page = (left + rel[0], top + rel[1], left + rel[2], top + rel[3])\n    box = (\n        min(max(page[0] / width, 0.0), 1.0),\n        min(max(page[1] / height, 0.0), 1.0),\n        min(max(page[2] / width, 0.0), 1.0),\n        min(max(page[3] / height, 0.0), 1.0),\n    )\n    if box[2] < box[0] or box[3] < box[1]:\n        return None\n    return [box[0], box[1], box[2], box[3]]\n\n\ndef _bioparser_cells_from_native(result, table_input):\n    """Cell boxes, and glyph lines when the table is upright."""\n    cells = getattr(result, "cells", None)\n    text = getattr(result, "text", None)\n    glyphs = getattr(text, "glyphs", ()) if text is not None else ()\n    table_bbox = getattr(table_input, "table_bbox", None)\n    page_size = getattr(table_input, "page_size", None)\n    angle = getattr(table_input, "angle", 0)\n    if not isinstance(cells, (list, tuple)):\n        return []\n    by_source: dict[int, object] = {}\n    for glyph in glyphs or ():\n        source = getattr(glyph, "source_index", None)\n        if isinstance(source, int) and not isinstance(source, bool):\n            by_source.setdefault(source, glyph)\n    try:\n        turn = int(angle or 0) % 360\n    except (TypeError, ValueError):\n        turn = 0\n    saved: list[dict[str, object]] = []\n    for cell in cells:\n        row = getattr(cell, "row", None)\n        column = getattr(cell, "col", None)\n        if (\n            isinstance(row, bool)\n            or isinstance(column, bool)\n            or not isinstance(row, int)\n            or not isinstance(column, int)\n        ):\n            continue\n        local = getattr(cell, "bbox", None)\n        item: dict[str, object] = {"row": row, "col": column, "lines": []}\n        box = _bioparser_page_box(local, table_bbox, page_size, turn)\n        if box is not None:\n            item["bbox"] = box\n        if turn == 0:\n            chosen: list[object] = []\n            indexes = getattr(cell, "source_char_indices", ()) or ()\n            for source in indexes:\n                glyph = by_source.get(source)\n                if glyph is not None:\n                    chosen.append(glyph)\n            if not chosen and local is not None:\n                for glyph in glyphs or ():\n                    glyph_box = getattr(glyph, "bbox", None)\n                    try:\n                        center_x = (float(glyph_box[0]) + float(glyph_box[2])) / 2\n                        center_y = (float(glyph_box[1]) + float(glyph_box[3])) / 2\n                        inside = float(local[0]) <= center_x <= float(local[2]) and float(\n                            local[1]\n                        ) <= center_y <= float(local[3])\n                    except (TypeError, ValueError, IndexError):\n                        continue\n                    if inside:\n                        chosen.append(glyph)\n            lines: list[dict[str, object]] = []\n            glyph_items: list[dict[str, object]] = []\n            tops: list[float] = []\n            bottoms: list[float] = []\n            current_visual: int | None = None\n            for glyph in chosen:\n                visual = getattr(glyph, "visual_row", 0)\n                if isinstance(visual, bool) or not isinstance(visual, int):\n                    visual = 0\n                if current_visual is not None and visual != current_visual and glyph_items:\n                    lines.append({"y0": min(tops), "y1": max(bottoms), "glyphs": glyph_items})\n                    glyph_items = []\n                    tops = []\n                    bottoms = []\n                current_visual = visual\n                glyph_text = getattr(glyph, "text", "")\n                if not isinstance(glyph_text, str) or glyph_text == "":\n                    continue\n                page_box = _bioparser_page_box(\n                    getattr(glyph, "bbox", None), table_bbox, page_size, 0\n                )\n                if page_box is None:\n                    continue\n                glyph_items.append({"t": glyph_text, "x0": page_box[0], "x1": page_box[2]})\n                tops.append(page_box[1])\n                bottoms.append(page_box[3])\n            if glyph_items:\n                lines.append({"y0": min(tops), "y1": max(bottoms), "glyphs": glyph_items})\n            item["lines"] = lines\n        if "bbox" in item or item["lines"]:\n            saved.append(item)\n    return saved\n\n\n_bioparser_native_cells: ContextVar[tuple[str, list[dict[str, object]]] | None] = ContextVar(\n    "bioparser_native_cells", default=None\n)\n\n\ndef _bioparser_cells_matching(content: str) -> list[dict[str, object]]:\n    """Cells stored for this HTML. A later projection of the same table does not reuse them."""\n    stored = _bioparser_native_cells.get()\n    if not isinstance(stored, tuple) or stored[0] != content:\n        return []\n    cells = stored[1]\n    return cells if isinstance(cells, list) else []\n\n\ndef recover_table_result(\n',
    ),
    Hook(
        _MATERIAL,
        '    """统一表格恢复和上下标物化，保留调用方接受或回退的决策权。"""\n    try:\n        result = recover_native_pdf_table(table_input)\n',
        '    """统一表格恢复和上下标物化，保留调用方接受或回退的决策权。"""\n    _bioparser_native_cells.set(None)\n    try:\n        result = recover_native_pdf_table(table_input)\n',
    ),
    Hook(
        _MATERIAL,
        "        preserve_font_styles=preserve_font_styles,\n    )\n    return content, result\n",
        "        preserve_font_styles=preserve_font_styles,\n    )\n    if content:\n        _bioparser_native_cells.set((content, _bioparser_cells_from_native(result, table_input)))\n    return content, result\n",
    ),
    Hook(
        _MATERIAL,
        '        table_blocks.append(\n            {\n                "type": "table",\n                "bbox": body_bbox,\n                "angle": output_angle,\n                "content": content,\n            }\n        )\n',
        '        table_blocks.append(\n            {\n                "type": "table",\n                "bbox": body_bbox,\n                "angle": output_angle,\n                "content": content,\n                "bioparser_table_cells": _bioparser_cells_matching(content),\n            }\n        )\n',
    ),
)

# -- 2. Analyzer output and tagged PDF tables --------------------------------------

ANALYZER_HOOKS = (
    Hook(
        _PIPELINE,
        '    if block.get("_protected_hard_break_before"):\n        output_block["_paragraph_boundary"] = True\n',
        '    saved_cells = block.get("bioparser_table_cells")\n    if isinstance(saved_cells, list) and saved_cells:\n        output_block["bioparser_table_cells"] = saved_cells\n    if block.get("_protected_hard_break_before"):\n        output_block["_paragraph_boundary"] = True\n',
    ),
    Hook(
        _ANALYZERS,
        "    diagnostics: tuple[str, ...] = ()\n",
        "    diagnostics: tuple[str, ...] = ()\n    bioparser_table_cells: tuple = ()\n",
    ),
    Hook(
        _ANALYZERS,
        "    from .native.pdf.table_materialization import recover_table_result\n",
        "    from .native.pdf.table_materialization import _bioparser_native_cells, recover_table_result\n",
    ),
    Hook(
        _ANALYZERS,
        "    html, recovered = result\n    return PDFTableResult(html, recovered.source, recovered.confidence, recovered.diagnostics)\n",
        "    html, recovered = result\n    stored = _bioparser_native_cells.get()\n    cells = stored[1] if isinstance(stored, tuple) and stored[0] == html else ()\n    return PDFTableResult(html, recovered.source, recovered.confidence, recovered.diagnostics, tuple(cells))\n",
    ),
    Hook(
        _TAGGED,
        '        return self.block(node, "table", "<table>" + "".join(rendered) + "</table>")\n',
        '        block = self.block(node, "table", "<table>" + "".join(rendered) + "</table>")\n        saved: list[dict[str, object]] = []\n        for row_index, column, row_span, _col_span, cell in cells_by_row:\n            covered = [index for index in selected_rows if row_index <= index < row_index + row_span]\n            if not covered:\n                continue\n            members = self.objects(cell)\n            box = _normalized_box(_box(members), self.page.size)\n            measured: list[dict[str, object]] = []\n            if cell.actual_text is None:\n                measured = [\n                    char\n                    for obj in members\n                    for char in getattr(obj, "chars", ())\n                    if isinstance(char, dict) and char.get("char_idx") not in self.suppressed_spaces\n                ]\n            raw_lines = _bioparser_tagged_lines(measured, self.page.size)\n            lines: list[dict[str, object]] = []\n            for line in raw_lines:\n                bbox = line.get("bbox")\n                glyphs = line.get("glyphs")\n                if isinstance(bbox, list) and len(bbox) == 4 and isinstance(glyphs, list):\n                    lines.append({"y0": bbox[1], "y1": bbox[3], "glyphs": glyphs})\n            item: dict[str, object] = {\n                "row": selected_rows.index(covered[0]),\n                "col": column,\n                "lines": lines,\n            }\n            if isinstance(box, (list, tuple)) and len(box) == 4:\n                item["bbox"] = list(box)\n            saved.append(item)\n        if saved:\n            block["bioparser_table_cells"] = saved\n        return block\n',
    ),
)

PAGES_HOOKS = (
    Hook(
        _PAGES,
        '        "_pdf_structure",\n    ):\n',
        '        "_pdf_structure",\n        "bioparser_table_cells",\n    ):\n',
    ),
)

# -- 3. MinerU table analysis: native PDF, structure OCR, and medium hybrid --------

MINERU_TABLE_HOOKS = (
    Hook(
        _TABLES,
        '            table_block["content"] = result.html\n            accepted_entries.append(table_entry)\n',
        '            table_block["content"] = result.html\n            saved_cells = getattr(result, "bioparser_table_cells", None)\n            if saved_cells:\n                table_block["bioparser_table_cells"] = list(saved_cells)\n            accepted_entries.append(table_entry)\n',
    ),
    Hook(
        "mineru/backend/analysis/pdf/tables.py",
        '                    "ocr_result": [],\n                    "atomic_token_indices": frozenset(),\n',
        '                    "ocr_result": [],\n                    "page_size": page_size,\n                    "atomic_token_indices": frozenset(),\n',
    ),
    Hook(
        "mineru/backend/analysis/pdf/tables.py",
        "def _trim_medium_table_html(html_code: Any) -> str:\n",
        'def _bioparser_quad_rect(quad):\n    try:\n        points = [(float(point[0]), float(point[1])) for point in quad]\n    except (TypeError, ValueError, IndexError):\n        return None\n    if len(points) < 2:\n        return None\n    xs = [point[0] for point in points]\n    ys = [point[1] for point in points]\n    rect = [min(xs), min(ys), max(xs), max(ys)]\n    if rect[2] <= rect[0] or rect[3] <= rect[1]:\n        return None\n    return rect\n\n\ndef _bioparser_crop_box(box, origin, page_size):\n    try:\n        x0, y0, x1, y1 = (float(value) for value in box[:4])\n        origin_x, origin_y = float(origin[0]), float(origin[1])\n        width, height = float(page_size[0]), float(page_size[1])\n    except (TypeError, ValueError, IndexError):\n        return None\n    if width <= 0 or height <= 0 or x1 < x0 or y1 < y0:\n        return None\n    unit = (\n        min(max((origin_x + x0) / width, 0.0), 1.0),\n        min(max((origin_y + y0) / height, 0.0), 1.0),\n        min(max((origin_x + x1) / width, 0.0), 1.0),\n        min(max((origin_y + y1) / height, 0.0), 1.0),\n    )\n    if unit[2] < unit[0] or unit[3] < unit[1]:\n        return None\n    return [unit[0], unit[1], unit[2], unit[3]]\n\n\ndef _bioparser_structure_cells(table_task, records):\n    """Upright structure-model cells, with one line per OCR token that landed inside."""\n    if not isinstance(table_task, dict) or not isinstance(records, list) or not records:\n        return []\n    try:\n        angle = int(table_task.get("angle") or 0) % 360\n    except (TypeError, ValueError):\n        return []\n    if angle != 0:\n        return []\n    origin = table_task.get("table_bbox")\n    page_size = table_task.get("page_size")\n    if not isinstance(origin, (list, tuple)) or len(origin) != 4:\n        return []\n    if not isinstance(page_size, (list, tuple)) or len(page_size) != 2:\n        return []\n    tokens = []\n    for item in table_task.get("ocr_result") or []:\n        if not isinstance(item, (list, tuple)) or len(item) < 2 or not isinstance(item[1], str):\n            continue\n        rect = _bioparser_quad_rect(item[0])\n        text = html.unescape(item[1])\n        if rect is None or text == "":\n            continue\n        tokens.append((rect, text))\n    saved = []\n    for record in records:\n        if not isinstance(record, dict):\n            continue\n        row = record.get("row")\n        column = record.get("col")\n        raw = record.get("bbox")\n        if (\n            isinstance(row, bool)\n            or isinstance(column, bool)\n            or not isinstance(row, int)\n            or not isinstance(column, int)\n        ):\n            continue\n        unit = _bioparser_crop_box(raw, origin, page_size)\n        if unit is None:\n            continue\n        lines = []\n        for rect, text in tokens:\n            try:\n                center_x = (rect[0] + rect[2]) / 2\n                center_y = (rect[1] + rect[3]) / 2\n                inside = float(raw[0]) <= center_x <= float(raw[2]) and float(\n                    raw[1]\n                ) <= center_y <= float(raw[3])\n            except (TypeError, ValueError, IndexError):\n                continue\n            if not inside:\n                continue\n            token_unit = _bioparser_crop_box(rect, origin, page_size)\n            if token_unit is None:\n                continue\n            lines.append(\n                {\n                    "y0": token_unit[1],\n                    "y1": token_unit[3],\n                    "glyphs": [{"t": text, "x0": token_unit[0], "x1": token_unit[2]}],\n                }\n            )\n        saved.append({"row": row, "col": column, "bbox": unit, "lines": lines})\n    return saved\n\n\ndef _trim_medium_table_html(html_code: Any) -> str:\n',
    ),
    Hook(
        "mineru/backend/analysis/pdf/tables.py",
        '    for table_task in table_tasks:\n        cls_label = table_task["table_res"].get("cls_label")\n        try:\n            cls_score = float(table_task["table_res"].get("cls_score", 0.0) or 0.0)\n        except (TypeError, ValueError):\n            cls_score = 0.0\n        use_wired_model = cls_label == AtomicModelName.WiredTable or (\n            cls_label == AtomicModelName.WirelessTable and cls_score < 0.9\n        )\n        if use_wired_model:\n            try:\n                wireless_html = table_task["table_res"].get("html", "") or ""\n                wired_html = local_model_context.wired_table_model.predict(\n                    table_task["wired_table_img"],\n                    table_task["ocr_result"],\n                    wireless_html,\n                    atomic_token_indices=table_task["atomic_token_indices"],\n                )\n                if wired_html is not None:\n                    table_task["table_res"]["html"] = wired_html\n            except Exception as exc:\n                logger.warning(f"Hybrid medium wired table recognition failed: page_idx={table_task[\'page_idx\']}, error={exc}")\n\n        html_code = _trim_medium_table_html(table_task["table_res"].get("html", ""))\n        if html_code:\n            table_task["table_block"]["content"] = html_code\n',
        '    for table_task in table_tasks:\n        cls_label = table_task["table_res"].get("cls_label")\n        try:\n            cls_score = float(table_task["table_res"].get("cls_score", 0.0) or 0.0)\n        except (TypeError, ValueError):\n            cls_score = 0.0\n        use_wired_model = cls_label == AtomicModelName.WiredTable or (\n            cls_label == AtomicModelName.WirelessTable and cls_score < 0.9\n        )\n        wireless_html = _trim_medium_table_html(table_task["table_res"].get("html", ""))\n        wired_cells: list[dict[str, object]] = []\n        if use_wired_model:\n            try:\n                wireless_raw = table_task["table_res"].get("html", "") or ""\n                wired_html = local_model_context.wired_table_model.predict(\n                    table_task["wired_table_img"],\n                    table_task["ocr_result"],\n                    wireless_raw,\n                    atomic_token_indices=table_task["atomic_token_indices"],\n                )\n                wired_cells = list(getattr(local_model_context.wired_table_model, "bioparser_cells", []) or [])\n                if wired_html is not None:\n                    table_task["table_res"]["html"] = wired_html\n            except Exception as exc:\n                logger.warning(f"Hybrid medium wired table recognition failed: page_idx={table_task[\'page_idx\']}, error={exc}")\n\n        html_code = _trim_medium_table_html(table_task["table_res"].get("html", ""))\n        if html_code:\n            table_task["table_block"]["content"] = html_code\n        if html_code and html_code == wireless_html:\n            records = table_task["table_res"].get("bioparser_cells")\n        elif html_code and wired_cells:\n            records = wired_cells\n        else:\n            records = None\n        structure_cells = _bioparser_structure_cells(table_task, records)\n        if structure_cells:\n            table_task["table_block"]["bioparser_table_cells"] = structure_cells\n',
    ),
)

# -- 4. Wireless structure model: crop-space boxes beside the HTML -----------------

SLANET_HOOKS = (
    Hook(
        _SLANET,
        "class PaddleTable:\n",
        'def _bioparser_slanet_cells(cell_bboxes, logic_points):\n    """One crop-space box per structure cell that the wireless model actually drew."""\n    try:\n        boxes = list(cell_bboxes)\n        points = list(logic_points)\n    except TypeError:\n        return []\n    if len(boxes) != len(points):\n        return []\n    records = []\n    for box, point in zip(boxes, points, strict=True):\n        try:\n            values = [float(value) for value in box]\n            point_values = [int(value) for value in point]\n        except (TypeError, ValueError):\n            continue\n        if len(values) == 8:\n            rect = [min(values[0::2]), min(values[1::2]), max(values[0::2]), max(values[1::2])]\n        elif len(values) >= 4:\n            rect = values[:4]\n        else:\n            continue\n        if rect[2] <= rect[0] or rect[3] <= rect[1] or all(abs(value) < 1e-6 for value in rect):\n            continue\n        if len(point_values) < 4:\n            continue\n        records.append({"row": point_values[0], "col": point_values[2], "bbox": rect})\n    return records\n\n\nclass PaddleTable:\n',
    ),
    Hook(
        _SLANET,
        "    elapse: Optional[float] = None\n",
        "    elapse: Optional[float] = None\n    bioparser_cells: Optional[list] = None\n",
    ),
    Hook(
        _SLANET,
        "        # 过滤掉占位的bbox\n        mask = ~np.all(cell_bboxes == 0, axis=1)\n        cell_bboxes = cell_bboxes[mask]\n\n        logic_points = self.table_matcher.decode_logic_points(pred_structures)\n        elapse = time.perf_counter() - s\n        return PaddleTableOutput(pred_html, cell_bboxes, logic_points, elapse)\n",
        "        logic_points = self.table_matcher.decode_logic_points(pred_structures)\n        bioparser_cells = _bioparser_slanet_cells(cell_bboxes, logic_points)\n        # 过滤掉占位的bbox\n        mask = ~np.all(cell_bboxes == 0, axis=1)\n        cell_bboxes = cell_bboxes[mask]\n\n        elapse = time.perf_counter() - s\n        return PaddleTableOutput(pred_html, cell_bboxes, logic_points, elapse, bioparser_cells)\n",
    ),
    Hook(
        _SLANET,
        "            # 过滤掉占位的bbox\n            mask = ~np.all(cell_bboxes == 0, axis=1)\n            cell_bboxes = cell_bboxes[mask]\n\n            logic_points = self.table_matcher.decode_logic_points(pred_structures)\n            result = PaddleTableOutput(pred_html, cell_bboxes, logic_points, 0)\n",
        "            logic_points = self.table_matcher.decode_logic_points(pred_structures)\n            bioparser_cells = _bioparser_slanet_cells(cell_bboxes, logic_points)\n            # 过滤掉占位的bbox\n            mask = ~np.all(cell_bboxes == 0, axis=1)\n            cell_bboxes = cell_bboxes[mask]\n\n            result = PaddleTableOutput(pred_html, cell_bboxes, logic_points, 0, bioparser_cells)\n",
    ),
    Hook(
        _SLANET,
        "                    table_res[\"wireless_logic_points\"] = result.logic_points\n                    if result.pred_html is not None:\n                        table_res['table_res']['html'] = result.pred_html\n",
        "                    table_res[\"wireless_logic_points\"] = result.logic_points\n                    if result.bioparser_cells:\n                        table_res[\"bioparser_cells\"] = result.bioparser_cells\n                    if result.pred_html is not None:\n                        table_res['table_res']['html'] = result.pred_html\n",
    ),
)

# -- 5. Wired table HTML: one box per drawn cell -----------------------------------

WIRED_HOOKS = (
    Hook(
        _RECOVER,
        '    table_html = "<html><body><table>"\n',
        '    plot_html_table.bioparser_cells = []\n    table_html = "<html><body><table>"\n',
    ),
    Hook(
        _RECOVER,
        '                temp += f"<td{row_span_str}{col_span_str}>{text}</td>"\n',
        '                saved = getattr(plot_html_table, "bioparser_cells", None)\n                poly = (\n                    normalized_bboxes[cell_idx]\n                    if normalized_bboxes is not None and 0 <= cell_idx < len(normalized_bboxes)\n                    else None\n                )\n                if isinstance(saved, list) and poly is not None:\n                    xs = [float(point[0]) for point in poly]\n                    ys = [float(point[1]) for point in poly]\n                    rect = [min(xs), min(ys), max(xs), max(ys)]\n                    if rect[2] > rect[0] and rect[3] > rect[1]:\n                        saved.append({"row": row - row_start, "col": col - col_start, "bbox": rect})\n                temp += f"<td{row_span_str}{col_span_str}>{text}</td>"\n',
    ),
    Hook(
        _WIRED,
        "            wired_table_results = self.wired_table_model(np_img, ocr_result, atomic_token_indices=atomic_token_indices)\n",
        '            wired_table_results = self.wired_table_model(np_img, ocr_result, atomic_token_indices=atomic_token_indices)\n            self.bioparser_cells = list(getattr(plot_html_table, "bioparser_cells", []) or [])\n',
    ),
)

# -- 6. Finished document: table cells beside glyph lines in extensions --------------

GLYPH_EXTENSION_HOOKS = (
    Hook(
        _GLYPHS,
        'def _glyph_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, object]]:\n    """Blocks of a flat page that have glyph lines, keyed by the index each one just got."""\n    found: list[dict[str, object]] = []\n    for block in blocks:\n        if not isinstance(block, dict):\n            continue\n        index = block.get("index")\n        # Tagged text keeps its measured lines apart from the public one-box line.\n        lines = block.get("_lines") or block.get("lines") or _pending_lines_for_block(block)\n        if not isinstance(index, int) or isinstance(index, bool):\n            continue\n        if not isinstance(lines, list) or not lines:\n            continue\n        kept: list[dict[str, object]] = []\n        for line in lines:\n            if not isinstance(line, dict):\n                continue\n            bbox = line.get("bbox")\n            glyphs = line.get("glyphs")\n            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:\n                continue\n            if not isinstance(glyphs, list):\n                continue\n            kept.append({"y0": bbox[1], "y1": bbox[3], "glyphs": glyphs})\n        if kept:\n            found.append({"index": index, "lines": kept})\n    return found',
        'def _glyph_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, object]]:\n    """Blocks of a flat page that have glyph lines, keyed by the index each one just got."""\n    found: list[dict[str, object]] = []\n    for block in blocks:\n        if not isinstance(block, dict):\n            continue\n        index = block.get("index")\n        # Tagged text keeps its measured lines apart from the public one-box line.\n        lines = block.get("_lines") or block.get("lines")\n        if not isinstance(index, int) or isinstance(index, bool):\n            continue\n        kept: list[dict[str, object]] = []\n        if isinstance(lines, list):\n            for line in lines:\n                if not isinstance(line, dict):\n                    continue\n                bbox = line.get("bbox")\n                glyphs = line.get("glyphs")\n                if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:\n                    continue\n                if not isinstance(glyphs, list):\n                    continue\n                kept.append({"y0": bbox[1], "y1": bbox[3], "glyphs": glyphs})\n        cells = block.get("bioparser_table_cells")\n        cell_items = cells if isinstance(cells, list) and cells else None\n        if not kept and cell_items is None:\n            continue\n        item: dict[str, object] = {"index": index}\n        if kept:\n            item["lines"] = kept\n        if cell_items is not None:\n            item["cells"] = cell_items\n        found.append(item)\n    return found',
    ),
    Hook(
        _GLYPHS,
        'def attach_lines(middle_json: Any) -> Any:\n    """Store the captured lines on the finished document and return it."""\n    captured = _captured.get()\n    _captured.set(None)  # Nothing from this document may reach the next one.\n    _pending_native.clear()\n    _native_page.set(None)\n    if isinstance(captured, dict) and captured.get("pages"):\n        middle_json.extensions = {**middle_json.extensions, "bioparser_lines": captured}\n    return middle_json',
        'def attach_lines(middle_json: Any) -> Any:\n    """Store the captured lines on the finished document and return it."""\n    captured = _captured.get()\n    _captured.set(None)  # Nothing from this document may reach the next one.\n    if isinstance(captured, dict) and captured.get("pages"):\n        tables = bioparser_tables._bioparser_split_tables(captured)\n        middle_json.extensions = {**middle_json.extensions, "bioparser_lines": captured}\n        if tables:\n            middle_json.extensions = {**middle_json.extensions, "bioparser_tables": tables}\n    return middle_json',
    ),
)

HOOKS = (
    MATERIAL_HOOKS
    + ANALYZER_HOOKS
    + PAGES_HOOKS
    + MINERU_TABLE_HOOKS
    + SLANET_HOOKS
    + WIRED_HOOKS
    + GLYPH_EXTENSION_HOOKS
)

FEATURE = Feature(
    name="table_cells",
    module="bioparser_tables",
    source=Path(__file__).resolve().parent,
    hooks=HOOKS,
    required={
        f"DocVortex is not {DOCVORTEX_VERSION}": (
            _MATERIAL,
            _PAGES,
        ),
        f"MinerU is not {MINERU_VERSION}": (
            _TABLES,
            _SLANET,
            _RECOVER,
        ),
        "Apply glyph_edges before table_cells": (_GLYPHS,),
    },
)
