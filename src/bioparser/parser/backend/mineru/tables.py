"""Table HTML of MinerU ``table_body`` leaves → ``TableContent``."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any

from pydantic import ValidationError

from bioparser.parser.backend.mineru.glyphs import text_lines_for_block
from bioparser.parser.backend.mineru.text import bbox_from_unit, collapse_math_digit_spaces
from bioparser.parser.models import BoundingBox, TableCell, TableContent, TextLine

_SUPERSCRIPTS = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_SUBSCRIPTS = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
_ORDINALS = frozenset({"st", "nd", "rd", "th"})
_FOOTNOTE_SUP = re.compile(r"^(?:[a-z](?:[,;\s]+[a-z])*|[*†‡§¶]+)$", re.IGNORECASE)


def _format_script(kind: str, raw: str, preceding: str) -> str:
    """Format HTML <sup>/<sub> content inside a table cell without emitting raw LaTeX."""
    text = raw.strip()
    if not text:
        return ""
    if text.isdigit():
        return text.translate(_SUPERSCRIPTS if kind == "sup" else _SUBSCRIPTS)
    if kind == "sup":
        prev = preceding.rstrip()
        if prev and prev[-1].isdigit() and text.casefold() in _ORDINALS:
            return text
        if prev and _FOOTNOTE_SUP.fullmatch(text):
            return ""
    return raw


class _HTMLTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cells: list[TableCell] = []
        self._table_depth = 0
        self._row = -1
        self._col = 0
        self._in_cell = False
        self._text: list[str] = []
        self._eq_depth = 0
        self._eq_text: list[str] = []
        self._script_tag: str | None = None
        self._script_depth = 0
        self._script_text: list[str] = []
        self._rowspan = 1
        self._colspan = 1
        self._occupied: set[tuple[int, int]] = set()

    def _active_buf(self) -> list[str]:
        if self._script_depth > 0:
            return self._script_text
        if self._eq_depth > 0:
            return self._eq_text
        return self._text

    def _flush_script(self) -> None:
        if self._script_tag is not None:
            target = self._eq_text if self._eq_depth > 0 else self._text
            preceding = "".join(target)
            formatted = _format_script(self._script_tag, "".join(self._script_text), preceding)
            if formatted:
                target.append(formatted)
        self._script_tag = None
        self._script_depth = 0
        self._script_text = []

    def _flush_eq(self) -> None:
        self._flush_script()
        if self._eq_text:
            self._text.append(collapse_math_digit_spaces("".join(self._eq_text)))
            self._eq_text = []
        self._eq_depth = 0

    def _close_cell(self) -> None:
        if not self._in_cell:
            return
        if self._script_depth > 0:
            self._script_depth = 0
            self._flush_script()
        self._flush_eq()
        text = "".join(self._text).strip()
        self.cells.append(
            TableCell(
                row=self._row,
                column=self._col,
                text=text,
                rowspan=self._rowspan,
                colspan=self._colspan,
            )
        )
        for row_off in range(self._rowspan):
            for col_off in range(self._colspan):
                self._occupied.add((self._row + row_off, self._col + col_off))
        self._col += self._colspan
        self._in_cell = False
        self._text = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._table_depth += 1
            return
        if self._table_depth != 1:
            return
        if tag == "tr":
            if self._in_cell:
                self._close_cell()
            self._row += 1
            self._col = 0
            return
        if tag not in {"td", "th"}:
            if self._in_cell:
                if tag == "eq":
                    if self._eq_depth == 0:
                        self._eq_text = []
                    self._eq_depth += 1
                elif tag in {"sup", "sub"}:
                    if self._script_depth == 0:
                        self._script_tag = tag
                        self._script_text = []
                    self._script_depth += 1
                elif tag == "br":
                    self._active_buf().append(" ")
            return
        if self._in_cell:
            self._close_cell()
        if self._row < 0:
            self._row = 0
            self._col = 0
        while (self._row, self._col) in self._occupied:
            self._col += 1
        attr = {key: value for key, value in attrs if value is not None}
        self._rowspan, self._colspan = _parse_cell_spans(attr.get("rowspan"), attr.get("colspan"))
        self._in_cell = True
        self._text = []
        self._eq_depth = 0
        self._eq_text = []
        self._script_tag = None
        self._script_depth = 0
        self._script_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            if self._table_depth == 1 and self._in_cell:
                self._close_cell()
            self._table_depth = max(0, self._table_depth - 1)
            return
        if self._table_depth != 1 or not self._in_cell:
            return
        if tag == "tr":
            self._close_cell()
            return
        if tag in {"sup", "sub"}:
            if self._script_depth > 0:
                self._script_depth -= 1
                if self._script_depth == 0:
                    self._flush_script()
            return
        if tag == "eq":
            if self._eq_depth > 0:
                self._eq_depth -= 1
                if self._eq_depth == 0:
                    self._flush_eq()
            return
        if tag not in {"td", "th"}:
            return
        self._close_cell()

    def handle_data(self, data: str) -> None:
        if self._in_cell and self._table_depth == 1:
            self._active_buf().append(data)

    def close(self) -> None:
        super().close()
        if self._in_cell:
            self._close_cell()


HTML_CELL_MAX_SPAN = 1000
HTML_CELL_MAX_OCCUPIED = 1000


def _parse_cell_spans(rowspan: str | None, colspan: str | None) -> tuple[int, int]:
    def parse_axis(raw: str | None) -> int:
        if raw is None:
            return 1
        try:
            value = int(raw)
        except ValueError:
            return 1
        if value < 1:
            return 1
        return min(value, HTML_CELL_MAX_SPAN)

    rows, cols = parse_axis(rowspan), parse_axis(colspan)
    if rows * cols <= HTML_CELL_MAX_OCCUPIED:
        return rows, cols
    if rows >= cols:
        return max(1, HTML_CELL_MAX_OCCUPIED // cols), cols
    return rows, max(1, HTML_CELL_MAX_OCCUPIED // rows)


def _cells_from_html(html: str) -> list[TableCell]:
    parser = _HTMLTableParser()
    parser.feed(html)
    parser.close()
    return parser.cells


def table_cells_by_block(
    extension: object,
) -> dict[tuple[int, int], dict[tuple[int, int], dict[str, Any]]]:
    """``(page_idx, block index)`` to ``(row, column)`` cell geometry from MinerU."""
    if not isinstance(extension, dict) or extension.get("version") != 1:
        return {}
    pages = extension.get("pages")
    if not isinstance(pages, list):
        return {}
    found: dict[tuple[int, int], dict[tuple[int, int], dict[str, Any]]] = {}
    for page in pages:
        if not isinstance(page, dict):
            continue
        page_idx = page.get("page_idx")
        blocks = page.get("blocks")
        if (
            isinstance(page_idx, bool)
            or not isinstance(page_idx, int)
            or not isinstance(blocks, list)
        ):
            continue
        for block in blocks:
            if not isinstance(block, dict):
                continue
            index = block.get("index")
            raw_cells = block.get("cells")
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or not isinstance(raw_cells, list)
            ):
                continue
            by_cell: dict[tuple[int, int], dict[str, Any]] = {}
            for raw in raw_cells:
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
                by_cell[(row, column)] = raw
            if by_cell:
                found[(page_idx, index)] = by_cell
    return found


def _cell_bbox(raw: object) -> BoundingBox | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(value) for value in raw)
    except (TypeError, ValueError):
        return None
    return bbox_from_unit((x0, y0, x1, y1))


def _lines_fit_cell(lines: list[TextLine], bbox: BoundingBox | None) -> bool:
    """Whether every line sits inside the cell box, give or take a margin.

    Lines that spill far outside belong to a neighbour, so the cell keeps its box only.
    """
    if bbox is None:
        return True
    width = bbox.x1 - bbox.x0
    height = bbox.y1 - bbox.y0
    if width <= 0 or height <= 0:
        return False
    margin_x = width * 0.08
    margin_y = height * 0.25
    for line in lines:
        left = [value for value in line.x0 if value is not None]
        right = [value for value in line.x1 if value is not None]
        if not left or not right:
            continue
        too_wide = max(right) - min(left) > width * 1.15
        too_far_across = min(left) < bbox.x0 - margin_x or max(right) > bbox.x1 + margin_x
        too_far_down = line.y0 < bbox.y0 - margin_y or line.y1 > bbox.y1 + margin_y
        if too_wide or too_far_across or too_far_down:
            return False
    return True


def _cell_lines(text: str, raw: object, bbox: BoundingBox | None) -> list[TextLine]:
    try:
        lines = text_lines_for_block(text, raw)
    except (TypeError, ValueError):
        return []
    return lines if _lines_fit_cell(lines, bbox) else []


def cells_with_geometry(
    cells: list[TableCell], geometry: dict[tuple[int, int], dict[str, Any]]
) -> list[TableCell]:
    """Attach a measured box and glyph lines. A cell with no entry is unchanged."""
    updated: list[TableCell] = []
    for cell in cells:
        raw = geometry.get((cell.row, cell.column))
        if raw is None:
            updated.append(cell)
            continue
        try:
            measured_bbox = _cell_bbox(raw.get("bbox"))
            updated.append(
                TableCell.model_validate(
                    {
                        **cell.model_dump(),
                        "bbox": measured_bbox,
                        "lines": _cell_lines(cell.text, raw.get("lines"), measured_bbox),
                    }
                )
            )
        except ValidationError:
            updated.append(cell)
    return updated


def table_from_html(html: str) -> TableContent | None:
    if not html.strip():
        return None
    cells = _cells_from_html(html)
    if not cells:
        return None
    return TableContent(cells=cells)
