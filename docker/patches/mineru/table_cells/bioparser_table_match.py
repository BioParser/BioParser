"""Read each table cell from the OCR of its crop.

Native HTML, structure-model HTML, and vision HTML all arrive here as text. The
OCR characters of the upright crop are the ink. Bands come from cells whose text
is unique, and equal shares cover the rest. A cell whose text is not found keeps
no box.

Spaces are ignored. The written text is tried first. If that misses, ``\\pm``
becomes ± and braces are dropped. ``<eq>`` tags are stripped and the command
inside stays, so the same ``\\pm`` still matches. An ``<img>`` token is dropped.
The match has to be one contiguous run of whole OCR tokens.
"""

from __future__ import annotations

import html
import itertools
import unicodedata
from collections.abc import Sequence
from difflib import SequenceMatcher
from html.parser import HTMLParser
from typing import Any

from patchkit.guard import isolated, nothing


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


class _VlmHtmlGridMeta(HTMLParser):
    """VLM table anchors with span sizes and grid extents."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.keys: set[tuple[int, int]] = set()
        self.spans: dict[tuple[int, int], tuple[int, int]] = {}
        self.nrows = 0
        self.ncols = 0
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
        key = (self._row, self._col)
        self.keys.add(key)
        self.spans[key] = (self._rowspan, self._colspan)
        for row_off in range(self._rowspan):
            for col_off in range(self._colspan):
                self._occupied.add((self._row + row_off, self._col + col_off))
        self.nrows = max(self.nrows, self._row + self._rowspan)
        self.ncols = max(self.ncols, self._col + self._colspan)
        self._col += self._colspan
        self._in_cell = False


def _vlm_equal_crop_slots(
    meta: _VlmHtmlGridMeta, table_width: float, table_height: float
) -> dict[tuple[int, int], list[float]]:
    """Rough crop-space rectangles for each VLM anchor (uniform row/col bands)."""
    if meta.nrows < 1 or meta.ncols < 1 or table_width <= 0 or table_height <= 0:
        return {}
    slots: dict[tuple[int, int], list[float]] = {}
    for (row, column), (rowspan, colspan) in meta.spans.items():
        slots[(row, column)] = [
            (column / meta.ncols) * table_width,
            (row / meta.nrows) * table_height,
            ((column + colspan) / meta.ncols) * table_width,
            ((row + rowspan) / meta.nrows) * table_height,
        ]
    return slots


def _vlm_parse_span(raw: str | None) -> int:
    if raw is None:
        return 1
    try:
        value = int(raw)
    except ValueError:
        return 1
    return max(1, min(value, 1000))


class _VlmCellTexts(_VlmHtmlGridMeta):
    """Grid meta, plus the text of each anchor in document order (``<br>`` is a space)."""

    def __init__(self) -> None:
        super().__init__()
        self.texts: dict[tuple[int, int], str] = {}
        self.order: list[tuple[int, int]] = []
        self._buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br" and self._in_cell and self._table_depth == 1:
            self._buffer.append(" ")
            return
        was_in_cell = self._in_cell
        super().handle_starttag(tag, attrs)
        if self._in_cell and not was_in_cell:
            self._buffer = []

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._table_depth == 1 and self._in_cell:
            key = (self._row, self._col)
            self.texts[key] = "".join(self._buffer).strip()
            self.order.append(key)
            self._buffer = []
        super().handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._in_cell and self._table_depth == 1:
            self._buffer.append(data)


# The recognizer and the vision model draw the same mark with different code points.
# Compatibility forms (superscript and subscript digits, the micro sign, fullwidth
# letters) fold through NFKC below. These are the twins NFKC leaves alone.
_TWINS = str.maketrans(
    {
        "\u2010": "-",  # hyphens and minus signs
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u2018": "'",  # quotes and primes
        "\u2019": "'",
        "\u02bc": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2033": '"',
        "\u00ba": "\u00b0",  # degree sign and its look-alikes
        "\u02da": "\u00b0",
        "\u2215": "/",  # division and fraction slashes
        "\u2044": "/",
    }
)


def _bioparser_norm_char(char: str) -> str:
    # An accented i is the same letter. The base stays one character, so the OCR
    # indexes still line up. A bare capital I is left for the rule below.
    decomposed = unicodedata.normalize("NFD", char)
    if len(decomposed) > 1 and decomposed[0] in {"i", "I"}:
        char = "i"
    # The recognizer often reads a capital I, and sometimes a digit 1, as a lowercase l.
    if char in {"I", "|", "1"}:
        return "l"
    lowered = char.lower()
    if len(lowered) != 1:
        return char
    folded = unicodedata.normalize("NFKC", lowered.translate(_TWINS))
    # The match compares text by index, so a character must stay one character.
    return folded if len(folded) == 1 else lowered


def _bioparser_norm_text(text: str) -> str:
    return "".join(_bioparser_norm_char(char) for char in text if not char.isspace())


# A command the crop prints as one character. The name is replaced before the
# backslash is dropped, or ``\pm`` would be left as the letters pm. This is not a
# LaTeX reader. A fraction, a root, or a command that is not in this list stays words.
_LATEX_CHARACTERS = {
    "Delta": "\u0394",
    "dagger": "\u2020",
    "pm": "\u00b1",
    "tau": "\u03c4",
}


def _bioparser_plain_marks(text: str, *, dagger: str = "\u2020") -> str:
    """The vision text with superscript and subscript marks taken out.

    The crop prints ``\\_`` as an underscore and a listed command as its character.
    A caret, a bare underscore, a brace, and a backslash are the model's marks, not
    ink. The written text is tried first, because the OCR sometimes prints the caret
    too. ``dagger`` is the character used for ``\\dagger``. The recognizer sometimes
    reads that mark as a plus, so the caller tries both.
    """
    text = text.replace("\\_", "\ue000")
    commands = {**_LATEX_CHARACTERS, "dagger": dagger}
    for name in sorted(commands, key=len, reverse=True):
        text = text.replace("\\" + name, commands[name])
    kept: list[str] = []
    for char in text:
        if char in "^_{}\\":
            continue
        if char == "\ue000":
            char = "_"
        if not char.isspace():
            kept.append(_bioparser_norm_char(char))
    return "".join(kept)


def _bioparser_targets(text: str) -> list[str]:
    raw = _bioparser_norm_text(text)
    plains = [_bioparser_plain_marks(text)]
    if "\\dagger" in text:
        plains.append(_bioparser_plain_marks(text, dagger="+"))
    targets = [raw] if raw else []
    for plain in plains:
        if plain and plain not in targets:
            targets.append(plain)
    return targets


def _bioparser_token_key(text: str, rect: Sequence[float]) -> tuple[Any, ...]:
    return (text, *(round(float(value), 1) for value in rect))


@isolated(nothing)
def _bioparser_note_table_chars(
    table_task: Any, normalized_text: str, text: str, rec_result: Any, box: Any
) -> None:
    """Keep the recognizer's per-character edges for one table OCR line.

    ``table_task["bioparser_token_chars"]`` maps the line's text and rectangle to
    ``(char, x0, x1)`` in crop space. A line the recognizer gave no columns for, or whose
    text was normalized after recognition, is left out and later falls back to equal slices.
    """
    if not isinstance(table_task, dict) or normalized_text != text:
        return
    info = rec_result[2] if isinstance(rec_result, (list, tuple)) and len(rec_result) > 2 else None
    rect = _bioparser_quad_rect(box)
    if info is None or rect is None:
        return
    try:
        from bioparser_glyphs import ocr_chars  # type: ignore[import-not-found]
    except ImportError:
        return
    placed = ocr_chars(text, info, rect)
    if not placed:
        return
    table_task.setdefault("bioparser_token_chars", {})[_bioparser_token_key(text, rect)] = [
        (item["char"], float(item["bbox"][0]), float(item["bbox"][2])) for item in placed
    ]


def _bioparser_marker_text(text: str) -> str | None:
    """The text inside a masked formula, or an empty string for an image.

    ``None`` means this token is ordinary OCR text. The ``<eq>`` tags are the mask,
    not ink. The command inside stays, so ``\\pm`` still matches the cell text.
    """
    if text.startswith("<img"):
        return ""
    if not (text.startswith("<eq>") and text.endswith("</eq>")):
        return None
    return text[4:-5]


def _bioparser_ocr_chars(ocr_result: Any, token_chars: Any = None) -> list[dict[str, Any]]:
    """One entry per non-space OCR character, in reading order, boxed in crop space.

    A line the recognizer measured (``token_chars``) gives each character its own edges.
    Any other line gives each character an equal slice of its box.
    """
    exact_by_key = token_chars if isinstance(token_chars, dict) else {}
    tokens: list[tuple[list[float], str]] = []
    for item in ocr_result or []:
        if not isinstance(item, (list, tuple)) or len(item) < 2 or not isinstance(item[1], str):
            continue
        rect = _bioparser_quad_rect(item[0])
        text = html.unescape(item[1])
        if rect is None or not text.strip():
            continue
        # A masked formula is put back as ``<eq>latex</eq>``. The tags are not ink.
        marker = _bioparser_marker_text(text)
        if marker is not None:
            if not marker:
                continue
            text = marker
        tokens.append((rect, text))
    tokens.sort(key=lambda token: (token[0][1] + token[0][3]) / 2)
    ordered: list[tuple[list[float], str]] = []
    cluster: list[tuple[list[float], str]] = []
    reference = 0.0
    limit = 0.0
    for token in tokens:
        center = (token[0][1] + token[0][3]) / 2
        if cluster and abs(center - reference) > limit:
            ordered.extend(sorted(cluster, key=lambda item: item[0][0]))
            cluster = []
        if not cluster:
            reference = center
            limit = 0.5 * (token[0][3] - token[0][1])
        cluster.append(token)
    ordered.extend(sorted(cluster, key=lambda item: item[0][0]))
    chars: list[dict[str, Any]] = []
    for token_index, (rect, text) in enumerate(ordered):
        exact = exact_by_key.get(_bioparser_token_key(text, rect))
        if not isinstance(exact, list) or len(exact) != len(text):
            exact = None
        step = (rect[2] - rect[0]) / len(text)
        visible = [(at, char) for at, char in enumerate(text) if not char.isspace()]
        for token_i, (at, char) in enumerate(visible):
            left, right = (
                (exact[at][1], exact[at][2])
                if exact is not None
                else (rect[0] + step * at, rect[0] + step * (at + 1))
            )
            chars.append(
                {
                    "norm": _bioparser_norm_char(char),
                    "char": char,
                    "token": token_index,
                    "token_i": token_i,
                    "token_n": len(visible),
                    "x0": left,
                    "x1": right,
                    "y0": rect[1],
                    "y1": rect[3],
                }
            )
    return chars


def _bioparser_expand_rect(
    rect: Sequence[float], x_fraction: float, y_fraction: float | None = None
) -> list[float]:
    if y_fraction is None:
        y_fraction = x_fraction
    width = float(rect[2]) - float(rect[0])
    height = float(rect[3]) - float(rect[1])
    return [
        float(rect[0]) - width * x_fraction,
        float(rect[1]) - height * y_fraction,
        float(rect[2]) + width * x_fraction,
        float(rect[3]) + height * y_fraction,
    ]


def _bioparser_axis_edges(
    extents: dict[int, tuple[float, float]], count: int, length: float
) -> list[float] | None:
    """``count + 1`` ascending edges along one axis, fitted to the ink of known lines.

    ``extents`` maps a row or column index to the ink interval of cells known to sit
    there. Edges between two known lines run through the middle of the gap. Lines with
    no known cell share the gap equally. Indices whose order disagrees with the grid are
    dropped. Too few known lines gives ``None``.
    """
    if count < 1 or length <= 0:
        return None
    centers = {index: (lo + hi) / 2 for index, (lo, hi) in extents.items() if 0 <= index < count}
    order = sorted(centers)
    best: dict[int, list[int]] = {}
    for index in order:
        chain = [index]
        for earlier in order:
            if earlier >= index:
                break
            if centers[earlier] < centers[index] and len(best[earlier]) + 1 > len(chain):
                chain = best[earlier] + [index]
        best[index] = chain
    chain = max(best.values(), key=len, default=[])
    if len(chain) < max(2, -(-count // 2)):
        return None
    edges = [0.0] * (count + 1)
    edges[count] = length
    first = chain[0]
    for k in range(1, first + 1):
        edges[k] = extents[first][0] * k / first
    for a, b in itertools.pairwise(chain):
        high, low = extents[a][1], extents[b][0]
        if high >= low:
            high = low = (centers[a] + centers[b]) / 2
        for k in range(a + 1, b + 1):
            edges[k] = high + (low - high) * (k - a - 0.5) / (b - a)
    last = chain[-1]
    for k in range(last + 1, count):
        edges[k] = extents[last][1] + (length - extents[last][1]) * (k - last - 1) / (
            count - last - 1
        )
    for k in range(1, count + 1):
        edges[k] = min(length, max(edges[k], edges[k - 1]))
    return edges


def _bioparser_snap_to_gutters(
    edges: list[float],
    extents: dict[int, tuple[float, float]],
    chars: Sequence[dict[str, Any]] | None,
) -> list[float]:
    """Move each inner column edge into the white gutter between two known columns.

    Edges come from the ink of the cells known in each column. A header that is centered
    over left-aligned text hides where the column really starts, and the midpoint then
    lands inside the next column's text. The OCR boxes show where no text is. For an edge
    between columns ``k - 1`` and ``k``, the search window runs from the right end of the
    known ink in ``k - 1`` to the left end of the known ink in ``k``. The widest stretch of
    that window that no OCR line covers becomes the edge. A line that covers the whole
    window, such as a spanning header, is ignored. With no gutter the edge stays. An edge
    beside a column with no known cell is left on the fitted split, because that column's
    own text fills the gap and the white sliver beside it is not the boundary.
    """
    if not chars or len(edges) < 3:
        return edges
    boxes: dict[int, list[float]] = {}
    for char in chars:
        box = boxes.setdefault(char["token"], [char["x0"], char["x1"]])
        box[0] = min(box[0], char["x0"])
        box[1] = max(box[1], char["x1"])
    snapped = list(edges)
    for k in range(1, len(edges) - 1):
        # Only an edge between two known columns. An unknown column's own text fills
        # the gap, and the widest white sliver beside it is not the column boundary.
        if k - 1 not in extents or k not in extents:
            continue
        low = extents[k - 1][1]
        high = extents[k][0]
        if high <= low:
            continue
        spans = sorted(
            (max(left, low), min(right, high))
            for left, right in boxes.values()
            if right > low and left < high and not (left <= low and right >= high)
        )
        # A header or two wider than its column may reach into an otherwise empty gap.
        # That is not a column's text, so the gap is not moved to either side of it.
        if len(spans) <= max(2, len(boxes) // 20):
            continue
        best: tuple[float, float] | None = None
        cursor = low
        for left, right in spans + [(high, high)]:
            if left - cursor > (best[1] - best[0] if best else 0.0):
                best = (cursor, left)
            cursor = max(cursor, right)
        if best is not None and best[1] - best[0] >= 1.0:
            snapped[k] = (best[0] + best[1]) / 2
    for k in range(1, len(snapped)):
        snapped[k] = max(snapped[k], snapped[k - 1])
    return snapped


def _bioparser_column_extents(
    meta: _VlmHtmlGridMeta,
    anchors: dict[tuple[int, int], list[float]],
) -> dict[int, tuple[float, float]]:
    """Horizontal ink of each column, from body cells when the column has any.

    A wrapped header is often wider than the numbers under it. It may widen its
    own column, but only up to the next column's body. It may not cover those
    numbers. A column with no body cell is measured from its header.
    """
    body: dict[int, tuple[float, float]] = {}
    header: dict[int, tuple[float, float]] = {}
    for (row, column), box in anchors.items():
        if meta.spans.get((row, column), (1, 1))[1] != 1:
            continue
        chosen = header if row == 0 else body
        lo, hi = chosen.get(column, (box[0], box[2]))
        chosen[column] = (min(lo, box[0]), max(hi, box[2]))
    extents = dict(body)
    for column, (hlo, hhi) in header.items():
        if column not in extents:
            extents[column] = (hlo, hhi)
            continue
        blo, bhi = extents[column]
        left_limit = max((body[other][1] for other in body if other < column), default=hlo)
        right_limit = min((body[other][0] for other in body if other > column), default=hhi)
        lo = min(blo, max(hlo, left_limit))
        hi = max(bhi, min(hhi, right_limit))
        if hi > lo:
            extents[column] = (lo, hi)
    return extents


def _bioparser_anchor_boxes(
    meta: _VlmCellTexts, chars: Sequence[dict[str, Any]], table_width: float = 0.0
) -> dict[tuple[int, int], list[float]]:
    """Ink boxes of cells whose text is unique in both the vision HTML and the OCR.

    With one candidate there is nothing to choose, so these boxes are reliable
    landmarks for fitting the row and column bands. A first pass reads the whole crop.
    A cell that wraps over several lines is never one run there, because the columns
    beside it sit between its lines. Once the columns are fitted, a second pass reads
    one column at a time and finds those cells too.
    """
    counts: dict[str, int] = {}
    for key in meta.order:
        text = _bioparser_norm_text(meta.texts.get(key, ""))
        counts[text] = counts.get(text, 0) + 1
    found: dict[tuple[int, int], list[float]] = {}
    for key in meta.order:
        text = _bioparser_norm_text(meta.texts.get(key, ""))
        if not text or counts[text] != 1:
            continue
        spans = _bioparser_find_spans(text, chars, fuzzy=False)
        if len(spans) == 1:
            found[key] = _bioparser_union(chars[spans[0][0] : spans[0][1]])

    columns = _bioparser_column_extents(meta, found)
    x_edges = _bioparser_axis_edges(columns, meta.ncols, table_width)
    if x_edges is None:
        return found
    x_edges = _bioparser_snap_to_gutters(x_edges, columns, chars)
    for key in meta.order:
        text = _bioparser_norm_text(meta.texts.get(key, ""))
        if key in found or not text or counts[text] != 1 or meta.spans.get(key, (1, 1))[1] != 1:
            continue
        low, high = x_edges[key[1]], x_edges[key[1] + 1]
        column_chars = [char for char in chars if low <= (char["x0"] + char["x1"]) / 2 <= high]
        spans = _bioparser_find_spans(text, column_chars, fuzzy=False)
        if len(spans) == 1:
            found[key] = _bioparser_union(column_chars[spans[0][0] : spans[0][1]])
    return found


def _bioparser_fitted_edges(
    meta: _VlmHtmlGridMeta,
    anchors: dict[tuple[int, int], list[float]],
    table_width: float,
    table_height: float,
    chars: Sequence[dict[str, Any]] | None = None,
) -> tuple[list[float], list[float], bool]:
    """Column and row edges in crop space, and whether either was fitted to anchors."""
    columns = _bioparser_column_extents(meta, anchors)
    rows: dict[int, tuple[float, float]] = {}
    for (row, column), box in anchors.items():
        if meta.spans.get((row, column), (1, 1))[0] != 1:
            continue
        lo, hi = rows.get(row, (box[1], box[3]))
        rows[row] = (min(lo, box[1]), max(hi, box[3]))
    x_edges = _bioparser_axis_edges(columns, meta.ncols, table_width)
    if x_edges is not None:
        x_edges = _bioparser_snap_to_gutters(x_edges, columns, chars)
    y_edges = _bioparser_axis_edges(rows, meta.nrows, table_height)
    fitted = x_edges is not None or y_edges is not None
    if x_edges is None:
        x_edges = [table_width * i / meta.ncols for i in range(meta.ncols + 1)]
    if y_edges is None:
        y_edges = [table_height * i / meta.nrows for i in range(meta.nrows + 1)]
    return x_edges, y_edges, fitted


def _bioparser_cell_bands(
    meta: _VlmHtmlGridMeta,
    table_width: float,
    table_height: float,
    anchors: dict[tuple[int, int], list[float]] | None = None,
    chars: Sequence[dict[str, Any]] | None = None,
) -> dict[tuple[int, int], tuple[list[float], str]]:
    """A crop-space search band per VLM anchor, and where it came from.

    The bands come from row and column edges fitted to the cells whose text is unique
    (``fit``), or from equal shares (``slot``) when too few of those were found.
    """
    slots = _vlm_equal_crop_slots(meta, table_width, table_height)
    fit: dict[tuple[int, int], list[float]] = {}
    if anchors and meta.nrows and meta.ncols and table_width > 0 and table_height > 0:
        x_edges, y_edges, fitted = _bioparser_fitted_edges(
            meta, anchors, table_width, table_height, chars
        )
        if fitted:
            for (row, column), (rowspan, colspan) in meta.spans.items():
                fit[(row, column)] = [
                    x_edges[column],
                    y_edges[row],
                    x_edges[min(column + colspan, meta.ncols)],
                    y_edges[min(row + rowspan, meta.nrows)],
                ]
    bands: dict[tuple[int, int], tuple[list[float], str]] = {}
    for key, slot in slots.items():
        if key in fit:
            bands[key] = (fit[key], "fit")
        else:
            bands[key] = (slot, "slot")
    return bands


def _bioparser_union(chars: Sequence[dict[str, Any]]) -> list[float]:
    return [
        min(char["x0"] for char in chars),
        min(char["y0"] for char in chars),
        max(char["x1"] for char in chars),
        max(char["y1"] for char in chars),
    ]


def _bioparser_span_distance(members: Sequence[dict[str, Any]], x: float, y: float) -> float:
    box = _bioparser_union(members)
    return abs((box[0] + box[2]) / 2 - x) + abs((box[1] + box[3]) / 2 - y)


# A fuzzy match may skip one misread character. It still has to cover almost the
# whole cell, in one place. Digits borrowed from other cells do not add up.
_FUZZY_GAP = 1
_FUZZY_MIN = 0.9
# The vision model sometimes puts a letter on the wrong side of a column line, so
# "Country S" and "tart frequency" read "Country" and "Start frequency" on the crop.
# A long cell may therefore lose up to this many characters at an end, and may start
# or stop that far inside an OCR token. A short value never may.
_SPILL_SLACK = 2
_SPILL_MIN_LENGTH = 8


def _bioparser_covers_tokens(
    pool: Sequence[dict[str, Any]], start: int, end: int, slack: int = 0
) -> bool:
    """Whether the range starts and ends on OCR-token boundaries.

    A short value must not be cut out of the middle of a longer one. ``slack`` lets a
    long cell stop that many characters short of a token boundary.
    """
    if start < 0 or end > len(pool) or start >= end:
        return False
    first, last = pool[start], pool[end - 1]
    token_n = last.get("token_n")
    first_i, last_i = first.get("token_i"), last.get("token_i")
    return (
        isinstance(first_i, int)
        and isinstance(last_i, int)
        and isinstance(token_n, int)
        and first_i <= slack
        and token_n - 1 - last_i <= slack
    )


def _bioparser_one_gap(target: str, stream: str) -> bool:
    """True when the strings are the same apart from one character.

    The difference may be a substitution, one missing character, or one extra
    character. It may sit at either end. A second difference fails.
    """
    if abs(len(target) - len(stream)) > 1:
        return False
    if target == stream:
        return True
    blocks = [
        block
        for block in SequenceMatcher(None, target, stream, autojunk=False).get_matching_blocks()
        if block.size
    ]
    if not blocks or blocks[0].a > 1 or blocks[0].b > 1:
        return False
    gaps = 1 if blocks[0].a or blocks[0].b else 0
    end_a = blocks[0].a + blocks[0].size
    end_b = blocks[0].b + blocks[0].size
    for block in blocks[1:]:
        gap_a = block.a - end_a
        gap_b = block.b - end_b
        if gap_a < 0 or gap_b < 0 or gap_a > 1 or gap_b > 1:
            return False
        if gap_a or gap_b:
            gaps += 1
        end_a = block.a + block.size
        end_b = block.b + block.size
    tail_a = len(target) - end_a
    tail_b = len(stream) - end_b
    if tail_a > 1 or tail_b > 1:
        return False
    if tail_a or tail_b:
        gaps += 1
    return gaps == 1


def _bioparser_single_token_hole(
    chars: Sequence[dict[str, Any]],
    token_center: dict[int, tuple[float, float]],
    used: set[int],
    rect: Sequence[float],
    targets: Sequence[str],
) -> list[tuple[int, dict[str, Any]]] | None:
    """The one unused OCR token inside a fitted cell, when it is one character off.

    The rectangle already belongs to this cell, and every other token in it was
    used by a cell that matched. The leftover token may then differ by one
    character even when the cell is too short for the nine-tenths rule.
    """
    inside: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    for index, char in enumerate(chars):
        center = token_center[char["token"]]
        if rect[0] <= center[0] <= rect[2] and rect[1] <= center[1] <= rect[3]:
            inside.setdefault(char["token"], []).append((index, char))
    if len(inside) != 1:
        return None
    chosen = next(iter(inside.values()))
    if any(index in used for index, _ in chosen):
        return None
    stream = "".join(char["norm"] for _, char in chosen)
    if len(stream) < 3:
        return None
    for target in targets:
        if len(target) >= 3 and _bioparser_one_gap(target, stream):
            return chosen
    return None


def _bioparser_find_spans(
    target: str, pool: Sequence[dict[str, Any]], *, fuzzy: bool
) -> list[tuple[int, int]]:
    """Index ranges of ``pool`` that read as ``target``.

    An exact match returns one range per occurrence. A fuzzy match returns a range
    only when one local stretch covers at least nine tenths of the cell. Each range
    runs from the start of an OCR token to the end of one.
    """
    stream = "".join(char["norm"] for char in pool)
    found: list[tuple[int, int]] = []
    at = stream.find(target)
    while at >= 0 and len(found) < 64:
        found.append((at, at + len(target)))
        at = stream.find(target, at + 1)
    if not found and fuzzy and len(target) >= 3 and stream:
        blocks = [
            block
            for block in SequenceMatcher(None, target, stream, autojunk=False).get_matching_blocks()
            if block.size
        ]
        index = 0
        while index < len(blocks):
            start = blocks[index].b
            end = blocks[index].b + blocks[index].size
            covered = blocks[index].size
            while index + 1 < len(blocks) and blocks[index + 1].b - end <= _FUZZY_GAP:
                index += 1
                end = blocks[index].b + blocks[index].size
                covered += blocks[index].size
            missing = len(target) - covered
            if covered / len(target) >= _FUZZY_MIN or (
                len(target) >= _SPILL_MIN_LENGTH and missing <= _SPILL_SLACK
            ):
                found.append((start, end))
            index += 1
    slack = _SPILL_SLACK if len(target) >= _SPILL_MIN_LENGTH else 0
    return [span for span in found if _bioparser_covers_tokens(pool, span[0], span[1], slack)]


def _bioparser_align_columns(
    meta: _VlmCellTexts,
    chars: Sequence[dict[str, Any]],
    bands: dict[tuple[int, int], tuple[list[float], str]],
    token_center: dict[int, tuple[float, float]],
    used: set[int],
    done: set[tuple[int, int]],
    missing: Sequence[tuple[int, int]],
) -> dict[tuple[int, int], list[tuple[int, dict[str, Any]]]]:
    """Place cells by lining up a column's cell texts with the column's OCR text.

    A table whose values mostly repeat has few unique cells to fit rows from, so a band
    can sit on the wrong row. The cells of one column read from top to bottom in the same
    order as that column's OCR lines. A diff of the two strings keeps that order and lets
    a repeated value take its own turn, and a cell with no ink in the OCR only leaves a
    gap. A cell takes the diff's range for it only when that range covers nine tenths of
    the cell in one local stretch of whole OCR tokens, and none of it is used yet.
    """
    found: dict[tuple[int, int], list[tuple[int, dict[str, Any]]]] = {}
    columns = sorted({key[1] for key in missing if meta.spans.get(key, (1, 1))[1] == 1})
    for column in columns:
        cells = sorted(
            key for key in meta.order if key[1] == column and meta.spans.get(key, (1, 1))[1] == 1
        )
        edges = [bands[key][0] for key in cells if key in bands]
        if not edges:
            continue
        low = min(edge[0] for edge in edges)
        high = max(edge[2] for edge in edges)
        stream_chars = [
            (index, char)
            for index, char in enumerate(chars)
            if low <= token_center[char["token"]][0] <= high
        ]
        stream = "".join(char["norm"] for _, char in stream_chars)
        target = ""
        starts: dict[tuple[int, int], tuple[int, int]] = {}
        for key in cells:
            text = _bioparser_norm_text(meta.texts.get(key, ""))
            starts[key] = (len(target), len(target) + len(text))
            target += text
        if not target or not stream:
            continue
        mapped: dict[int, int] = {}
        for block in SequenceMatcher(None, target, stream, autojunk=False).get_matching_blocks():
            for offset in range(block.size):
                mapped[block.a + offset] = block.b + offset
        pool = [char for _, char in stream_chars]
        for key in missing:
            if key not in starts or key in found:
                continue
            begin, end = starts[key]
            if end - begin < 1:
                continue
            hits = [mapped[at] for at in range(begin, end) if at in mapped]
            if not hits or len(hits) / (end - begin) < _FUZZY_MIN:
                continue
            first, last = hits[0], hits[-1] + 1
            if last - first > (end - begin) + _FUZZY_GAP + _SPILL_SLACK:
                continue
            slack = _SPILL_SLACK if end - begin >= _SPILL_MIN_LENGTH else 0
            if not _bioparser_covers_tokens(pool, first, last, slack):
                continue
            chosen = stream_chars[first:last]
            if any(index in used for index, _ in chosen):
                continue
            found[key] = chosen
    # One character belongs to one cell. A tie goes to the cell that comes first.
    taken: set[int] = set()
    for key in sorted(found):
        indices = {index for index, _ in found[key]}
        if indices & taken:
            del found[key]
        else:
            taken |= indices
    return found


def _bioparser_match_vlm_cells(table_task: Any) -> list[dict[str, object]]:
    """Glyph lines for vision-model cells, found by reading each cell's text off the crop.

    The vision HTML is the text. The OCR characters of the crop are the ink. For every
    anchor, in document order, the characters whose centers fall in its search band are
    searched for the cell's text. Exact text wins. A fallback may differ by one
    character when it still covers nine tenths of the cell. A text that is unique in
    the whole table may sit outside its band. Characters are used
    once, so repeated values take the next free place. A cell with no match gets nothing.
    The cell's box is the union of its lines. Row and column bands are fitted to the
    cells whose text is unique, and only place the search.
    """
    if not isinstance(table_task, dict):
        return []
    try:
        angle = int(table_task.get("angle") or 0) % 360
    except (TypeError, ValueError):
        return []
    origin = table_task.get("table_bbox")
    page_size = table_task.get("page_size")
    vlm_html = table_task.get("vlm_html")
    if angle != 0 or not isinstance(vlm_html, str) or not vlm_html.strip():
        return []
    if not isinstance(origin, (list, tuple)) or len(origin) != 4:
        return []
    if not isinstance(page_size, (list, tuple)) or len(page_size) != 2:
        return []
    try:
        table_width = float(origin[2]) - float(origin[0])
        table_height = float(origin[3]) - float(origin[1])
    except (TypeError, ValueError):
        return []
    parser = _VlmCellTexts()
    parser.feed(vlm_html)
    parser.close()
    chars = _bioparser_ocr_chars(
        table_task.get("ocr_result"), table_task.get("bioparser_token_chars")
    )
    if not chars or not parser.order:
        return []
    anchors = _bioparser_anchor_boxes(parser, chars, table_width)
    bands = _bioparser_cell_bands(parser, table_width, table_height, anchors, chars)
    text_counts: dict[str, int] = {}
    for other in parser.order:
        norm = _bioparser_norm_text(parser.texts.get(other, ""))
        text_counts[norm] = text_counts.get(norm, 0) + 1
    grouped: dict[int, list[dict[str, Any]]] = {}
    for char in chars:
        grouped.setdefault(char["token"], []).append(char)
    token_center = {
        token: (
            sum((item["x0"] + item["x1"]) / 2 for item in items) / len(items),
            sum((item["y0"] + item["y1"]) / 2 for item in items) / len(items),
        )
        for token, items in grouped.items()
    }
    used: set[int] = set()
    saved: list[dict[str, object]] = []
    done: set[tuple[int, int]] = set()

    def emit(key: tuple[int, int], chosen: list[tuple[int, dict[str, Any]]]) -> None:
        members = [char for _, char in chosen]
        unit = _bioparser_crop_box(_bioparser_union(members), origin, page_size)
        if unit is None:
            return
        lines: list[dict[str, object]] = []
        current: list[dict[str, Any]] = []
        for char in [*members, None]:
            if current and (char is None or char["token"] != current[0]["token"]):
                top = _bioparser_crop_box(
                    [0, current[0]["y0"], 0, current[0]["y1"]], origin, page_size
                )
                glyphs = []
                for item in current:
                    edges = _bioparser_crop_box(
                        [item["x0"], item["y0"], item["x1"], item["y1"]], origin, page_size
                    )
                    if edges is not None:
                        glyphs.append({"t": item["char"], "x0": edges[0], "x1": edges[2]})
                if top is not None and glyphs:
                    lines.append({"y0": top[1], "y1": top[3], "glyphs": glyphs})
                current = []
            if char is not None:
                current.append(char)
        if not lines:
            return
        used.update(index for index, _ in chosen)
        done.add(key)
        saved.append({"row": key[0], "col": key[1], "bbox": unit, "lines": lines})

    # Without fitted rows an equal slot says little about the row, so the order of the
    # column decides first.
    unfitted = [
        key
        for key in parser.order
        if parser.texts.get(key) and key in bands and bands[key][1] != "fit"
    ]
    if unfitted:
        for key, aligned in _bioparser_align_columns(
            parser, chars, bands, token_center, used, done, unfitted
        ).items():
            emit(key, aligned)

    for key in parser.order:
        if key in done:
            continue
        targets = _bioparser_targets(parser.texts.get(key, ""))
        target = targets[0] if targets else ""
        band = bands.get(key)
        if not target or band is None:
            continue
        rect, source = band
        # The first pass is the band. The second reaches a little into the next
        # column and further up and down, still exact. Fuzzy is only that same
        # pass, for one misread character.
        pool: list[tuple[int, dict[str, Any]]] = []
        spans: list[tuple[int, int]] = []
        passes = (
            ((0.05, 0.05, False), (0.25, 0.5, False), (0.25, 0.5, True))
            if source == "fit"
            else ((0.0, 0.0, False), (0.25, 0.5, False), (0.25, 0.5, True))
        )
        for x_grow, y_grow, fuzzy in passes:
            wide = _bioparser_expand_rect(rect, x_grow, y_grow)
            pool = [
                (index, char)
                for index, char in enumerate(chars)
                if index not in used
                and wide[0] <= token_center[char["token"]][0] <= wide[2]
                and wide[1] <= token_center[char["token"]][1] <= wide[3]
            ]
            # Marks are not a misread, so the plain text is exact. Fuzzy stays on the
            # written text, for one wrong character.
            sought = [targets[0]] if fuzzy else targets
            for sought_target in sought:
                spans = _bioparser_find_spans(
                    sought_target, [char for _, char in pool], fuzzy=fuzzy
                )
                if spans:
                    break
            if spans:
                break
        chosen: list[tuple[int, dict[str, Any]]] = []
        if spans:
            center_x = (rect[0] + rect[2]) / 2
            center_y = (rect[1] + rect[3]) / 2

            def span_distance(
                span: tuple[int, int],
                pool: list[tuple[int, dict[str, Any]]] = pool,
                center_x: float = center_x,
                center_y: float = center_y,
            ) -> float:
                return _bioparser_span_distance(
                    [char for _, char in pool[span[0] : span[1]]], center_x, center_y
                )

            best = min(spans, key=span_distance)
            chosen = pool[best[0] : best[1]]
        elif text_counts.get(target) == 1 and rect[2] > rect[0]:
            # A text that is unique in the table may sit on any row, but it stays in
            # its own column. Only that column's words are read, top to bottom, so a
            # wrapped header is not split by the columns beside it.
            margin = 0.1 * (rect[2] - rect[0])
            column = [
                (index, char)
                for index, char in enumerate(chars)
                if index not in used
                and rect[0] - margin <= token_center[char["token"]][0] <= rect[2] + margin
            ]
            found: list[tuple[int, int]] = []
            for sought_target in targets:
                found = _bioparser_find_spans(
                    sought_target, [char for _, char in column], fuzzy=False
                )
                if found:
                    break
            if found:
                center_x = (rect[0] + rect[2]) / 2
                center_y = (rect[1] + rect[3]) / 2

                def column_distance(
                    span: tuple[int, int],
                    column: list[tuple[int, dict[str, Any]]] = column,
                    center_x: float = center_x,
                    center_y: float = center_y,
                ) -> float:
                    return _bioparser_span_distance(
                        [char for _, char in column[span[0] : span[1]]], center_x, center_y
                    )

                best = min(found, key=column_distance)
                chosen = column[best[0] : best[1]]
        if not chosen and not spans:
            rest = [(index, char) for index, char in enumerate(chars) if index not in used]
            everywhere: list[tuple[int, int]] = []
            for sought_target in targets:
                everywhere = _bioparser_find_spans(
                    sought_target, [char for _, char in rest], fuzzy=False
                )
                if everywhere:
                    break
            if len(everywhere) == 1:
                chosen = rest[everywhere[0][0] : everywhere[0][1]]
        if chosen:
            emit(key, chosen)

    # Cells the bands could not place, usually repeated values in a table with few
    # unique cells, are read off a diff of each column against its cell texts.
    missing = [key for key in parser.order if key not in done and parser.texts.get(key)]
    if missing:
        for key, aligned in _bioparser_align_columns(
            parser, chars, bands, token_center, used, done, missing
        ).items():
            emit(key, aligned)

    # A fitted cell that is still empty, with one unused OCR token in its rectangle.
    # The token may be one character off the plain cell text.
    for key in parser.order:
        if key in done:
            continue
        band = bands.get(key)
        text = parser.texts.get(key, "")
        if band is None or band[1] != "fit" or not text:
            continue
        picked = _bioparser_single_token_hole(
            chars, token_center, used, band[0], _bioparser_targets(text)
        )
        if picked:
            emit(key, picked)
    return saved
