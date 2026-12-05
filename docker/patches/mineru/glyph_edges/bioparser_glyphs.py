"""Runtime half of the MinerU glyph-edge patch.

``apply_patches.py`` installs this file into site-packages and inserts one-line
calls to it in MinerU and DocVortex. Everything with logic lives here, so it is plain
typed Python that the normal tests import. Hook entry points go through
``patchkit.guard.isolated``, so a bug here cannot break the parse.

The data flow, in the order the pinned packages run:

1. Native PDF text. ``keep_span_glyphs`` copies each character box onto the span
   before MinerU deletes ``chars``. ``char_edges`` does the same on a DocVortex line.
2. OCR. ``recognition`` is a tuple of ``(text, score)`` with the column count and
   the per-character centers on ``columns``. Callers that unpack the pair never see
   them. ``column_centers`` turns the columns into per-character centers, and
   ``ocr_chars`` places them along the detection box.
3. Tagged PDF text. ``tagged_lines`` groups tagged characters into visual lines.
4. Lines per block. ``line_glyphs`` and ``output_lines`` put glyph edges next to each
   line box. Those edges live on the private ``_lines`` field, so public ``lines``
   stay the bbox-only list DocVortex uses for paragraph merging and caption
   retyping. ``start_capture``, ``note_flat``,
   ``note_finished_page``, ``remap_open_page`` and ``set_page_idx`` record those
   lines while a page is built. ``attach_lines`` stores the result as
   ``extensions.bioparser_lines``. Another patch can register a block extra and a
   document extension. It does not edit this file.

``extensions.bioparser_lines`` is version 1. ``pages`` is a list of ``{"page_idx", "blocks"}``.
A block is ``{"index", "lines"}`` and a line is ``{"y0", "y1", "glyphs"}``. A glyph is
``{"t", "x0", "x1"}``. A formula span has ``"t": ""``, its own ``y0`` and ``y1``, and
optional ``"latex"``. Coordinates are fractions of the page. When a patch function
fails during the parse, ``errors`` is how many times that happened.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from itertools import pairwise
from typing import Any, Self

from patchkit.guard import clear_errors, empty, isolated, nothing, take_errors

Box = tuple[float, float, float, float]
Glyph = dict[str, object]

# A box in, the same box normalized to the page out. None drops the glyph.
Normalizer = Callable[[Sequence[float]], Sequence[float] | None]


# -- character boxes ---------------------------------------------------------------------


def char_box(char: object) -> tuple[str, Box] | None:
    """The text and raw box of one MinerU character, or None when either is unusable."""
    if not isinstance(char, dict):
        return None
    text = char.get("char")
    if not isinstance(text, str) or text == "":
        return None
    try:
        raw = tuple(float(value) for value in char.get("bbox"))  # type: ignore[union-attr]
    except (TypeError, ValueError):
        return None
    if len(raw) != 4:
        return None
    return text, (raw[0], raw[1], raw[2], raw[3])


@isolated(nothing)
def keep_span_glyphs(span: Any) -> None:
    """Copy the character boxes off a MinerU span before ``chars`` is deleted."""
    metadata = span.metadata
    chars = metadata.get("chars") if isinstance(metadata, dict) else None
    if not isinstance(chars, list):
        return
    glyphs: list[Glyph] = []
    for char in chars:
        parsed = char_box(char)
        if parsed is not None:
            glyphs.append({"char": parsed[0], "bbox": list(parsed[1])})
    if glyphs:
        metadata["bioparser_glyphs"] = glyphs


@isolated(nothing)
def attach_rebuilt_span_chars(spans: object, chars: object, assignments: object) -> None:
    """Put character boxes on spans whose text Rust already rebuilt.

    The public text stays that rebuilt string. A missing or short assignment
    adds nothing, so the Python matcher never runs for these spans.
    """
    if (
        not isinstance(spans, list)
        or not isinstance(chars, list)
        or not isinstance(assignments, list)
    ):
        return
    if len(assignments) != len(chars):
        return
    for char, span_index in zip(chars, assignments, strict=True):
        if not isinstance(span_index, int) or isinstance(span_index, bool):
            continue
        if not 0 <= span_index < len(spans):
            continue
        metadata = getattr(spans[span_index], "metadata", None)
        if not isinstance(metadata, dict):
            continue
        stored = metadata.get("chars")
        if isinstance(stored, list):
            stored.append(char)


@isolated(empty)
def char_edges(chars: object, to_unit: Normalizer) -> list[Glyph]:
    """Horizontal edges of a DocVortex line's characters. The next step clears ``chars``."""
    glyphs: list[Glyph] = []
    for char in chars or []:  # type: ignore[attr-defined]
        parsed = char_box(char)
        if parsed is None:
            continue
        box = to_unit(parsed[1])
        if box is not None:
            glyphs.append({"t": parsed[0], "x0": box[0], "x1": box[2]})
    return glyphs


@isolated(empty)
def line_glyphs(spans: Sequence[Any], to_unit: Normalizer, equation_type: object) -> list[Glyph]:
    """The glyphs of one MinerU line.

    A span with saved characters contributes their edges. An inline formula with none
    contributes its own box and LaTeX. Any other span contributes nothing.
    """
    glyphs: list[Glyph] = []
    for span in spans:
        saved = span.metadata.get("bioparser_glyphs") if isinstance(span.metadata, dict) else None
        if isinstance(saved, list) and saved:
            for char in saved:
                parsed = char_box(char)
                box = None if parsed is None else to_unit(parsed[1])
                if parsed is not None and box is not None:
                    glyphs.append({"t": parsed[0], "x0": box[0], "x1": box[2]})
            continue
        if span.type != equation_type:
            continue
        box = to_unit(span.bbox)
        if box is None:
            continue
        glyph: Glyph = {"t": "", "x0": box[0], "x1": box[2], "y0": box[1], "y1": box[3]}
        latex = str(span.content or "").strip()
        if latex.startswith("\\(") and latex.endswith("\\)"):
            latex = latex[2:-2].strip()
        if latex:
            glyph["latex"] = latex
        glyphs.append(glyph)
    return glyphs


def _unit_bbox_from_points(
    bbox: Sequence[float], page_size: tuple[float, float]
) -> list[float] | None:
    if len(bbox) != 4:
        return None
    width, height = page_size
    if width <= 0 or height <= 0:
        return None
    try:
        x0, y0, x1, y1 = (float(value) for value in bbox)
    except (TypeError, ValueError):
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return [x0 / width, y0 / height, x1 / width, y1 / height]


@isolated(nothing)
def ensure_member_glyphs(members: object, page_size: tuple[float, float]) -> None:
    """Give each native ``_text_lines`` member glyph edges before ``output_lines`` pairs them."""
    if not isinstance(members, list):
        return

    def to_unit(box: object) -> Sequence[float] | None:
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            return None
        return _unit_bbox_from_points(box, page_size)

    for member in members:
        existing = getattr(member, "bioparser_glyphs", None)
        if isinstance(existing, list) and existing:
            continue
        edges = char_edges(getattr(member, "chars", None), to_unit)
        if edges:
            member.bioparser_glyphs = edges


def line_items_from_text_members(
    members: list[Any],
    page_size: tuple[float, float],
    angle: int,
) -> list[dict[str, Any]]:
    """Line boxes for blocks (e.g. ``page_footnote``) that keep ``_text_lines`` but no ``_local_line_bboxes``."""
    del (
        angle
    )  # Footnote lines are axis-aligned today; rotation follows block angle later if needed.
    items: list[dict[str, Any]] = []
    for member in members:
        bbox = getattr(member, "bbox", None) or getattr(member, "ink_bbox", None)
        if bbox is None:
            continue
        unit = _unit_bbox_from_points(bbox, page_size)
        if unit is not None:
            items.append({"bbox": unit})
    return items


def output_lines(items: list[dict[str, Any]], members: object) -> list[dict[str, Any]]:
    """Line boxes, each with the glyphs frozen on its source line.

    The caller passes copies. This writes ``glyphs`` onto those dicts, so it must
    not be given the public ``lines`` DocVortex still reads.
    """
    if not isinstance(members, list) or len(members) != len(items):
        return items  # No safe pairing, so no line gets another line's glyphs.
    for item, member in zip(items, members, strict=True):
        glyphs = getattr(member, "bioparser_glyphs", None)
        item["glyphs"] = glyphs if isinstance(glyphs, list) else []
    return items


@isolated(empty)
def private_glyph_lines(
    public_lines: object,
    members: object,
    page_size: tuple[float, float],
    angle: int,
) -> list[dict[str, Any]]:
    """Glyph lines for ``_lines``.

    Public ``lines`` stay the bbox-only list MinerU and DocVortex already wrote.
    A block that never had public lines, such as a page footnote, still gets
    boxes from its text members.
    """
    items: list[dict[str, Any]] = []
    if isinstance(public_lines, list) and public_lines:
        for line in public_lines:
            if not isinstance(line, dict):
                return []
            bbox = line.get("bbox")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                return []
            items.append({"bbox": list(bbox)})
    elif isinstance(members, list) and members:
        items = line_items_from_text_members(members, page_size, angle)
    if not items:
        return []
    paired = output_lines(items, members)
    if not any(isinstance(line.get("glyphs"), list) and line["glyphs"] for line in paired):
        return []
    return paired


# -- OCR ---------------------------------------------------------------------------------


@isolated(nothing)
def sidecar_glyphs(
    raw_chars: object, to_page_box: Callable[[object], Sequence[float] | None]
) -> list[Glyph] | None:
    """Character boxes the OCR step passed along, in page units. One bad box drops them all."""
    if not isinstance(raw_chars, list) or not raw_chars:
        return None
    glyphs: list[Glyph] = []
    for char in raw_chars:
        if not isinstance(char, dict):
            return None
        page_box = to_page_box(char.get("bbox"))
        text = char.get("char")
        if page_box is None or not isinstance(text, str) or text == "":
            return None
        glyphs.append({"char": text, "bbox": list(page_box)})
    return glyphs or None


# MinerU's recognizer defaults. The canvas is at least this wide, even for a short crop.
_REC_IMAGE_SHAPE = (3, 48, 320)
_REC_MIN_WIDTH = 16
_REC_MAX_WIDTH = 2560


def _unscaled_column_count(column_count: object, *_args: object, **_kwargs: object) -> float:
    """The count the recognizer already had, when scaling itself fails."""
    if isinstance(column_count, bool) or not isinstance(column_count, (int, float)):
        return 0.0
    return float(column_count)


class Recognition(tuple[Any, Any]):
    """Recognizer output that unpacks as ``(text, score)``.

    ``columns`` is ``[column_count, centers]``. A caller that only unpacks the pair
    keeps the text and the score MinerU already used.
    """

    columns: list[object] | None

    def __new__(cls, text: object, score: object, columns: list[object] | None = None) -> Self:
        result = super().__new__(cls, (text, score))
        result.columns = columns
        return result

    def __reduce__(self) -> tuple[type[Self], tuple[object, object, list[object] | None]]:
        # copy and pickle rebuild a tuple with one argument. That misses ``score``
        # and drops ``columns``. Hand back the three this class was built with.
        return (self.__class__, (self[0], self[1], self.columns))


def _plain_pair(text: object, score: object, _columns: object = None) -> tuple[object, object]:
    return (text, score)


@isolated(_plain_pair)
def recognition(text: object, score: object, columns: list[object] | None = None) -> Recognition:
    """The recognizer result, with character columns attached when MinerU measured any."""
    return Recognition(text, score, columns)


def _same_item(item: object, _score: object) -> object:
    return item


@isolated(_same_item)
def replace_score(item: object, score: float) -> tuple[Any, Any]:
    """The same result with a new score. Columns stay on it."""
    if not isinstance(item, tuple) or len(item) < 1:
        return (item, score)
    columns = getattr(item, "columns", None)
    if isinstance(columns, list):
        return Recognition(item[0], score, columns)
    return (item[0], score)


@isolated(nothing)
def scale_recognition_columns(
    item: object,
    wh_ratio: float,
    max_wh_ratio: float,
    image_shape: Sequence[float] | None = None,
    min_width: int | None = None,
    max_width: int | None = None,
) -> None:
    """Remove the recognizer's right padding from a result that carries columns."""
    columns = getattr(item, "columns", None)
    if not isinstance(columns, list) or not columns:
        return
    columns[0] = scaled_column_count(
        float(columns[0]), wh_ratio, max_wh_ratio, image_shape, min_width, max_width
    )


@isolated(_unscaled_column_count)
def scaled_column_count(
    column_count: float,
    wh_ratio: float,
    max_wh_ratio: float,
    image_shape: Sequence[float] | None = None,
    min_width: int | None = None,
    max_width: int | None = None,
) -> float:
    """Column count of one crop, once the recognizer's right padding is removed.

    A batch is padded out to one canvas. The canvas is the widest crop, and at least
    the model's width. The characters sit on the left of that canvas. Dividing by the
    full width piles a short line on the left and gives the last character the rest.
    """
    shape = _REC_IMAGE_SHAPE if image_shape is None else image_shape
    height = float(shape[1])
    model_width = float(shape[2])
    low = _REC_MIN_WIDTH if min_width is None else int(min_width)
    high = _REC_MAX_WIDTH if max_width is None else int(max_width)
    count = float(column_count)
    if height <= 0 or max_wh_ratio <= 0 or count <= 0 or high <= 0:
        return count
    ratio = max(float(max_wh_ratio), model_width / height)
    canvas = max(min(int(height * ratio), high), low)
    content = min(canvas, max(math.ceil(height * float(wh_ratio)), low))
    if canvas <= 0:
        return count
    return count * content / canvas


@isolated(empty)
def column_centers(token_ids: Sequence[Any], kept: Sequence[int]) -> list[float]:
    """Center column of each kept character in a CTC id row.

    ``kept`` indexes the first column of every character. Columns that repeat the same
    id belong to the same character, so the center is the middle of that run.
    """
    column_count = len(token_ids)
    centers: list[float] = []
    for index in kept:
        token = token_ids[index]
        end = int(index) + 1
        while end < column_count and token_ids[end] == token:
            end += 1
        centers.append((int(index) + end - 1) / 2)
    return centers


@isolated(nothing)
def ocr_chars(
    text: str,
    info: object,
    bbox: object,
    rotate_ratio: float = 1.5,
) -> list[Glyph] | None:
    """Place each recognized character along a horizontal detection box.

    ``info`` is the column count after padding is removed, then one column center
    per character. That count can stop short of the last center, which used to pile
    the tail on the right edge and drop the line. The last center then sets the
    right edge. A vertical crop is left alone: its columns run down the page.
    """
    if text == "":
        return None
    if not isinstance(info, (list, tuple)) or len(info) != 2:
        return None
    raw_columns = info[1]
    if not isinstance(raw_columns, (list, tuple)):
        return None
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        column_count = float(info[0])
        columns = [float(value) for value in raw_columns]
        x0, y0, x1, y1 = (float(value) for value in bbox)
    except (TypeError, ValueError):
        return None
    width = x1 - x0
    height = y1 - y0
    if len(columns) != len(text) or width <= 0 or height <= 0 or height / width >= rotate_ratio:
        return None
    column_count = max(column_count, max(columns))
    if column_count <= 0:
        return None
    centers = [min(max(column / column_count, 0.0), 1.0) for column in columns]
    # Each character owns the span halfway to its neighbors.
    bounds = [0.0, *((a + b) / 2 for a, b in pairwise(centers)), 1.0]
    chars: list[Glyph] = []
    for char, left, right in zip(text, bounds[:-1], bounds[1:], strict=True):
        if right <= left:
            return None
        chars.append({"char": char, "bbox": [x0 + left * width, y0, x0 + right * width, y1]})
    return chars


# -- tagged PDF text ---------------------------------------------------------------------

# A character joins the current line when its box overlaps the line vertically by this
# share of the smaller height.
_SAME_LINE_OVERLAP = 0.4


def _visible_boxes(chars: object) -> list[tuple[str, Box]]:
    """Visible, single-line, non-empty characters with a real box, in tree order."""
    if not isinstance(chars, list):
        return []
    found: list[tuple[str, Box]] = []
    for char in chars:
        if not isinstance(char, dict) or char.get("text_is_visible") is False:
            continue
        text = char.get("char")
        if not isinstance(text, str):
            continue
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if text == "" or text == "\x00" or "\n" in text:
            continue
        parsed = char_box({"char": text, "bbox": char.get("bbox")})
        if parsed is None:
            continue
        box = parsed[1]
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        found.append((text, box))
    return found


def _group_visual_lines(boxes: list[tuple[str, Box]]) -> list[list[tuple[str, Box]]]:
    """Split characters into runs that share a row. The next run starts its own line."""
    groups: list[list[tuple[str, Box]]] = []
    bounds: list[list[float]] = []
    for text, box in boxes:
        top, bottom = box[1], box[3]
        if bounds:
            line_top, line_bottom = bounds[-1]
            overlap = min(bottom, line_bottom) - max(top, line_top)
            limit = min(bottom - top, line_bottom - line_top)
            if limit > 0 and overlap >= _SAME_LINE_OVERLAP * limit:
                groups[-1].append((text, box))
                bounds[-1] = [min(line_top, top), max(line_bottom, bottom)]
                continue
        groups.append([(text, box)])
        bounds.append([top, bottom])
    return groups


@isolated(empty)
def tagged_lines(chars: object, page_size: object) -> list[dict[str, object]]:
    """One normalized line per visual run, with each character's own horizontal edges.

    Characters stay in the order the structure tree produced. A paragraph is not one
    tall box, because the next run starts its own line.
    """
    try:
        width = float(page_size[0])  # type: ignore[index]
        height = float(page_size[1])  # type: ignore[index]
    except (TypeError, ValueError, IndexError):
        return []
    if width <= 0 or height <= 0:
        return []

    def unit(value: float, size: float) -> float:
        return min(max(value / size, 0.0), 1.0)

    lines: list[dict[str, object]] = []
    for group in _group_visual_lines(_visible_boxes(chars)):
        glyphs: list[Glyph] = []
        boxes: list[Box] = []
        for text, raw in group:
            box = (
                unit(raw[0], width),
                unit(raw[1], height),
                unit(raw[2], width),
                unit(raw[3], height),
            )
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            glyphs.append({"t": text, "x0": box[0], "x1": box[2]})
            boxes.append(box)
        if glyphs:
            lines.append(
                {
                    "bbox": [
                        min(box[0] for box in boxes),
                        min(box[1] for box in boxes),
                        max(box[2] for box in boxes),
                        max(box[3] for box in boxes),
                    ],
                    "glyphs": glyphs,
                }
            )
    return lines


# -- capture while a page is a flat list -------------------------------------------------

_captured: ContextVar[dict[str, Any] | None] = ContextVar("bioparser_lines", default=None)
_native_page: ContextVar[int | None] = ContextVar("bioparser_native_page", default=None)
# Another patch adds fields to a captured block, or an extension on the finished document.
BlockExtra = Callable[[dict[str, Any]], dict[str, object] | None]
DocumentExtra = Callable[[Any, Any], dict[str, object] | None]
_block_extras: list[BlockExtra] = []
_document_extensions: list[DocumentExtra] = []
# Measured native lines live on the captured document. The sync parse runs analysis
# and DocVortex in one thread, so the note and the lookup see the same document.
# The async high and xhigh path does not note native lines.


def _bbox_key(bbox: object) -> tuple[float, float, float, float] | None:
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        return tuple(round(float(value), 4) for value in bbox)  # type: ignore[return-value]
    except (TypeError, ValueError):
        return None


@isolated(nothing)
def set_native_page(page_index: int | None) -> None:
    """The native page whose measured lines ``_glyph_blocks`` may look up by bbox."""
    _native_page.set(page_index)


def _document() -> dict[str, Any]:
    """The capture for this parse. Native lines can arrive before DocVortex opens it."""
    captured = _captured.get()
    if isinstance(captured, dict):
        return captured
    captured = {"version": 1, "pages": []}
    _captured.set(captured)
    return captured


def _pending_native() -> dict[
    int, dict[tuple[float, float, float, float], list[dict[str, object]]]
]:
    document = _document()
    pending = document.get("_pending_native")
    if isinstance(pending, dict):
        return pending
    pending = {}
    document["_pending_native"] = pending
    return pending


@isolated(nothing)
def note_native_page_blocks(page_index: int, blocks: list[dict[str, Any]]) -> None:
    """Remember measured ``lines`` from native output while the block still carries them."""
    stored: dict[tuple[float, float, float, float], list[dict[str, object]]] = {}
    for block in blocks:
        lines = block.get("lines")
        if not isinstance(lines, list) or not any(
            isinstance(line, dict) and line.get("glyphs") for line in lines
        ):
            continue
        key = _bbox_key(block.get("bbox"))
        if key is not None:
            stored[key] = lines
    if stored:
        _pending_native()[page_index] = stored


def _pending_lines_for_block(block: dict[str, Any]) -> list[dict[str, object]] | None:
    page_index = _native_page.get()
    captured = _captured.get()
    if page_index is None or not isinstance(captured, dict):
        return None
    pending = captured.get("_pending_native")
    if not isinstance(pending, dict):
        return None
    key = _bbox_key(block.get("bbox"))
    if key is None:
        return None
    lines = pending.get(page_index, {}).get(key)
    return lines if isinstance(lines, list) else None


def _published_lines(captured: dict[str, Any]) -> dict[str, Any]:
    """The extension a caller stores. Native lookup state stays off it."""
    return {key: value for key, value in captured.items() if key != "_pending_native"}


@isolated(nothing)
def start_capture() -> None:
    """Begin a document. Called when DocVortex starts to build its pages."""
    current = _captured.get()
    pending = current.get("_pending_native") if isinstance(current, dict) else None
    fresh: dict[str, Any] = {"version": 1, "pages": []}
    if isinstance(pending, dict) and pending:
        fresh["_pending_native"] = pending
    _captured.set(fresh)


def _flatten_block_tree(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every block in a page result, including nested visual children in ``content``."""
    found: list[dict[str, Any]] = []

    def walk(items: list[dict[str, Any]]) -> None:
        for block in items:
            if not isinstance(block, dict):
                continue
            found.append(block)
            nested = block.get("blocks")
            if isinstance(nested, list):
                walk(nested)
            content = block.get("content")
            if isinstance(content, list):
                walk(content)

    walk(blocks)
    return found


def _captured_glyph_count(block: object) -> int:
    if not isinstance(block, dict):
        return 0
    lines = block.get("_lines") or block.get("lines")
    if not isinstance(lines, list):
        return 0
    total = 0
    for line in lines:
        if isinstance(line, dict) and isinstance(line.get("glyphs"), list):
            total += len(line["glyphs"])
    return total


def _merge_blocks(into: list[dict[str, object]], found: list[dict[str, object]]) -> None:
    """``found`` wins on index collision so later snapshots replace earlier ones."""
    positions = {
        block["index"]: position
        for position, block in enumerate(into)
        if isinstance(block, dict)
        and isinstance(block.get("index"), int)
        and not isinstance(block.get("index"), bool)
    }
    for block in found:
        index = block.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            continue
        position = positions.get(index)
        if position is None:
            positions[index] = len(into)
            into.append(block)
            continue
        existing = into[position]
        if _captured_glyph_count(block) < _captured_glyph_count(existing):
            continue
        into[position] = block


def register_block_extra(contributor: BlockExtra) -> None:
    """Remember a function that adds fields to one captured block. Once per function."""
    if contributor not in _block_extras:
        _block_extras.append(contributor)


def register_document_extension(contributor: DocumentExtra) -> None:
    """Remember a function that adds an extension when the lines are stored. Once per function."""
    if contributor not in _document_extensions:
        _document_extensions.append(contributor)


@isolated(nothing)
def _invoke_block_extra(contributor: BlockExtra, block: dict[str, Any]) -> dict[str, object] | None:
    added = contributor(block)
    if isinstance(added, dict) and added:
        return added
    return None


@isolated(nothing)
def _apply_document_extension(middle_json: Any, contributor: DocumentExtra, captured: Any) -> None:
    extra = contributor(captured, middle_json)
    if not isinstance(extra, dict) or not extra:
        return
    middle_json.extensions = {**middle_json.extensions, **extra}


def _glyph_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, object]]:
    """Blocks of a flat page that have glyph lines, keyed by the index each one just got."""
    found: list[dict[str, object]] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        index = block.get("index")
        # Tagged text keeps its measured lines apart from the public one-box line.
        lines = block.get("_lines") or block.get("lines") or _pending_lines_for_block(block)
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
        extras: dict[str, object] = {}
        for contributor in tuple(_block_extras):
            added = _invoke_block_extra(contributor, block)
            if isinstance(added, dict):
                extras.update(added)
        if not kept and not extras:
            continue
        item: dict[str, object] = {"index": index}
        if kept:
            item["lines"] = kept
        item.update(extras)
        found.append(item)
    return found


def _open_page() -> dict[str, Any] | None:
    """The page that has blocks but no ``page_idx`` yet, if any."""
    captured = _captured.get()
    if not isinstance(captured, dict):
        return None
    pages = captured.setdefault("pages", [])
    if pages and pages[-1].get("page_idx") is None:
        return pages[-1]  # type: ignore[no-any-return]
    return None


@isolated(nothing)
def note_flat(blocks: list[dict[str, Any]]) -> None:
    """Record glyph lines while the page is still a flat list."""
    found = _glyph_blocks(blocks)
    captured = _captured.get()
    if not found or not isinstance(captured, dict):
        return
    open_page = _open_page()
    if open_page is None:
        captured.setdefault("pages", []).append({"page_idx": None, "blocks": found})
        return
    on_page = open_page.setdefault("blocks", [])
    if isinstance(on_page, list):
        _merge_blocks(on_page, found)


@isolated(nothing)
def note_finished_page(blocks: list[dict[str, Any]]) -> None:
    """Capture final page blocks, including visual children that only keep ``_lines``."""
    note_flat(_flatten_block_tree(blocks))


@isolated(nothing)
def remap_open_page(positions: list[int]) -> None:
    """Tagged pages renumber the flat list after the snapshot. Follow that renumber."""
    open_page = _open_page()
    if open_page is None:
        return
    for block in open_page.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        index = block.get("index")
        if type(index) is int and 0 <= index < len(positions):
            block["index"] = positions[index]


@isolated(nothing)
def set_page_idx(page_idx: int) -> None:
    """Name the open page. DocVortex knows the page number only after the blocks."""
    open_page = _open_page()
    if open_page is not None:
        open_page["page_idx"] = page_idx


def _same_document(middle_json: Any, *_args: object, **_kwargs: object) -> Any:
    return middle_json


@isolated(_same_document)
def attach_lines(middle_json: Any) -> Any:
    """Store the captured lines on the finished document and return it."""
    try:
        captured = _captured.get()
        if isinstance(captured, dict) and captured.get("pages"):
            # Cell geometry rides in this capture. Extensions lift it out before the
            # lines are copied, so a later copy of bioparser_lines cannot keep it.
            for contributor in tuple(_document_extensions):
                _apply_document_extension(middle_json, contributor, captured)
            published = _published_lines(captured)
            errors = take_errors()
            if errors:
                published["errors"] = errors
            middle_json.extensions = {**middle_json.extensions, "bioparser_lines": published}
        else:
            # No captured pages, so there is no cell payload to publish either.
            errors = take_errors()
            if errors:
                # No lines, but a patch failed. The count is the only sign in the output.
                middle_json.extensions = {
                    **middle_json.extensions,
                    "bioparser_lines": {"version": 1, "pages": [], "errors": errors},
                }
        return middle_json
    finally:
        # Nothing from this document may reach the next one, even when storing fails.
        clear_errors()
        _captured.set(None)
        _native_page.set(None)
