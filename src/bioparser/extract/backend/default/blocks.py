"""Convert a ParserArtifact into cleaned Markdown + HTML table blocks for b4v6."""

from __future__ import annotations

import html
import itertools
import re
import string
import unicodedata
from collections.abc import Sequence
from html.parser import HTMLParser

from bioparser.parser.models import (
    BlockRole,
    ParserArtifact,
    TableCell,
    TableContent,
    TextContent,
)
from bioparser.parser_names import MINERU_PARSER_NAME

DEFAULT_BLOCK_CHARS = 24_000
HEAD_CHARS = 1_500
DOC_CONTEXT_CHARS = 1_200
TABLE_WEIGHT = 2
_HEADING_BREAK = 0.6
_MINERU_MATH_COLLAPSE_VERSION = 8

_SKIP_ROLES = frozenset({BlockRole.HEADER, BlockRole.FOOTER, BlockRole.REFERENCE})
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_ZERO_WIDTH = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
# Neutralize ChatML/Qwen special control token delimiters (<|...|>) and prompt/model
# wrapper tags (<article>, <context>, <think>, <tool_call>) in untrusted PDF text.
_PROMPT_WRAPPER_TAG = re.compile(
    r"<(/?(?:article|context|think|tool_call)(?:\s[^>]*)?)>",
    re.IGNORECASE,
)
_IMAGE = re.compile(r"!\[([^\[\]]*)\]\([^()]*\)")
_BLANK_RUNS = re.compile(r"\n{3,}")
_MATH = re.compile(r"\$([^$\n]+)\$")
_MATH_DIGIT_SPACE = re.compile(r"(?<=\d) +(?=[\d.])|(?<=\.) +(?=\d)")
_SPACED_DOT = re.compile(r" +\. +")
_HEADING = re.compile(r"#{1,6}[ \t]+(.+)")
_NUMBERING = re.compile(r"^(?:\d+(?:\.\d+)*\.?|[IVXLC]+\.)\s+")
_BACK_MATTER = re.compile(
    r"(?:references?(?: cited)?|literature(?: cited)?|cited literature|works cited|bibliography"
    r"|refer[eê]ncias?(?: bibliogr[aá]ficas)?|literatura citada|bibliograf[ií]a"
    r"|acknowledge?ments?|agradecimientos|agradecimentos"
    r"|funding(?: information)?|conflicts? of interests?|competing interests?"
    r"|declarations? of (?:competing )?interests?|authors?[’']? contributions?|participation of authors"
    r"|credit authorship contribution statement|ethics(?: statement)?|ethical approval"
    r"|data availability(?: statement)?|data accessibility|data resources|orcid|copyright|published by)"
    r"(?: ?\([^()]*\))?"
)
_REFERENCE_ENTRY = re.compile(
    r"^(?:\[\d{1,4}\]|\d{1,4}\.)?\s*(?:\*\*)?[A-ZÀ-Þ][\w'’\-]+(?: [A-ZÀ-Þ][\w'’\-]+)?,?"
    r"\s+(?:[A-ZÀ-Þ]\.\s?-?){1,4}[,; ].*?\b(?:1[6-9]\d\d|20\d\d)[a-z]?\b"
)
_KEEP_FROM = re.compile(r"<table|(?:appendix|table|supplementary)\b", re.IGNORECASE)
_HEAD_END = re.compile(
    r"^(?:#{1,6}[ \t]+)?[*_]*(?:\d+\.?\s*)?(?:abstract|summary|introduction|background|key ?words|"
    r"resumen|resumo|r[ée]sum[ée]|materials? and methods|methods)\b",
    re.IGNORECASE,
)
_CAPTION = re.compile(r"^(?:\*\*)?(?:table|tab\.|tabla|tabela|tableau)\s*[A-Z]?\d*", re.IGNORECASE)
_TABLE_ROW_START = re.compile(r"<tr[\s>]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_STANDALONE_NUMBER = re.compile(r"(?<![A-Za-z_])\d+(?:[.,]\d+)?(?![A-Za-z]{2})")
_LETTER = re.compile(r"[^\W\d_]")
_CONTINUED_TABLE = re.compile(
    r"^\s*(?:\*\*|#+\s*)?(?:table|tab\.|tabla|tabela|tableau)\s*([A-Z]?\d+)\b"
    r".*?(?:continued|cont\.|contd\.?)",
    re.IGNORECASE,
)
_TABLE_CAP_NUM = re.compile(
    r"^\s*(?:\*\*|#+\s*)?(?:table|tab\.|tabla|tabela|tableau)\s*([A-Z]?\d+)\b",
    re.IGNORECASE,
)
# The join of a paragraph and its continuation: the line boundary rule of MinerU
# (``resolve_text_line_boundary`` of DocVortex 0.6.24), without its URL and CJK rules.
_LINE_END_HYPHENS = frozenset("-\u00ad\u2010\u2011\u2043")
_RANGE_HYPHENS = frozenset("-\u2013")
_HYPHEN_PREFIXES = frozenset(
    {"open", "non", "self", "cross", "anti", "pre", "post", "co", "semi", "multi", "quasi"}
)
_HYPHEN_CONNECTORS = frozenset({"of", "the", "to", "and", "in", "for", "on", "by", "with"})
_NO_SPACE_BEFORE = frozenset(",.;:!?%")
_DOC_CONTEXT_CUES = (
    re.compile(
        r"\b(?:study area|study site|collected (?:in|at|from)|trapped (?:in|at|from)|"
        r"captured (?:in|at|from)|sampling site|locality|localities)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:millimet(?:er|re)s?|centimet(?:er|re)s?|grams?|in\s+mm\b|\(mm\)|\(g\)|"
        r"measured (?:to|in|with))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:adults?|sub-?adults?|juveniles?|both sexes|males? and females?)\b", re.IGNORECASE
    ),
    re.compile(
        r"(?:±|\b(?:standard deviations?|standard errors?(?: of the mean)?|"
        r"S\.E\.M\.|S\.D\.|S\.E\.|SD|SE)\b)",
        re.IGNORECASE,
    ),
)


def _table_rows(cells: Sequence[TableCell]) -> list[list[TableCell]]:
    by_row: dict[int, list[TableCell]] = {}
    for cell in sorted(cells, key=lambda c: (c.row, c.column)):
        by_row.setdefault(cell.row, []).append(cell)
    return [by_row[row_idx] for row_idx in sorted(by_row)]


def _row_signature(row: Sequence[TableCell]) -> tuple[tuple[str, int, int], ...]:
    return tuple((" ".join(c.text.split()), c.rowspan, c.colspan) for c in row)


def _render_rows_html(rows: Sequence[Sequence[TableCell]]) -> str:
    rendered_rows: list[str] = []
    for row in rows:
        parts: list[str] = []
        for cell in row:
            attrs = ""
            if cell.rowspan > 1:
                attrs += f' rowspan="{cell.rowspan}"'
            if cell.colspan > 1:
                attrs += f' colspan="{cell.colspan}"'
            parts.append(f"<td{attrs}>{html.escape(cell.text)}</td>")
        rendered_rows.append("<tr>" + "".join(parts) + "</tr>")
    return "<table>" + "".join(rendered_rows) + "</table>" if rendered_rows else ""


def _can_render_pipe_table(rows: Sequence[Sequence[TableCell]]) -> bool:
    if len(rows) < 2:
        return False
    n_cols = len(rows[0])
    if n_cols == 0:
        return False
    for row in rows:
        if len(row) != n_cols:
            return False
        for cell in row:
            if cell.rowspan > 1 or cell.colspan > 1:
                return False
            if "|" in cell.text or "\n" in cell.text or "\r" in cell.text:
                return False
    return True


def _render_rows_pipe(rows: Sequence[Sequence[TableCell]]) -> str:
    n_cols = len(rows[0])
    lines = ["| " + " | ".join(cell.text.strip() for cell in rows[0]) + " |"]
    lines.append("| " + " | ".join("---" for _ in range(n_cols)) + " |")
    for row in rows[1:]:
        lines.append("| " + " | ".join(cell.text.strip() for cell in row) + " |")
    return "\n".join(lines)


def _render_rows_markdown(rows: Sequence[Sequence[TableCell]]) -> str:
    """Render flat span-free tables as Markdown pipe tables and spanned tables as HTML."""
    if not rows:
        return ""
    if _can_render_pipe_table(rows):
        return _render_rows_pipe(rows)
    return _render_rows_html(rows)


def _render_table_html(cells: Sequence[TableCell]) -> str:
    """Serialize TableContent cells back into MinerU-style HTML table markup."""
    return _render_rows_html(_table_rows(cells))


def _duplicate_header_count(
    parent_rows: Sequence[Sequence[TableCell]], child_rows: Sequence[Sequence[TableCell]]
) -> int:
    """Count leading rows of a continuation table that repeat the parent table's header."""
    limit = min(3, len(parent_rows), max(0, len(child_rows) - 1))
    count = 0
    while count < limit and _row_signature(parent_rows[count]) == _row_signature(child_rows[count]):
        count += 1
    return count


def _is_ascii_digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _starts_next_decimal(text: str, pos: int) -> bool:
    """Return True if text at `pos` starts a decimal point followed by a digit."""
    n = len(text)
    j = pos
    while j < n and text[j] == " ":
        j += 1
    if j >= n or text[j] != ".":
        return False
    j += 1
    while j < n and text[j] == " ":
        j += 1
    return j < n and _is_ascii_digit(text[j])


def _collapse_spaced_decimals(text: str) -> str:
    """Collapse pre-v8 MinerU spaced decimals (``4 2 . 5 0`` -> ``42.50``) in linear time."""
    if "." not in text:
        return text
    out: list[str] = []
    copied = 0
    n = len(text)
    for dot in _SPACED_DOT.finditer(text):
        left = dot.start()
        if left <= copied or not _is_ascii_digit(text[left - 1]):
            continue
        int_digits: list[str] = []
        match_start = left
        pos = left
        while True:
            d_pos = pos - 1
            if d_pos < copied or not _is_ascii_digit(text[d_pos]):
                break
            if d_pos > 0 and (text[d_pos - 1].isalnum() or text[d_pos - 1] == "."):
                break
            int_digits.append(text[d_pos])
            match_start = d_pos
            sp = d_pos - 1
            while sp >= copied and text[sp] == " ":
                sp -= 1
            if sp < d_pos - 1 and sp >= copied and _is_ascii_digit(text[sp]):
                pos = sp + 1
            else:
                break
        if not int_digits:
            continue

        right = dot.end()
        if right >= n or not _is_ascii_digit(text[right]):
            continue
        frac_digits: list[str] = []
        match_end = right
        pos = right
        while pos < n and _is_ascii_digit(text[pos]):
            d_end = pos + 1
            if d_end < n and text[d_end].isalnum():
                break
            if _starts_next_decimal(text, d_end):
                break
            frac_digits.append(text[pos])
            match_end = d_end
            sp = d_end
            while sp < n and text[sp] == " ":
                sp += 1
            if sp > d_end and sp < n and _is_ascii_digit(text[sp]):
                pos = sp
            else:
                break
        if not frac_digits:
            continue

        int_digits.reverse()
        out.append(text[copied:match_start])
        out.append("".join(int_digits) + "." + "".join(frac_digits))
        copied = match_end

    if copied == 0:
        return text
    out.append(text[copied:])
    return "".join(out)


def _needs_spaced_decimal_fallback(artifact: ParserArtifact) -> bool:
    """Return True for cached MinerU artifacts produced before parser v8 collapsed math."""
    if artifact.parser.name != MINERU_PARSER_NAME:
        return False
    try:
        return int(artifact.parser.version) < _MINERU_MATH_COLLAPSE_VERSION
    except ValueError:
        return False


def _join_continuation(head: str, tail: str) -> str:
    """Join a paragraph and its continuation as MinerU joins two lines of a paragraph.

    A word that a hyphen breaks becomes one word again when the continuation starts in lower
    case ("phylo-" + "genetic"). The hyphen stays after an acronym, after a compound prefix and
    before a capital letter or a digit ("Vietnamese-" + "Russian"). A number range, an opening
    bracket and closing punctuation get no space. MinerU's rules for a URL that goes across the
    boundary and for CJK text are not ported.
    """
    head, tail = head.rstrip(), tail.lstrip()
    if not head or not tail:
        return head + tail
    if head[-1] in _LINE_END_HYPHENS:
        # Read only the end of the paragraph: a regex search over all of it is quadratic.
        before = head[:-1].rstrip(string.ascii_letters)
        word = head[len(before) : -1]
        if word:
            keeps_hyphen = (len(word) > 1 and word.isupper()) or (
                head[-1] == "-"
                and (
                    word.lower() in _HYPHEN_PREFIXES
                    or (word.lower() in _HYPHEN_CONNECTORS and before.endswith("-"))
                )
            )
            if tail[0].islower() and not keeps_hyphen:
                return head[:-1] + tail
            return head + tail
    if head[-1] in _RANGE_HYPHENS and head[-2:-1].isdecimal() and tail[0].isdigit():
        return head + tail
    if (
        unicodedata.category(head[-1]) in {"Ps", "Pi"}
        or unicodedata.category(tail[0]) in {"Pe", "Pf"}
        or tail[0] in _NO_SPACE_BEFORE
    ):
        return head + tail
    return f"{head} {tail}"


def render_artifact_markdown(artifact: ParserArtifact) -> str:
    """Render a ParserArtifact's text and table blocks as clean Markdown + HTML tables.

    Continuation blocks (``continuation_of``) are joined so split paragraphs and cross-page
    tables appear as unified units, matching MinerU's Markdown output. A paragraph joins the
    paragraph it continues at the place of that paragraph, past the captions, tables and
    headings between the two parts.
    """
    parts: list[str] = []
    part_roles: list[BlockRole] = []
    table_state: dict[str, tuple[int, list[list[TableCell]]]] = {}
    # The place in ``parts`` of each paragraph, by its block id and by the id of each
    # continuation joined to it, so a chain of continuations ends in one paragraph.
    paragraph_idx: dict[str, int] = {}

    for page in artifact.pages:
        for block in page.blocks:
            if block.role in _SKIP_ROLES:
                continue
            if isinstance(block.content, TextContent):
                text = block.content.text.strip()
                if not text:
                    continue
                if block.role == BlockRole.BODY and block.continuation_of is not None:
                    joined_idx = paragraph_idx.get(block.continuation_of)
                    if joined_idx is not None:
                        parts[joined_idx] = _join_continuation(parts[joined_idx], text)
                        paragraph_idx[block.block_id] = joined_idx
                        continue
                if block.role == BlockRole.TITLE:
                    parts.append(f"# {text}")
                elif block.role == BlockRole.HEADING:
                    level = max(1, min(block.content.heading_level or 2, 6))
                    parts.append(f"{'#' * level} {text}")
                else:
                    parts.append(text)
                part_roles.append(block.role)
                if block.role == BlockRole.BODY:
                    paragraph_idx[block.block_id] = len(parts) - 1
            elif isinstance(block.content, TableContent):
                rows = _table_rows(block.content.cells)
                if not rows:
                    continue
                parent = (
                    table_state.get(block.continuation_of)
                    if block.continuation_of is not None
                    else None
                )
                if parent is not None:
                    parent_idx, parent_rows = parent
                    between = range(parent_idx + 1, len(parts))
                    only_cont_captions = all(
                        part_roles[i] == BlockRole.CAPTION and _CONTINUED_TABLE.match(parts[i])
                        for i in between
                    )
                    if only_cont_captions:
                        skip = _duplicate_header_count(parent_rows, rows)
                        parent_rows.extend(rows[skip:])
                        parts[parent_idx] = _render_rows_markdown(parent_rows)
                        if between:
                            del parts[parent_idx + 1 :]
                            del part_roles[parent_idx + 1 :]
                        table_state[block.block_id] = (parent_idx, parent_rows)
                        continue
                table_md = _render_rows_markdown(rows)
                parts.append(table_md)
                part_roles.append(block.role)
                table_state[block.block_id] = (len(parts) - 1, rows)
    rendered = "\n\n".join(parts)
    if _needs_spaced_decimal_fallback(artifact):
        return _collapse_spaced_decimals(rendered)
    return rendered


def _section_key(title: str) -> str:
    name = _NUMBERING.sub("", title.strip(" *_"), count=1)
    return " ".join(name.casefold().rstrip(" .:*_").split())


def clean_markdown(text: str) -> str:
    """Normalize Unicode/math digits and drop reference/administrative back-matter sections."""
    t = text.replace("\r\n", "\n").replace("\r", "\n")
    t = unicodedata.normalize("NFC", _ZERO_WIDTH.sub("", _CONTROL.sub("", t)))
    t = _IMAGE.sub(lambda m: m.group(1).strip(), t)
    t = "\n".join(line.rstrip(" \t") for line in t.split("\n"))
    t = _MATH.sub(lambda m: "$" + _MATH_DIGIT_SPACE.sub("", m.group(1)) + "$", t)
    kept_lines: list[str] = []
    removing = False
    for line in t.split("\n"):
        if m := _HEADING.fullmatch(line):
            removing = _BACK_MATTER.fullmatch(_section_key(m.group(1))) is not None
        elif removing and _KEEP_FROM.match(line):
            removing = False
        if not removing:
            kept_lines.append(line)
    t = _BLANK_RUNS.sub("\n\n", "\n".join(kept_lines))
    paragraphs = t.split("\n\n")
    is_ref = [
        len(p.strip()) <= 1_000
        and "<table" not in p
        and _REFERENCE_ENTRY.match(p.strip()) is not None
        for p in paragraphs
    ]
    kept: list[str] = []
    i = 0
    while i < len(paragraphs):
        j = i
        while j < len(paragraphs) and is_ref[j]:
            j += 1
        if j - i >= 5:
            i = j
            continue
        kept += paragraphs[i : max(j, i + 1)]
        i = max(j, i + 1)
    return "\n\n".join(kept).strip()


def _is_table(unit: str) -> bool:
    s = unit.lstrip()
    return s.lower().startswith("<table") or s.startswith("|")


def _cost(unit: str) -> int:
    return len(unit) * (TABLE_WEIGHT if _is_table(unit) else 1)


def _is_number_cell(text: str) -> bool:
    marks = re.sub(r"\^\S*", "", text).strip()
    return bool(marks and _STANDALONE_NUMBER.search(marks) and len(_LETTER.findall(marks)) <= 2)


def _hard_cut(text: str, max_chars: int) -> list[str]:
    parts: list[str] = []
    while len(text) > max_chars:
        cut = text.rfind(" ", 0, max_chars + 1)
        if cut < max_chars * 4 // 5:
            parts.append(text[:max_chars])
            text = text[max_chars:]
        else:
            parts.append(text[:cut])
            text = text[cut + 1 :]
    return [*parts, text] if text else parts


def _split_text(text: str, max_chars: int) -> list[str]:
    pieces: list[str] = []
    for line in text.split("\n"):
        if len(line) <= max_chars:
            pieces.append(line)
            continue
        for sentence in _SENTENCE_END.split(line):
            pieces += _hard_cut(sentence, max_chars) or [""]
    parts: list[str] = []
    current = ""
    for piece in pieces:
        joined = f"{current}\n{piece}" if current else piece
        if current and len(joined) > max_chars:
            parts.append(current)
            joined = piece
        current = joined
    return [*parts, current] if current else parts


class _RowCellParser(HTMLParser):
    """Extract plain text from each ``<td>``/``<th>`` cell in an HTML table row."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cells: list[str] = []
        self._chunks: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("td", "th") and self._chunks is None:
            self._chunks = []
        elif self._chunks is not None:
            self._chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._chunks is not None:
            self.cells.append(" ".join("".join(self._chunks).split()))
            self._chunks = None
        elif self._chunks is not None:
            self._chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if self._chunks is not None:
            self._chunks.append(data)


def _extract_row_cells(row_html: str) -> list[str]:
    parser = _RowCellParser()
    parser.feed(row_html)
    parser.close()
    return parser.cells


def _split_html_table(table: str, max_chars: int) -> list[str]:
    lower = table.lower()
    starts = [m.start() for m in _TABLE_ROW_START.finditer(lower)]
    if len(starts) < 2:
        return _split_text(table, max_chars)
    end_idx = lower.rfind("</tr>")
    end_idx = end_idx + 5 if end_idx > starts[-1] else len(table)
    rows = [table[a:b] for a, b in itertools.pairwise([*starts, end_idx])]
    prefix, suffix = table[: starts[0]], table[end_idx:] or "</table>"
    n_head = 0
    for r in range(min(4, len(rows) - 1)):
        cells = _extract_row_cells(rows[r])
        if any(_is_number_cell(c) for c in cells):
            break
        n_head += 1
    n_head = max(1, n_head)
    header = "".join(rows[:n_head])
    if len(prefix) + len(header) + len(suffix) > max_chars // 2:
        n_head, header = 1, rows[0]
    parts: list[str] = []
    current: list[str] = []
    base = len(prefix) + len(header) + len(suffix)
    size = base
    for row in rows[n_head:]:
        if current and size + len(row) > max_chars:
            parts.append(prefix + header + "".join(current) + suffix)
            current, size = [], base
        current.append(row)
        size += len(row)
    parts.append(prefix + header + "".join(current) + suffix)
    return [
        sub for p in parts for sub in ([p] if len(p) <= max_chars else _split_text(p, max_chars))
    ]


def _split_pipe_table(table: str, max_chars: int) -> list[str]:
    lines = table.splitlines()
    if len(lines) < 3:
        return _split_text(table, max_chars)
    header_lines = lines[:2]
    header = "\n".join(header_lines)
    if len(header) > max_chars // 2:
        return _split_text(table, max_chars)
    parts: list[str] = []
    current: list[str] = []
    size = len(header)
    for line in lines[2:]:
        if current and size + 1 + len(line) > max_chars:
            parts.append(header + "\n" + "\n".join(current))
            current, size = [], len(header)
        current.append(line)
        size += 1 + len(line)
    if current:
        parts.append(header + "\n" + "\n".join(current))
    return [
        sub for p in parts for sub in ([p] if len(p) <= max_chars else _split_text(p, max_chars))
    ]


def split_blocks(text: str, max_chars: int = DEFAULT_BLOCK_CHARS) -> list[str]:
    """Split cleaned Markdown into weighted blocks (tables count TABLE_WEIGHT times)."""
    if max_chars < 1_000:
        raise ValueError(f"max_chars must be 1000 or more, not {max_chars}")
    text = text.strip()
    if not text:
        return []
    units: list[str] = []
    for paragraph in text.split("\n\n"):
        if _cost(paragraph) <= max_chars:
            units.append(paragraph)
        elif paragraph.lstrip().lower().startswith("<table"):
            units += _split_html_table(paragraph, max_chars // TABLE_WEIGHT)
        elif paragraph.lstrip().startswith("|"):
            units += _split_pipe_table(paragraph, max_chars // TABLE_WEIGHT)
        else:
            units += _split_text(paragraph, max_chars)
    if sum(_cost(u) + 2 for u in units) - 2 <= max_chars:
        return [text]
    blocks: list[str] = []
    current: list[str] = []
    size = 0
    for i, unit in enumerate(units):
        needed = _cost(unit) + 2
        nxt = units[i + 1] if i + 1 < len(units) else ""
        if _CAPTION.match(unit) and len(unit) < 1_000 and _is_table(nxt):
            needed += _cost(nxt) + 2
        full = size + needed > max_chars
        at_heading = _HEADING.match(unit) is not None and size > _HEADING_BREAK * max_chars
        if current and (full or at_heading):
            blocks.append("\n\n".join(current))
            current, size = [], 0
        size += _cost(unit) + (2 if current else 0)
        current.append(unit)
    if current:
        blocks.append("\n\n".join(current))
    return blocks


def article_head(text: str, max_chars: int = HEAD_CHARS) -> str:
    """Leading title/authors metadata before Abstract or Introduction."""
    head: list[str] = []
    size = 0
    for paragraph in text.strip().split("\n\n"):
        if head and _HEAD_END.match(paragraph):
            break
        if size + len(paragraph) > max_chars:
            if not head:
                head.append(paragraph[:max_chars])
            break
        head.append(paragraph)
        size += len(paragraph) + 2
    return "\n\n".join(head)


class _BlockContextState:
    """Incrementally tracks prior table captions and context sentences in O(total text)."""

    __slots__ = ("_candidates", "_head", "_pos", "_seen_sents", "_table_captions")

    def __init__(self, head: str) -> None:
        self._head = head
        self._table_captions: dict[str, str] = {}
        self._candidates: list[tuple[int, int, str]] = []
        self._seen_sents: set[str] = set()
        self._pos = 0

    def ingest_block(self, block: str) -> None:
        for raw_p in block.split("\n\n"):
            p = raw_p.strip()
            if not p or _is_table(p):
                continue
            m_cap = _TABLE_CAP_NUM.match(p)
            if m_cap:
                if not _CONTINUED_TABLE.match(p):
                    tnum = m_cap.group(1).casefold()
                    self._table_captions.setdefault(tnum, p)
                continue
            if p in self._head:
                continue
            for sent in _SENTENCE_END.split(p):
                s = " ".join(sent.split()).strip()
                self._pos += 1
                if not (25 <= len(s) <= 380) or s in self._seen_sents or s in self._head:
                    continue
                score = sum(1 for pat in _DOC_CONTEXT_CUES if pat.search(s))
                if score > 0:
                    self._seen_sents.add(s)
                    self._candidates.append((score, self._pos, s))

    def format_head(self, cur_block: str) -> str:
        parts: list[str] = []
        used = 0
        seen_tables: set[str] = set()
        for raw_p in cur_block.split("\n\n"):
            p = raw_p.strip()
            if not p or _is_table(p) or len(p) > 400 or not (m_cont := _CONTINUED_TABLE.match(p)):
                continue
            tnum = m_cont.group(1).casefold()
            if tnum in seen_tables:
                continue
            prev = self._table_captions.get(tnum)
            if prev is None:
                continue
            remaining = DOC_CONTEXT_CHARS - used
            if remaining <= 0:
                break
            snippet = f"Continued table caption: {prev[:500].strip()}"
            if len(snippet) > remaining:
                snippet = snippet[:remaining].rstrip()
            if snippet:
                parts.append(snippet)
                used += len(snippet) + 1
            seen_tables.add(tnum)
        chosen: list[tuple[int, str]] = []
        budget = max(0, DOC_CONTEXT_CHARS - used)
        for _score, s_pos, s in sorted(self._candidates, key=lambda x: (-x[0], x[1])):
            if len(chosen) >= 3:
                break
            if len(s) + 1 <= budget:
                chosen.append((s_pos, s))
                budget -= len(s) + 1
        chosen.sort(key=lambda x: x[0])
        parts.extend(s for _, s in chosen)
        ctx = "\n".join(parts).strip()
        if not ctx:
            return self._head
        return (
            f"{self._head.strip()}\n\n<context>\n{ctx}\n</context>"
            if self._head.strip()
            else f"<context>\n{ctx}\n</context>"
        )


def enrich_head(blocks: Sequence[str], index: int, head: str, *, doc_header: bool = True) -> str:
    """Attach compact cross-block context (<context>) to non-first blocks."""
    if not doc_header or index <= 0 or index >= len(blocks):
        return head
    state = _BlockContextState(head)
    for prev_block in blocks[:index]:
        state.ingest_block(prev_block)
    return state.format_head(blocks[index])


def sanitize_prompt_text(text: str) -> str:
    """Neutralize ChatML special token delimiters and wrapper tags in untrusted document text."""
    # Escape delimiters directly so nested sequences like "<|<|x|>im_end|>" cannot
    # collapse into a valid special token.
    text = text.replace("<|", "&lt;|").replace("|>", "|&gt;")
    return _PROMPT_WRAPPER_TAG.sub(r"&lt;\1&gt;", text)


def build_block_prompts_from_markdown(
    cleaned: str,
    *,
    block_chars: int = DEFAULT_BLOCK_CHARS,
    doc_header: bool = True,
) -> list[str]:
    """Return <article> user prompts from already-cleaned Markdown."""
    blocks = split_blocks(cleaned, block_chars)
    if not blocks:
        return []
    if len(blocks) == 1:
        return [f"<article>\n{sanitize_prompt_text(blocks[0].strip())}\n</article>"]
    safe_head = sanitize_prompt_text(article_head(cleaned))
    safe_blocks = [sanitize_prompt_text(b) for b in blocks]
    ctx_state = _BlockContextState(safe_head) if doc_header else None
    prompts: list[str] = []
    for i, safe_block_raw in enumerate(safe_blocks, start=1):
        if i == 1 or ctx_state is None:
            block_head = safe_head
        else:
            ctx_state.ingest_block(safe_blocks[i - 2])
            block_head = ctx_state.format_head(safe_block_raw)
        safe_block = safe_block_raw.strip()
        pieces = [block_head.strip(), safe_block] if i > 1 and block_head.strip() else [safe_block]
        prompts.append(
            f'<article part="{i}/{len(blocks)}">\n' + "\n\n[...]\n\n".join(pieces) + "\n</article>"
        )
    return prompts


def build_block_prompts(
    artifact: ParserArtifact,
    *,
    block_chars: int = DEFAULT_BLOCK_CHARS,
    doc_header: bool = True,
) -> list[str]:
    """Return <article> user prompts for all blocks of a parsed document."""
    cleaned = clean_markdown(render_artifact_markdown(artifact))
    return build_block_prompts_from_markdown(
        cleaned,
        block_chars=block_chars,
        doc_header=doc_header,
    )
