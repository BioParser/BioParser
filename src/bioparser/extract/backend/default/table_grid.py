"""Expanded table-grid view and shared taxon/number helpers over a ParserArtifact."""

from __future__ import annotations

import itertools
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

LOGGER = logging.getLogger(__name__)
# Hard cap on expanded grid cells so malformed table spans cannot OOM the worker.
MAX_GRID_CELLS = 50_000

from bioparser.extract.backend.default.voting import NEW_NAME, SUPPORT_COLUMNS, numbers_in
from bioparser.parser.models import (
    BlockRole,
    ContentBlock,
    ParserArtifact,
    TableContent,
    TextContent,
)

CELL_CODES: Mapping[str, Mapping[str, str]] = {
    "sex": {
        "f": "Female",
        "m": "Male",
        "♀": "Female",
        "♂": "Male",
        "♀♀": "Female",
        "♂♂": "Male",
        "fem.": "Female",
    },
    "lifeStage": {
        "ad.": "Adult",
        "ad": "Adult",
        "juv.": "Juvenile",
        "juv": "Juvenile",
        "subad.": "Subadult",
    },
}
STATISTIC_WORDS = frozenset(
    {
        "mean",
        "x",
        "average",
        "sd",
        "se",
        "sem",
        "std",
        "range",
        "min",
        "max",
        "minimum",
        "maximum",
        "n",
        "cv",
        "median",
        "standard",
        "deviation",
        "error",
        "of",
        "the",
    }
)
UNIT_WORDS = frozenset(
    {"mm", "cm", "m", "km", "g", "kg", "mg", "ml", "l", "hz", "khz", "ms", "s", "sec", "min"}
)
QUALIFIER_WORDS = frozenset(
    {
        "male",
        "males",
        "female",
        "females",
        "mixed",
        "both",
        "sexes combined",
        "unknown",
        "adult",
        "adults",
        "juvenile",
        "juveniles",
        "subadult",
        "subadults",
    }
)
NOT_EPITHETS = frozenset(
    {
        "and",
        "or",
        "from",
        "in",
        "of",
        "at",
        "to",
        "with",
        "sp",
        "spp",
        "nov",
        "var",
        "sensu",
        "type",
        "holotype",
        "paratype",
        "paratypes",
        "specimen",
        "specimens",
        "population",
        "group",
        "complex",
    }
    | QUALIFIER_WORDS
)

_LABEL_UNIT = re.compile(r"[\(\[]\s*(?:mm|cm|m|mg|g|kg|ml|Hz|kHz|ms|s|%|°C)\s*[\)\]]\s*$")
_FOOTNOTE_CHARS = "*†‡§¶#"
_VALUE_MARKS = re.compile(r"[†‡§¶*#]+")
_FOOTNOTE_MARK = re.compile(r"\^(?!(?:st|nd|rd|th)(?:\b|$))\S*", re.IGNORECASE)
_ORDINAL_SUFFIXES = frozenset({"st", "nd", "rd", "th"})
_LATEX_PM = re.compile(r"\\pm\b")
_LATEX_CMD = re.compile(r"\\[a-zA-Z]+")
_LATEX_REST = re.compile(r"\\[,;!]|[${}]")
_RANGE_WORD = re.compile(r"(?<=\d)\s*\bto\b\s*(?=\d)")
_DIGIT = re.compile(r"\d")
_NON_NUMBER_CHAR = re.compile(r"[^\d\s.,;:±()\[\]–—−\-~～/<>=%+*]")
_SUBGENUS = re.compile(r"\([A-Z][a-z]+\)")
_NAME_WORD = re.compile(r"[a-z][a-z.\-]*")
_OPEN_SP = re.compile(r"spp?\.?", re.IGNORECASE)
_DESIGNATION = re.compile(r"(?:\d+[A-Za-z]?|[A-Z]|[a-z]\d+)\.?")
_SP_NUMBER = re.compile(r"spp?\d+[A-Za-z]?", re.IGNORECASE)
_NUMBER_TOKEN = re.compile(r"\d+(?:[.,]\d+)*")
SCRIPT_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉", "01234567890123456789")


@dataclass(frozen=True, slots=True)
class GridCell:
    """One slot of an expanded table grid, pointing back to its canonical TableCell anchor."""

    anchor_row: int
    anchor_col: int
    text: str


@dataclass(slots=True)
class TableGrid:
    """Expanded grid representation of one ParserArtifact TableContent block."""

    block_id: str
    page_number: int
    grid: list[list[GridCell]]
    caption: str = ""
    caption_block_id: str | None = None
    footnotes: list[tuple[str, str]] = field(default_factory=list)
    continues: str | None = None
    inherited_headers: list[tuple[str, list[GridCell]]] = field(default_factory=list)
    _row_has_value: tuple[bool, ...] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _first_value_row_cache: int | None = field(default=None, init=False, repr=False, compare=False)
    _cell_lines_cache: dict[tuple[int, int], tuple[tuple[str, ...], tuple[str, ...]]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    @property
    def n_rows(self) -> int:
        return len(self.grid)

    @property
    def n_cols(self) -> int:
        return len(self.grid[0]) if self.grid else 0

    def text_at(self, row: int, col: int) -> str:
        return self.grid[row][col].text if 0 <= row < self.n_rows and 0 <= col < self.n_cols else ""

    def anchor_at(self, row: int, col: int) -> tuple[int, int]:
        cell = self.grid[row][col]
        return cell.anchor_row, cell.anchor_col

    def invalidate_cache(self) -> None:
        """Clear cached value-row and cell-line lookups after mutating grid or headers."""
        self._row_has_value = None
        self._first_value_row_cache = None
        self._cell_lines_cache.clear()

    def unique_cells(self) -> list[GridCell]:
        seen: set[tuple[int, int]] = set()
        out: list[GridCell] = []
        for row in self.grid:
            for cell in row:
                key = (cell.anchor_row, cell.anchor_col)
                if key not in seen and cell.anchor_row >= 0:
                    seen.add(key)
                    out.append(cell)
        return out


@dataclass(slots=True)
class LinkedItem:
    """One b4v6 record paired with its table or sentence evidence in a ParserArtifact."""

    record: dict[str, str]
    block_id: str
    table_id: str | None = None
    cells: tuple[tuple[int, int], ...] = ()
    sentence: str = ""
    sentence_start: int = 0
    sentence_end: int = 0


def _build_grid(block: ContentBlock, page_number: int) -> TableGrid | None:
    if not isinstance(block.content, TableContent) or not block.content.cells:
        return None
    if any(c.row < 0 or c.column < 0 for c in block.content.cells):
        LOGGER.warning("skipping table grid with negative cell coordinates")
        return None
    n_rows = max(c.row + max(c.rowspan, 1) for c in block.content.cells)
    n_cols = max(c.column + max(c.colspan, 1) for c in block.content.cells)
    if n_rows * n_cols > MAX_GRID_CELLS:
        LOGGER.warning(
            "skipping oversized table grid",
            extra={"n_rows": n_rows, "n_cols": n_cols, "max_cells": MAX_GRID_CELLS},
        )
        return None
    empty = GridCell(-1, -1, "")
    grid: list[list[GridCell]] = [[empty for _ in range(n_cols)] for _ in range(n_rows)]
    seen_anchors: set[tuple[int, int]] = set()
    for cell in block.content.cells:
        anchor = (cell.row, cell.column)
        if anchor in seen_anchors:
            continue
        seen_anchors.add(anchor)
        ref = GridCell(cell.row, cell.column, cell.text)
        for dr in range(max(cell.rowspan, 1)):
            for dc in range(max(cell.colspan, 1)):
                r, c = cell.row + dr, cell.column + dc
                if 0 <= r < n_rows and 0 <= c < n_cols:
                    grid[r][c] = ref
    return TableGrid(
        block_id=block.block_id,
        page_number=page_number,
        grid=grid,
        continues=block.continuation_of,
    )


_NON_TABLE_CAPTION = re.compile(
    r"^\s*(?:fig(?:ure|\.)?|plate|chart|map|appendix\s+fig(?:ure|\.)?)\b",
    re.IGNORECASE,
)


def _is_table_caption(block: ContentBlock) -> bool:
    if block.role != BlockRole.CAPTION or not isinstance(block.content, TextContent):
        return False
    return _NON_TABLE_CAPTION.match(block.content.text.strip()) is None


def build_table_grids(artifact: ParserArtifact) -> dict[str, TableGrid]:
    """Build expanded TableGrid views with nearby captions and footnotes for every table block."""
    grids: dict[str, TableGrid] = {}
    for page in artifact.pages:
        blocks = page.blocks
        for idx, block in enumerate(blocks):
            table = _build_grid(block, page.page_number)
            if table is None:
                continue
            if idx > 0 and _is_table_caption(blocks[idx - 1]):
                prev = blocks[idx - 1]
                if isinstance(prev.content, TextContent):
                    table.caption = prev.content.text
                    table.caption_block_id = prev.block_id
            elif (
                table.continues is None
                and idx + 1 < len(blocks)
                and _is_table_caption(blocks[idx + 1])
            ):
                nxt = blocks[idx + 1]
                if isinstance(nxt.content, TextContent):
                    table.caption = nxt.content.text
                    table.caption_block_id = nxt.block_id
            cursor = idx + 1
            while cursor < len(blocks) and (
                blocks[cursor].role == BlockRole.FOOTNOTE or _is_table_caption(blocks[cursor])
            ):
                blk = blocks[cursor]
                if blk.block_id != table.caption_block_id and isinstance(blk.content, TextContent):
                    table.footnotes.append((blk.block_id, blk.content.text))
                cursor += 1
            grids[table.block_id] = table
    for table in grids.values():
        if table.continues is None or first_value_row(table) > 0:
            continue
        parent_id: str | None = table.continues
        visited: set[str] = {table.block_id}
        while parent_id is not None and parent_id not in visited:
            visited.add(parent_id)
            parent = grids.get(parent_id)
            if parent is None:
                break
            parent_top = first_value_row(parent)
            if parent_top > 0 and parent.n_cols == table.n_cols:
                table.inherited_headers = [
                    (parent.block_id, parent.grid[r]) for r in range(parent_top)
                ]
                break
            parent_id = parent.continues
    return grids


def is_value_cell(text: str) -> bool:
    """True when a table cell holds numeric measurement values rather than a text label."""
    cleaned = _VALUE_MARKS.sub("", _FOOTNOTE_MARK.sub("", text))
    cleaned = _LATEX_CMD.sub("", _LATEX_PM.sub("±", cleaned))
    cleaned = _LATEX_REST.sub("", cleaned)
    cleaned = _RANGE_WORD.sub("-", cleaned).strip()
    return bool(cleaned and _DIGIT.search(cleaned) and not _NON_NUMBER_CHAR.search(cleaned))


def strip_unit_suffix(label: str) -> str:
    return _LABEL_UNIT.sub("", label.strip()).strip()


def _strip_footnote_suffix(text: str) -> str:
    """Strip trailing footnote markers (``*``, ``†``, ``^a``) in linear time."""
    cleaned = text.rstrip()
    while cleaned:
        if cleaned[-1] in _FOOTNOTE_CHARS:
            cleaned = cleaned.rstrip(_FOOTNOTE_CHARS).rstrip()
            continue
        sep = cleaned.rfind("^")
        if (
            sep >= 0
            and sep + 1 < len(cleaned)
            and not any(ch.isspace() for ch in cleaned[sep + 1 :])
        ):
            suffix = cleaned[sep + 1 :]
            if sep > 0 and cleaned[sep - 1].isdigit() and suffix.casefold() in _ORDINAL_SUFFIXES:
                break
            cleaned = cleaned[:sep].rstrip()
            continue
        break
    return cleaned


def clean_label(label: str) -> str:
    """Strip surrounding math delimiters, unit suffixes, and trailing footnote marks."""
    cleaned = label.strip()
    if len(cleaned) >= 2 and cleaned.startswith("$") and cleaned.endswith("$"):
        cleaned = cleaned[1:-1].strip()
    cleaned = strip_unit_suffix(cleaned)
    cleaned = _strip_footnote_suffix(cleaned)
    return strip_unit_suffix(cleaned)


def qualifies_values(label: str) -> bool:
    folded = label.casefold()
    if folded in QUALIFIER_WORDS or any(folded in codes for codes in CELL_CODES.values()):
        return True
    tokens = re.findall(r"[^\W\d_]+", folded.replace(".", ""))
    return bool(tokens) and all(t in UNIT_WORDS or t in STATISTIC_WORDS for t in tokens)


def _line_labels(texts: Iterable[str]) -> list[str]:
    labels: list[str] = []
    for text in texts:
        if is_value_cell(text):
            if not labels and text.strip().isdigit():
                continue
            break
        cleaned = clean_label(text)
        if cleaned and cleaned not in labels:
            labels.append(cleaned)
    return labels


def _row_has_value_flags(table: TableGrid) -> tuple[bool, ...]:
    cached = table._row_has_value
    if cached is not None and len(cached) == len(table.grid):
        return cached
    flags = tuple(any(is_value_cell(c.text) for c in row) for row in table.grid)
    table._row_has_value = flags
    table._first_value_row_cache = next((r for r, has in enumerate(flags) if has), len(flags))
    table._cell_lines_cache.clear()
    return flags


def first_value_row(table: TableGrid) -> int:
    _row_has_value_flags(table)
    cached = table._first_value_row_cache
    return cached if cached is not None else table.n_rows


def cell_lines(table: TableGrid, row: int, col: int) -> tuple[list[str], list[str]]:
    """Return (column_labels, row_labels) describing a value cell."""
    flags = _row_has_value_flags(table)
    key = (row, col)
    cached = table._cell_lines_cache.get(key)
    if cached is not None:
        return list(cached[0]), list(cached[1])
    top = table._first_value_row_cache if table._first_value_row_cache is not None else len(flags)
    inherited = [h_row[col].text for _, h_row in table.inherited_headers if col < len(h_row)]
    header = [*inherited, *(table.text_at(r, col) for r in range(min(top, row)))]
    section: list[str] = []
    for r in range(row - 1, top - 1, -1):
        if flags[r]:
            break
        section.append(table.text_at(r, col))
    col_labels = _line_labels([*header, *reversed(section)])
    row_labels = _line_labels(table.text_at(row, c) for c in range(col))
    table._cell_lines_cache[key] = (tuple(col_labels), tuple(row_labels))
    return col_labels, row_labels


def row_numbers(record: Mapping[str, str]) -> set[str]:
    numbers: set[str] = set()
    for col in SUPPORT_COLUMNS:
        val = record.get(col, "")
        numbers |= numbers_in(val)
        for tok in _NUMBER_TOKEN.findall(val):
            if "." in tok and len(tok) <= 30:
                numbers |= numbers_in(tok, min_value=0)
    return numbers


def value_cells(
    record: Mapping[str, str], table: TableGrid, cells: Sequence[tuple[int, int]]
) -> list[tuple[int, int]]:
    wanted = row_numbers(record)
    found = [(r, c) for r, c in cells if numbers_in(table.text_at(r, c), min_value=0) & wanted]
    return found or list(cells[:1])


def name_words(name: str) -> list[str]:
    words = NEW_NAME.sub("", " ".join(name.split())).split()
    out = words[:1]
    for word in words[1:]:
        if _SUBGENUS.fullmatch(word):
            continue
        if _SP_NUMBER.fullmatch(word) or (
            _OPEN_SP.fullmatch(out[-1]) and _DESIGNATION.fullmatch(word)
        ):
            out.append(word)
            continue
        if not _NAME_WORD.fullmatch(word):
            break
        out.append(word)
    return out


def genus_prefix_pattern(genus: str) -> str:
    """Match only genuine 1..3 letter prefixes of ``genus`` (e.g. M/My/Myo for Myotis)."""
    prefixes = [re.escape(genus[:k]) for k in range(min(3, len(genus)), 0, -1)]
    return f"(?:{'|'.join(prefixes)})"


def name_pattern(name: str, *, subspecies: bool = False) -> re.Pattern[str] | None:
    words = name_words(name)
    if not words:
        return None
    genus, epithets = words[0], words[1:]
    if re.fullmatch(r"[A-Z][a-z]?\.", genus):
        dotted = rf"{re.escape(genus[:-1])}[a-z]*\."
        plain = rf"{re.escape(genus[:-1])}[a-z]+"
    elif re.fullmatch(r"[A-Z][a-z]+", genus):
        prefix = genus_prefix_pattern(genus)
        dotted = rf"{prefix}\."
        plain = rf"(?:{re.escape(genus)}|{prefix})"
    else:
        return None
    if not epithets:
        return re.compile(rf"(?<!\w){re.escape(genus)}(?!\w)")
    genus_sep = rf"(?:{dotted}\s*|{plain}\s+)"
    mid = rf"(?:{_SUBGENUS.pattern}\s+)?(?:(?:cf|aff)\.\s*)?"
    tail = re.escape(epithets[0])
    for prev, word in itertools.pairwise(epithets):
        tail += (r"\s*" if prev.endswith(".") else r"\s+") + re.escape(word)
    extra = ""
    if subspecies and len(epithets) == 1:
        stop = "|".join(sorted(NOT_EPITHETS))
        extra = rf"(?:\s+(?!(?:{stop})\b)[a-z]{{3,}}(?=\s*(?:$|[(\[^*†‡§,;:])))?"
    return re.compile(rf"(?<!\w){genus_sep}{mid}{tail}{extra}(?!\w)")
