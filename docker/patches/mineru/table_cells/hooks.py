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
_WINDOW = "mineru/backend/analysis/pdf/window.py"
_HYBRID = "mineru/model/runtime/hybrid.py"
_GLYPHS = "bioparser_glyphs.py"

# -- 1. DocVortex native recovery: cells on the HTML and through PDFTableResult ------


MATERIAL_HOOKS = (
    Hook(
        _MATERIAL,
        """    \"\"\"统一表格恢复和上下标物化，保留调用方接受或回退的决策权。\"\"\"
    try:
        result = recover_native_pdf_table(table_input)
""",
        """    \"\"\"统一表格恢复和上下标物化，保留调用方接受或回退的决策权。\"\"\"
    bioparser_tables._bioparser_forget_native_cells()
    try:
        result = recover_native_pdf_table(table_input)
""",
    ),
    Hook(
        _MATERIAL,
        """        preserve_font_styles=preserve_font_styles,
    )
    return content, result
""",
        """        preserve_font_styles=preserve_font_styles,
    )
    if content:
        bioparser_tables._bioparser_remember_native_cells(content, result, table_input)
    return content, result
""",
    ),
    Hook(
        _MATERIAL,
        """        table_blocks.append(
            {
                "type": "table",
                "bbox": body_bbox,
                "angle": output_angle,
                "content": content,
            }
        )
""",
        """        table_blocks.append(
            {
                "type": "table",
                "bbox": body_bbox,
                "angle": output_angle,
                "content": content,
                "bioparser_table_cells": bioparser_tables._bioparser_cells_matching(content),
            }
        )
""",
    ),
)

# -- 2. Analyzer output and tagged PDF tables --------------------------------------

ANALYZER_HOOKS = (
    Hook(
        _PIPELINE,
        """    if block.get("_protected_hard_break_before"):
        output_block["_paragraph_boundary"] = True
""",
        """    saved_cells = block.get("bioparser_table_cells")
    if isinstance(saved_cells, list) and saved_cells:
        output_block["bioparser_table_cells"] = saved_cells
    if block.get("_protected_hard_break_before"):
        output_block["_paragraph_boundary"] = True
""",
    ),
    Hook(
        _ANALYZERS,
        "    diagnostics: tuple[str, ...] = ()\n",
        "    diagnostics: tuple[str, ...] = ()\n    bioparser_table_cells: tuple = ()\n",
    ),
    Hook(
        _ANALYZERS,
        """    html, recovered = result
    return PDFTableResult(html, recovered.source, recovered.confidence, recovered.diagnostics)
""",
        """    html, recovered = result
    cells = bioparser_tables._bioparser_cells_matching(html)
    return PDFTableResult(html, recovered.source, recovered.confidence, recovered.diagnostics, tuple(cells))
""",
    ),
    Hook(
        _TAGGED,
        """        return self.block(node, "table", "<table>" + "".join(rendered) + "</table>")
""",
        """        block = self.block(node, "table", "<table>" + "".join(rendered) + "</table>")
        saved = bioparser_tables._bioparser_tagged_cells(
            [(row, column, row_span, cell) for row, column, row_span, _col_span, cell in cells_by_row],
            selected_rows,
            self.objects,
            _box,
            _normalized_box,
            self.page.size,
            self.suppressed_spaces,
        )
        if saved:
            block["bioparser_table_cells"] = saved
        return block
""",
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
        """                    token_kinds.append("text")
            except Exception as exc:
                logger.warning(f"Hybrid medium table OCR failed""",
        """                    token_kinds.append("text")
                    bioparser_tables._bioparser_note_table_chars(
                        table_task, normalized_text, text, rec_result, box
                    )
            except Exception as exc:
                logger.warning(f"Hybrid medium table OCR failed""",
    ),
    Hook(
        _TABLES,
        "from __future__ import annotations\n",
        "from __future__ import annotations\n\nimport bioparser_tables\n",
    ),
    Hook(
        _TABLES,
        """            table_block["content"] = result.html
            accepted_entries.append(table_entry)
""",
        """            table_block["content"] = result.html
            saved_cells = getattr(result, "bioparser_table_cells", None)
            if saved_cells:
                table_block["bioparser_table_cells"] = list(saved_cells)
            accepted_entries.append(table_entry)
""",
    ),
    Hook(
        "mineru/backend/analysis/pdf/tables.py",
        '                    "ocr_result": [],\n                    "atomic_token_indices": frozenset(),\n',
        '                    "ocr_result": [],\n                    "page_size": page_size,\n                    "atomic_token_indices": frozenset(),\n',
    ),
    Hook(
        "mineru/backend/analysis/pdf/tables.py",
        """    for table_task in table_tasks:
        cls_label = table_task["table_res"].get("cls_label")
        try:
            cls_score = float(table_task["table_res"].get("cls_score", 0.0) or 0.0)
        except (TypeError, ValueError):
            cls_score = 0.0
        use_wired_model = cls_label == AtomicModelName.WiredTable or (
            cls_label == AtomicModelName.WirelessTable and cls_score < 0.9
        )
        if use_wired_model:
            try:
                wireless_html = table_task["table_res"].get("html", "") or ""
                wired_html = local_model_context.wired_table_model.predict(
                    table_task["wired_table_img"],
                    table_task["ocr_result"],
                    wireless_html,
                    atomic_token_indices=table_task["atomic_token_indices"],
                )
                if wired_html is not None:
                    table_task["table_res"]["html"] = wired_html
            except Exception as exc:
                logger.warning(f"Hybrid medium wired table recognition failed: page_idx={table_task['page_idx']}, error={exc}")

        html_code = _trim_medium_table_html(table_task["table_res"].get("html", ""))
        if html_code:
            table_task["table_block"]["content"] = html_code
""",
        """    for table_task in table_tasks:
        cls_label = table_task["table_res"].get("cls_label")
        try:
            cls_score = float(table_task["table_res"].get("cls_score", 0.0) or 0.0)
        except (TypeError, ValueError):
            cls_score = 0.0
        use_wired_model = cls_label == AtomicModelName.WiredTable or (
            cls_label == AtomicModelName.WirelessTable and cls_score < 0.9
        )
        wireless_html = _trim_medium_table_html(table_task["table_res"].get("html", ""))
        wired_cells: list[dict[str, object]] = []
        if use_wired_model:
            try:
                wireless_raw = table_task["table_res"].get("html", "") or ""
                wired_html = local_model_context.wired_table_model.predict(
                    table_task["wired_table_img"],
                    table_task["ocr_result"],
                    wireless_raw,
                    atomic_token_indices=table_task["atomic_token_indices"],
                )
                wired_cells = list(getattr(local_model_context.wired_table_model, "bioparser_cells", []) or [])
                if wired_html is not None:
                    table_task["table_res"]["html"] = wired_html
            except Exception as exc:
                logger.warning(f"Hybrid medium wired table recognition failed: page_idx={table_task['page_idx']}, error={exc}")

        html_code = _trim_medium_table_html(table_task["table_res"].get("html", ""))
        if html_code:
            table_task["table_block"]["content"] = html_code
        wireless_records = bioparser_tables._bioparser_task_wireless_cells(table_task)
        records = (
            wired_cells
            if wired_cells
            else wireless_records
            if wireless_records
            else None
        )
        structure_cells = bioparser_tables._bioparser_structure_cells(table_task, records)
        if structure_cells:
            table_task["table_block"]["bioparser_table_cells"] = structure_cells
""",
    ),
)

# -- 4. Wireless structure model: crop-space boxes beside the HTML -----------------

SLANET_HOOKS = (
    Hook(
        _SLANET,
        """class PaddleTable:
""",
        """def _bioparser_slanet_cells(cell_bboxes, logic_points):
    \"\"\"One crop-space box per structure cell that the wireless model actually drew.\"\"\"
    try:
        boxes = list(cell_bboxes)
        points = list(logic_points)
    except TypeError:
        return []
    if len(boxes) != len(points):
        return []
    records = []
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


class PaddleTable:
""",
    ),
    Hook(
        _SLANET,
        "    elapse: Optional[float] = None\n",
        "    elapse: Optional[float] = None\n    bioparser_cells: Optional[list] = None\n",
    ),
    Hook(
        _SLANET,
        """        # 过滤掉占位的bbox
        mask = ~np.all(cell_bboxes == 0, axis=1)
        cell_bboxes = cell_bboxes[mask]

        logic_points = self.table_matcher.decode_logic_points(pred_structures)
        elapse = time.perf_counter() - s
        return PaddleTableOutput(pred_html, cell_bboxes, logic_points, elapse)
""",
        """        logic_points = self.table_matcher.decode_logic_points(pred_structures)
        bioparser_cells = _bioparser_slanet_cells(cell_bboxes, logic_points)
        # 过滤掉占位的bbox
        mask = ~np.all(cell_bboxes == 0, axis=1)
        cell_bboxes = cell_bboxes[mask]

        elapse = time.perf_counter() - s
        return PaddleTableOutput(pred_html, cell_bboxes, logic_points, elapse, bioparser_cells)
""",
    ),
    Hook(
        _SLANET,
        """            # 过滤掉占位的bbox
            mask = ~np.all(cell_bboxes == 0, axis=1)
            cell_bboxes = cell_bboxes[mask]

            logic_points = self.table_matcher.decode_logic_points(pred_structures)
            result = PaddleTableOutput(pred_html, cell_bboxes, logic_points, 0)
""",
        """            logic_points = self.table_matcher.decode_logic_points(pred_structures)
            bioparser_cells = _bioparser_slanet_cells(cell_bboxes, logic_points)
            # 过滤掉占位的bbox
            mask = ~np.all(cell_bboxes == 0, axis=1)
            cell_bboxes = cell_bboxes[mask]

            result = PaddleTableOutput(pred_html, cell_bboxes, logic_points, 0, bioparser_cells)
""",
    ),
    Hook(
        _SLANET,
        """                    table_res["wireless_logic_points"] = result.logic_points
                    if result.pred_html is not None:
                        table_res['table_res']['html'] = result.pred_html
""",
        """                    table_res["wireless_logic_points"] = result.logic_points
                    if result.bioparser_cells:
                        table_res["bioparser_cells"] = result.bioparser_cells
                    if result.pred_html is not None:
                        table_res['table_res']['html'] = result.pred_html
""",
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
        """                temp += f"<td{row_span_str}{col_span_str}>{text}</td>"
""",
        """                saved = getattr(plot_html_table, "bioparser_cells", None)
                poly = (
                    normalized_bboxes[cell_idx]
                    if normalized_bboxes is not None and 0 <= cell_idx < len(normalized_bboxes)
                    else None
                )
                if isinstance(saved, list) and poly is not None:
                    xs = [float(point[0]) for point in poly]
                    ys = [float(point[1]) for point in poly]
                    rect = [min(xs), min(ys), max(xs), max(ys)]
                    if rect[2] > rect[0] and rect[3] > rect[1]:
                        saved.append({"row": row - row_start, "col": col - col_start, "bbox": rect})
                temp += f"<td{row_span_str}{col_span_str}>{text}</td>"
""",
    ),
    Hook(
        _WIRED,
        """            wired_table_results = self.wired_table_model(np_img, ocr_result, atomic_token_indices=atomic_token_indices)
""",
        """            wired_table_results = self.wired_table_model(np_img, ocr_result, atomic_token_indices=atomic_token_indices)
            self.bioparser_cells = list(getattr(plot_html_table, "bioparser_cells", []) or [])
""",
    ),
)

# -- 6. Finished document: table cells beside glyph lines in extensions --------------

GLYPH_EXTENSION_HOOKS = (
    Hook(
        _GLYPHS,
        """def _glyph_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, object]]:
    \"\"\"Blocks of a flat page that have glyph lines, keyed by the index each one just got.\"\"\"
    found: list[dict[str, object]] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        index = block.get("index")
        # Tagged text keeps its measured lines apart from the public one-box line.
        lines = block.get("_lines") or block.get("lines") or _pending_lines_for_block(block)
        if not isinstance(index, int) or isinstance(index, bool):
            continue
        if not isinstance(lines, list) or not lines:
            continue
        kept: list[dict[str, object]] = []
        for line in lines:
            if not isinstance(line, dict):
                continue
            bbox = line.get("bbox")
            glyphs = line.get("glyphs")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                continue
            if not isinstance(glyphs, list):
                continue
            kept.append({"y0": bbox[1], "y1": bbox[3], "glyphs": glyphs})
        if kept:
            found.append({"index": index, "lines": kept})
    return found""",
        """def _glyph_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, object]]:
    \"\"\"Blocks of a flat page that have glyph lines, keyed by the index each one just got.\"\"\"
    found: list[dict[str, object]] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        index = block.get("index")
        # Tagged text keeps its measured lines apart from the public one-box line.
        lines = block.get("_lines") or block.get("lines")
        if not isinstance(index, int) or isinstance(index, bool):
            continue
        kept: list[dict[str, object]] = []
        if isinstance(lines, list):
            for line in lines:
                if not isinstance(line, dict):
                    continue
                bbox = line.get("bbox")
                glyphs = line.get("glyphs")
                if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                    continue
                if not isinstance(glyphs, list):
                    continue
                kept.append({"y0": bbox[1], "y1": bbox[3], "glyphs": glyphs})
        cells = block.get("bioparser_table_cells")
        cell_items = cells if isinstance(cells, list) and cells else None
        if not kept and cell_items is None:
            continue
        item: dict[str, object] = {"index": index}
        if kept:
            item["lines"] = kept
        if cell_items is not None:
            item["cells"] = cell_items
        found.append(item)
    return found""",
    ),
    Hook(
        _GLYPHS,
        """def attach_lines(middle_json: Any) -> Any:
    \"\"\"Store the captured lines on the finished document and return it.\"\"\"
    captured = _captured.get()
    _captured.set(None)  # Nothing from this document may reach the next one.
    _pending_native.clear()
    _native_page.set(None)
    if isinstance(captured, dict) and captured.get("pages"):
        middle_json.extensions = {**middle_json.extensions, "bioparser_lines": captured}
    return middle_json""",
        """def attach_lines(middle_json: Any) -> Any:
    \"\"\"Store the captured lines on the finished document and return it.\"\"\"
    captured = _captured.get()
    _captured.set(None)  # Nothing from this document may reach the next one.
    if isinstance(captured, dict) and captured.get("pages"):
        tables = bioparser_tables._bioparser_tables_extension(captured, middle_json)
        middle_json.extensions = {**middle_json.extensions, "bioparser_lines": captured}
        if tables:
            middle_json.extensions = {**middle_json.extensions, "bioparser_tables": tables}
    return middle_json""",
    ),
)

VLM_GEOMETRY_HOOKS = (
    Hook(
        _TABLES,
        """def _remove_flash_ocr_table_inner_blocks(
""",
        """def _collect_vlm_table_geometry_tasks(
    model_list: list[list[dict[str, Any]]],
    np_images: list[np.ndarray],
) -> list[dict[str, Any]]:
    \"\"\"Tables that already have VLM HTML but no measured cell boxes.\"\"\"
    table_tasks: list[dict[str, Any]] = []
    for page_idx, (page_model_list, np_image) in enumerate(zip(model_list, np_images, strict=False)):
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
            vlm_html = bioparser_tables._bioparser_vlm_table_html(block)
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


def _apply_vlm_table_cell_geometry(
    local_model_context: HybridLocalModelContext,
    model_list: list[list[dict[str, Any]]],
    np_images: list[np.ndarray],
) -> None:
    \"\"\"Second pass: keep the vision HTML and find each cell's ink on the crop.\"\"\"
    table_tasks = _collect_vlm_table_geometry_tasks(model_list, np_images)
    if not table_tasks:
        return

    _prepare_medium_table_ocr_results(local_model_context, table_tasks)

    # The matcher fits its own row and column bands from the OCR, so no structure
    # model runs here.
    for table_task in table_tasks:
        if isinstance(table_task.get("table_block"), dict):
            bioparser_tables._bioparser_attach_vlm_cells(table_task)


def _remove_flash_ocr_table_inner_blocks(
""",
        marker="def _collect_vlm_table_geometry_tasks(",
    ),
    Hook(
        _WINDOW,
        """    with stage_timer("pdf.image_assets"):
        _attach_visual_block_images(
            window_model_list,
            images_list,
            page_start_index=window.start,
        )
    return window_model_list
""",
        """    with stage_timer("pdf.image_assets"):
        _attach_visual_block_images(
            window_model_list,
            images_list,
            page_start_index=window.start,
        )
    if effort in {"high", "xhigh"}:
        from .tables import _apply_vlm_table_cell_geometry

        _apply_vlm_table_cell_geometry(local_model_context, window_model_list, np_images)
    return window_model_list
""",
    ),
)

# The detector shrinks a crop until its long side is 960. A wide table of small digits
# is then read from about half size. Table OCR keeps the crop up to the 4000px cap.
# The limit is part of the model cache key, so body OCR and the orientation model stay
# on 960.
OCR_LIMIT_HOOKS = (
    Hook(
        _HYBRID,
        """def ocr_model_init(
    det_db_box_thresh: float = 0.5,
    lang: str | None = None,
    det_db_unclip_ratio: float = 1.5,
    enable_merge_det_boxes: bool = True,
    device: str | None = None,
) -> \"PytorchPaddleOCR\":
    \"\"\"按语言和检测阈值初始化本地 Paddle OCR 模型。\"\"\"

    from ..ocr.pytorch_paddle import PytorchPaddleOCR

    ocr_kwargs = {
        \"device\": device,
        \"lang\": normalize_ocr_model_lang(lang),
        \"det_db_box_thresh\": det_db_box_thresh,
        \"det_db_unclip_ratio\": det_db_unclip_ratio,
        \"enable_merge_det_boxes\": enable_merge_det_boxes,
    }
    return PytorchPaddleOCR(**ocr_kwargs)
""",
        """def ocr_model_init(
    det_db_box_thresh: float = 0.5,
    lang: str | None = None,
    det_db_unclip_ratio: float = 1.5,
    enable_merge_det_boxes: bool = True,
    device: str | None = None,
    det_limit_side_len: float = 960,
) -> \"PytorchPaddleOCR\":
    \"\"\"按语言和检测阈值初始化本地 Paddle OCR 模型。\"\"\"

    from ..ocr.pytorch_paddle import PytorchPaddleOCR

    ocr_kwargs = {
        \"device\": device,
        \"lang\": normalize_ocr_model_lang(lang),
        \"det_db_box_thresh\": det_db_box_thresh,
        \"det_db_unclip_ratio\": det_db_unclip_ratio,
        \"enable_merge_det_boxes\": enable_merge_det_boxes,
        \"det_limit_side_len\": det_limit_side_len,
    }
    return PytorchPaddleOCR(**ocr_kwargs)
""",
    ),
    Hook(
        _HYBRID,
        """        elif atom_model_name in [AtomicModelName.OCR]:
            key = (
                atom_model_name,
                kwargs.get(\"det_db_box_thresh\", 0.5),
                ocr_singleton_lang,
                kwargs.get(\"det_db_unclip_ratio\", 1.5),
                kwargs.get(\"enable_merge_det_boxes\", True),
            )
""",
        """        elif atom_model_name in [AtomicModelName.OCR]:
            key = (
                atom_model_name,
                kwargs.get(\"det_db_box_thresh\", 0.5),
                ocr_singleton_lang,
                kwargs.get(\"det_db_unclip_ratio\", 1.5),
                kwargs.get(\"enable_merge_det_boxes\", True),
                kwargs.get(\"det_limit_side_len\", 960),
            )
""",
    ),
    Hook(
        _HYBRID,
        """            atom_model = ocr_model_init(
                kwargs.get(\"det_db_box_thresh\", 0.5),
                kwargs.get(\"lang\"),
                kwargs.get(\"det_db_unclip_ratio\", 1.5),
                kwargs.get(\"enable_merge_det_boxes\", True),
                device=kwargs.get(\"device\"),
            )
""",
        """            atom_model = ocr_model_init(
                kwargs.get(\"det_db_box_thresh\", 0.5),
                kwargs.get(\"lang\"),
                kwargs.get(\"det_db_unclip_ratio\", 1.5),
                kwargs.get(\"enable_merge_det_boxes\", True),
                device=kwargs.get(\"device\"),
                det_limit_side_len=kwargs.get(\"det_limit_side_len\", 960),
            )
""",
    ),
    Hook(
        _HYBRID,
        """    def get_ocr_model(
        self,
        det_db_box_thresh: float = 0.5,
        det_db_unclip_ratio: float = 1.5,
        enable_merge_det_boxes: bool = True,
    ) -> \"PytorchPaddleOCR\":
        \"\"\"获取 OCR 原子模型，默认使用当前 Hybrid 本地上下文语言并复用 singleton 缓存。\"\"\"
        return self._get_atom_model(
            small_backend=self.small_backend,
            device=self.device,
            atom_model_name=AtomicModelName.OCR,
            det_db_box_thresh=det_db_box_thresh,
            lang=\"ch\",
            det_db_unclip_ratio=det_db_unclip_ratio,
            enable_merge_det_boxes=enable_merge_det_boxes,
        )
""",
        """    def get_ocr_model(
        self,
        det_db_box_thresh: float = 0.5,
        det_db_unclip_ratio: float = 1.5,
        enable_merge_det_boxes: bool = True,
        det_limit_side_len: float = 960,
    ) -> \"PytorchPaddleOCR\":
        \"\"\"获取 OCR 原子模型，默认使用当前 Hybrid 本地上下文语言并复用 singleton 缓存。\"\"\"
        return self._get_atom_model(
            small_backend=self.small_backend,
            device=self.device,
            atom_model_name=AtomicModelName.OCR,
            det_db_box_thresh=det_db_box_thresh,
            lang=\"ch\",
            det_db_unclip_ratio=det_db_unclip_ratio,
            enable_merge_det_boxes=enable_merge_det_boxes,
            det_limit_side_len=det_limit_side_len,
        )
""",
    ),
    Hook(
        _TABLES,
        """    \"\"\"遮盖表内图片和公式后逐表执行 OCR，并合并内联对象 token。\"\"\"
    from ....model.runtime.hybrid import run_ocr_inference

    table_ocr_model = None
    try:
        table_ocr_model = local_model_context.get_ocr_model(
            det_db_box_thresh=0.5,
            det_db_unclip_ratio=1.6,
            enable_merge_det_boxes=False,
        )
""",
        """    \"\"\"遮盖表内图片和公式后逐表执行 OCR，并合并内联对象 token。\"\"\"
    from ....model.runtime.hybrid import run_ocr_inference

    table_ocr_model = None
    try:
        table_ocr_model = local_model_context.get_ocr_model(
            det_db_box_thresh=0.5,
            det_db_unclip_ratio=1.6,
            enable_merge_det_boxes=False,
            det_limit_side_len=4000,
        )
""",
    ),
    Hook(
        _TABLES,
        """    _remove_flash_ocr_table_inner_blocks(images_list, model_list)

    try:
        table_ocr_model = local_model_context.get_ocr_model(
            det_db_box_thresh=0.5,
            det_db_unclip_ratio=1.6,
            enable_merge_det_boxes=False,
        )
""",
        """    _remove_flash_ocr_table_inner_blocks(images_list, model_list)

    try:
        table_ocr_model = local_model_context.get_ocr_model(
            det_db_box_thresh=0.5,
            det_db_unclip_ratio=1.6,
            enable_merge_det_boxes=False,
            det_limit_side_len=4000,
        )
""",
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
    + VLM_GEOMETRY_HOOKS
    + OCR_LIMIT_HOOKS
)

FEATURE = Feature(
    name="table_cells",
    modules=("bioparser_tables", "bioparser_table_match"),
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
            _WINDOW,
            _HYBRID,
        ),
        "Apply glyph_edges before table_cells": (_GLYPHS,),
    },
)
