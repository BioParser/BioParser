"""Index ParserArtifact tables and sentences and link b4v6 records to their evidence."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from bioparser.extract.backend.default.table_grid import (
    LinkedItem,
    TableGrid,
    build_table_grids,
    first_value_row,
    name_words,
    row_numbers,
)
from bioparser.extract.backend.default.voting import numbers_in
from bioparser.parser.models import BlockRole, ParserArtifact, TextContent

_SKIP_ROLES = frozenset({BlockRole.HEADER, BlockRole.FOOTER, BlockRole.REFERENCE})
_SENTENCE_SPLIT = re.compile(r"(?<=[.;!?])\s+(?=[A-Z(\[])|\n+")
_WORD = re.compile(r"[a-z]+")
_COLUMN_WINDOW = 6

# (block_id, raw_text, base_offset, row_or_none, col_or_none)
TextSource = tuple[str, str, int, int | None, int | None]


@dataclass(frozen=True, slots=True)
class SentenceSpan:
    block_id: str
    order: int
    start: int
    end: int
    text: str
    words: frozenset[str]
    paragraph_words: frozenset[str]


@dataclass(slots=True)
class TableMeta:
    grid: TableGrid
    order: int
    col_words: list[frozenset[str]]
    row_words: list[frozenset[str]]
    table_words: frozenset[str]
    cell_numbers: dict[tuple[int, int], set[str]]


@dataclass(slots=True)
class ArtifactIndex:
    """Indexed table cells and text sentences of one ParserArtifact."""

    grids: dict[str, TableGrid]
    tables: dict[str, TableMeta]
    cells_of: dict[str, list[tuple[str, int, int]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    sentences: list[SentenceSpan] = field(default_factory=list)
    sentences_of: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    text_sources: list[TextSource] = field(default_factory=list)
    table_sources: list[TextSource] = field(default_factory=list)
    full_text: str = ""
    all_words: set[str] = field(default_factory=set)


def _words(text: str) -> frozenset[str]:
    return frozenset(_WORD.findall(text.casefold()))


def _iter_sentence_spans(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    pos = 0
    for match in _SENTENCE_SPLIT.finditer(text):
        seg = text[pos : match.start()]
        stripped = seg.strip()
        if stripped:
            lo = pos + seg.index(stripped)
            spans.append((lo, lo + len(stripped), stripped))
        pos = match.end()
    tail = text[pos:]
    stripped = tail.strip()
    if stripped:
        lo = pos + tail.index(stripped)
        spans.append((lo, lo + len(stripped), stripped))
    return spans


def index_artifact(artifact: ParserArtifact) -> ArtifactIndex:
    """Index table cells and text sentences of a ParserArtifact for evidence linking."""
    grids = build_table_grids(artifact)
    tables: dict[str, TableMeta] = {}
    index = ArtifactIndex(grids=grids, tables=tables)
    full_parts: list[str] = []
    block_order = 0

    for page in artifact.pages:
        for block in page.blocks:
            if block.role in _SKIP_ROLES:
                continue
            block_order += 1
            if isinstance(block.content, TextContent):
                raw = block.content.text
                if not raw.strip():
                    continue
                full_parts.append(raw)
                index.text_sources.append((block.block_id, raw, 0, None, None))
                p_words = _words(raw)
                index.all_words |= p_words
                for start, end, sent in _iter_sentence_spans(raw):
                    sent_idx = len(index.sentences)
                    index.sentences.append(
                        SentenceSpan(
                            block.block_id, block_order, start, end, sent, _words(sent), p_words
                        )
                    )
                    for num in numbers_in(sent, min_value=0):
                        index.sentences_of[num].append(sent_idx)
            elif block.block_id in grids:
                grid = grids[block.block_id]
                top = first_value_row(grid)
                col_words = [
                    _words(
                        " ".join(
                            [
                                *(
                                    h_row[c].text
                                    for _, h_row in grid.inherited_headers
                                    if c < len(h_row)
                                ),
                                *(grid.text_at(r, c) for r in range(top)),
                            ]
                        )
                    )
                    for c in range(grid.n_cols)
                ]
                row_words = [_words(" ".join(c.text for c in row)) for row in grid.grid]
                unique_cells = grid.unique_cells()
                cell_texts = [c.text for c in unique_cells]
                inherited_texts = [
                    hc.text for _, h_row in grid.inherited_headers for hc in h_row if hc.text
                ]
                all_t_text = " ".join(
                    [
                        grid.caption,
                        *(t for _, t in grid.footnotes),
                        *inherited_texts,
                        *cell_texts,
                    ]
                )
                full_parts.append(all_t_text)
                t_words = _words(all_t_text)
                index.all_words |= t_words
                cell_nums: dict[tuple[int, int], set[str]] = {}
                for cell in unique_cells:
                    if cell.text.strip():
                        index.table_sources.append(
                            (grid.block_id, cell.text, 0, cell.anchor_row, cell.anchor_col)
                        )
                    nums = numbers_in(cell.text, min_value=0)
                    if nums:
                        cell_nums[(cell.anchor_row, cell.anchor_col)] = nums
                        for num in nums:
                            index.cells_of[num].append(
                                (grid.block_id, cell.anchor_row, cell.anchor_col)
                            )
                tables[grid.block_id] = TableMeta(
                    grid=grid,
                    order=block_order,
                    col_words=col_words,
                    row_words=row_words,
                    table_words=t_words,
                    cell_numbers=cell_nums,
                )
    index.full_text = "\n\n".join(full_parts)
    return index


def _taxon_key_word(record: Mapping[str, str]) -> str:
    words = name_words(record.get("scientificName", "") or record.get("verbatimScientificName", ""))
    lower = [w.casefold() for w in words[1:] if w.islower()]
    return lower[-1] if lower else (words[0].casefold() if words else "")


def _trait_words(record: Mapping[str, str]) -> set[str]:
    return set(re.findall(r"[a-z]{2,}", record.get("verbatimTraitName", "").casefold()))


def link_record(record: Mapping[str, str], index: ArtifactIndex) -> LinkedItem | None:
    """Find the highest-scoring table cells or text sentence supporting a record."""
    wanted = row_numbers(record)
    if not wanted:
        for col in ("verbatimTraitValue", "measurementValue_min", "measurementValue_max"):
            wanted |= numbers_in(record.get(col, ""), min_value=0)
    if not wanted:
        return None
    taxon_w = _taxon_key_word(record)
    trait_w = _trait_words(record)
    best_rank: tuple[int, int, int, int, int, int] | None = None
    best_item: LinkedItem | None = None

    by_table_row: dict[tuple[str, int], set[tuple[int, int]]] = defaultdict(set)
    by_table_col: dict[tuple[str, int], set[tuple[int, int]]] = defaultdict(set)
    for num in sorted(wanted):
        for tid, r, c in index.cells_of.get(num, ()):
            by_table_row[(tid, r)].add((r, c))
            by_table_col[(tid, c)].add((r, c))

    def consider_table(tid: str, cells: Sequence[tuple[int, int]]) -> None:
        nonlocal best_rank, best_item
        meta = index.tables[tid]
        matched: set[str] = set()
        line_w: set[str] = set()
        for r, c in cells:
            matched |= meta.cell_numbers.get((r, c), set()) & wanted
            if r < len(meta.row_words):
                line_w |= meta.row_words[r]
            if c < len(meta.col_words):
                line_w |= meta.col_words[c]
        if not matched:
            return
        taxon_lvl = (
            3
            if taxon_w and taxon_w in line_w
            else 2
            if taxon_w and taxon_w in meta.table_words
            else 1
            if taxon_w and taxon_w in index.all_words
            else 0
        )
        rank = (
            taxon_lvl,
            int(matched == wanted),
            int(bool(trait_w & line_w)),
            len(matched),
            -len(cells),
            -meta.order,
        )
        if best_rank is None or rank > best_rank:
            best_rank = rank
            best_item = LinkedItem(
                record=dict(record),
                block_id=tid,
                table_id=tid,
                cells=tuple(sorted(cells)),
            )

    for (tid, _row), cells in sorted(by_table_row.items()):
        ordered = sorted(cells)
        consider_table(tid, ordered)
        if len(ordered) > 1:
            for cell in ordered:
                consider_table(tid, [cell])
    for (tid, _col), cells in sorted(by_table_col.items()):
        ordered = sorted(cells)
        if len(ordered) > 1 and ordered[-1][0] - ordered[0][0] <= _COLUMN_WINDOW:
            consider_table(tid, ordered)

    cand_sents: set[int] = set()
    for num in wanted:
        cand_sents.update(index.sentences_of.get(num, ()))
    for s_idx in sorted(cand_sents):
        span = index.sentences[s_idx]
        matched = numbers_in(span.text, min_value=0) & wanted
        if not matched:
            continue
        taxon_lvl = (
            3
            if taxon_w and taxon_w in span.words
            else 2
            if taxon_w and taxon_w in span.paragraph_words
            else 1
            if taxon_w and taxon_w in index.all_words
            else 0
        )
        rank = (
            taxon_lvl,
            int(matched == wanted),
            int(bool(trait_w & span.words)),
            len(matched),
            -1,
            -span.order,
        )
        if best_rank is None or rank > best_rank:
            best_rank = rank
            best_item = LinkedItem(
                record=dict(record),
                block_id=span.block_id,
                sentence=span.text,
                sentence_start=span.start,
                sentence_end=span.end,
            )
    return best_item


def link_records(records: Sequence[Mapping[str, str]], index: ArtifactIndex) -> list[LinkedItem]:
    """Link all records that have supporting evidence in the artifact."""
    return [item for rec in records if (item := link_record(rec, index)) is not None]
