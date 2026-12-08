"""Deterministic taxon, trait, and context post-processing for b4v6 records."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any

from bioparser.extract.backend.default.table_grid import (
    CELL_CODES,
    NOT_EPITHETS,
    LinkedItem,
    TableGrid,
    cell_lines,
    name_pattern,
    name_words,
    qualifies_values,
    row_numbers,
    value_cells,
)
from bioparser.extract.backend.default.voting import accepted_name, numbers_in

_SYNTHETIC_UNITS = frozenset({"unitless", "na", "n/a"})
_ORIGINAL_STUDY = "original study"
_SCRIPT_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉", "01234567890123456789")
_DASH_SPLIT = re.compile(r"(?<!\s)\s+[-–—]\s+")
_GENUS = re.compile(r"[A-Z][a-z]{2,}")
_ABBREV_GENUS = re.compile(r"^([A-Z])\.\s*([a-z].*)$")
_CITATION = re.compile(r"\b(?:1[89]|20)\d\d\b|\bet al\b")
_TRAIT_STOPWORDS = frozenset(
    {"of", "the", "in", "on", "at", "to", "for", "and", "or", "by", "from", "with", "a", "an"}
)
_MARK_AFTER = r"(?=\s*(?:$|[(\[^*†‡§,;:]))"
_SEX_WORDS = (
    (
        re.compile(
            r"\b(?:both sexes|sexes (?:combined|pooled)|(?:combined|pooled) sexes)\b",
            re.IGNORECASE,
        ),
        "Mixed",
    ),
    (re.compile(r"\bfemales?\b|♀", re.IGNORECASE), "Female"),
    (re.compile(r"\bmales?\b|♂", re.IGNORECASE), "Male"),
)
STAGE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsub-?adults?\b|\bsubad\.", re.IGNORECASE), "Subadult"),
    (re.compile(r"\bjuveniles?\b|\bjuv\.", re.IGNORECASE), "Juvenile"),
    (re.compile(r"\badults?\b|\bad\.", re.IGNORECASE), "Adult"),
)
_STATISTIC = re.compile(
    r"\b(?:(?i:standard deviations?|standard errors?(?: of the mean)?)|"
    r"S\.E\.M\.|S\.D\.|S\.E\.|SEM|SD|SE)(?!\w)"
)
_CONTINUED_CAPTION = re.compile(
    r"^\s*(?:table|tab\.|tabla|tabela|tableau)\s*([A-Z]?\d+)\b.*?(?:continued|cont\.|contd\.?)",
    re.IGNORECASE,
)
_TABLE_NUM = re.compile(r"^\s*(?:table|tab\.|tabla|tabela|tableau)\s*([A-Z]?\d+)\b", re.IGNORECASE)


@lru_cache(maxsize=256)
def _taxa_pattern(genera: frozenset[str]) -> re.Pattern[str] | None:
    if not genera:
        return None
    stop = "|".join(sorted(NOT_EPITHETS))
    full = "|".join(re.escape(g) for g in sorted(genera))
    abbr = "|".join(rf"{re.escape(g[0])}[a-z]{{0,2}}\." for g in sorted(genera))
    word = rf"(?!(?:{stop})\b)[a-z]{{3,}}"
    return re.compile(
        rf"(?<!\w)(?:(?:{full})\s+|(?:{abbr})\s*){word}(?:\s+{word}{_MARK_AFTER})?(?!\w)"
    )


def _name_key(name: str) -> tuple[str, tuple[str, ...]]:
    words = name_words(name)
    return (words[0][:1], tuple(words[1:])) if words else ("", ())


def correct_table_taxa(items: Sequence[LinkedItem], grids: Mapping[str, TableGrid]) -> int:
    """Fix table taxon drift when cell labels unambiguously name a different article taxon."""
    genera = frozenset(
        words[0]
        for item in items
        for col in ("verbatimScientificName", "scientificName")
        if (words := name_words(item.record.get(col, ""))) and _GENUS.fullmatch(words[0])
    )
    pattern = _taxa_pattern(genera)
    if pattern is None:
        return 0
    changed = 0
    for item in items:
        if item.table_id is None or not item.cells:
            continue
        table = grids[item.table_id]
        own = name_pattern(item.record.get("verbatimScientificName", ""), subspecies=True)
        table_texts = [table.caption, *(c.text for c in table.unique_cells())]
        if own is None or any(own.search(t) for t in table_texts):
            continue
        wanted = row_numbers(item.record)
        keys: set[tuple[str, tuple[str, ...]]] = set()
        chosen = ""
        ambiguous = False
        for r, c in value_cells(item.record, table, item.cells):
            col_l, row_l = cell_lines(table, r, c)
            names = [m.group(0) for t in (*row_l, *col_l) for m in pattern.finditer(t)]
            unique_names = list(dict.fromkeys(" ".join(n.split()) for n in names))
            if len(unique_names) != 1:
                ambiguous = True
                break
            keys.add(_name_key(unique_names[0]))
            chosen = chosen or unique_names[0]
            for k in range(table.n_cols):
                if k != c and numbers_in(table.text_at(r, k), min_value=0) & wanted:
                    k_col, k_row = cell_lines(table, r, k)
                    keys |= {
                        _name_key(m.group(0)) for t in (*k_row, *k_col) for m in pattern.finditer(t)
                    }
            if len(keys) > 1:
                ambiguous = True
                break
        if not ambiguous and len(keys) == 1 and chosen:
            item.record["verbatimScientificName"] = chosen
            item.record.pop("scientificName", None)
            changed += 1
    return changed


def _trait_key(text: str) -> str:
    folded = text.replace("$", "").replace("^", "").replace("_", "").translate(_SCRIPT_DIGITS)
    return re.sub(r"\W+", "", folded.casefold())


def _trait_words(text: str) -> set[str]:
    all_words = set(
        re.findall(r"[a-z0-9]+", text.replace("$", "").translate(_SCRIPT_DIGITS).casefold())
    )
    filtered = all_words - _TRAIT_STOPWORDS
    return filtered or all_words


def trait_name_parts(name: str, *, collapse_whitespace: bool = False) -> list[str]:
    """Split a compound trait name into candidate label forms in linear time."""
    cleaned = " ".join(name.split()) if collapse_whitespace else name.strip()
    if not cleaned:
        return []
    parts = [cleaned]
    dash_split = _DASH_SPLIT.split(cleaned, maxsplit=1)
    if (
        len(dash_split) == 2
        and (left := dash_split[0].strip())
        and (right := dash_split[1].strip())
    ):
        parts += [left, right]
    colon_pos = min((pos for sep in (":", "=") if (pos := cleaned.find(sep)) != -1), default=-1)
    if colon_pos > 0:
        left = cleaned[:colon_pos].strip()
        right = cleaned[colon_pos + 1 :].strip()
        if left and right:
            parts += [left, right]
    if cleaned.endswith(")"):
        open_pos = cleaned.rfind("(")
        if open_pos > 0:
            outer = cleaned[:open_pos].strip()
            inner = cleaned[open_pos + 1 : -1].strip()
            if outer and inner and ")" not in inner:
                parts += [outer, inner]
    return parts


def _is_clean_trait_label(label: str, taxon_words: set[str]) -> bool:
    return not _CITATION.search(label) and not (taxon_words and _trait_words(label) & taxon_words)


def _trait_line_score(
    labels: list[str],
    keys: set[str],
    words: set[str],
    taxon_words: set[str],
) -> tuple[bool, int, bool]:
    usable = [lb for lb in labels if _is_clean_trait_label(lb, taxon_words)]
    if not usable:
        return (False, 0, False)
    return (
        any(_trait_key(lb) in keys for lb in usable),
        max(len(_trait_words(lb) & words) for lb in usable),
        any(not qualifies_values(lb) for lb in usable),
    )


def article_trait_names(items: Sequence[LinkedItem], grids: Mapping[str, TableGrid]) -> None:
    """Restore verbatim table/sentence trait labels for verbatimTraitName."""
    for item in items:
        parts = trait_name_parts(item.record.get("verbatimTraitName", ""), collapse_whitespace=True)
        if not parts:
            continue
        if item.table_id is not None and item.cells:
            table = grids[item.table_id]
            lines: list[list[str]] = []
            for r, c in value_cells(item.record, table, item.cells):
                col_l, row_l = cell_lines(table, r, c)
                if col_l:
                    lines.append(col_l)
                if row_l:
                    lines.append(row_l)
            if not lines:
                continue
            keys = {k for p in parts if (k := _trait_key(p))}
            words = set().union(*(_trait_words(p) for p in parts))
            taxon = _trait_words(item.record.get("verbatimScientificName", ""))
            best = max(lines, key=lambda lbls: _trait_line_score(lbls, keys, words, taxon))
            if _trait_line_score(best, keys, words, taxon)[:2] != (False, 0):
                clean = [lb for lb in best if _is_clean_trait_label(lb, taxon)]
                non_qual = [lb for lb in clean if not qualifies_values(lb)]
                item.record["verbatimTraitName"] = (
                    non_qual[-1] if non_qual else (clean[-1] if clean else best[-1])
                )
        elif item.sentence:
            lower_sent = item.sentence.casefold()
            for part in parts:
                idx = lower_sent.find(part.casefold())
                if idx >= 0:
                    item.record["verbatimTraitName"] = item.sentence[idx : idx + len(part)]
                    break


def article_taxon_names(
    items: Sequence[LinkedItem], grids: Mapping[str, TableGrid]
) -> dict[int, str]:
    """Restore verbatim printed taxon spelling at evidence; return pre-replacement full hints."""
    hints: dict[int, str] = {}
    for i, item in enumerate(items):
        previous = item.record.get("verbatimScientificName", "")
        if not previous:
            continue
        if item.table_id is not None and item.cells:
            table = grids[item.table_id]
            labels: list[str] = []
            for r, c in value_cells(item.record, table, item.cells):
                col_l, row_l = cell_lines(table, r, c)
                labels += [*row_l, *col_l]
            pat_sub = name_pattern(previous, subspecies=True)
            pat_plain = name_pattern(previous)
            matched = next((m.group(0) for t in labels if pat_sub and (m := pat_sub.search(t))), "")
            if not matched and pat_plain:
                matched = next(
                    (
                        m.group(0)
                        for cap in _effective_captions(table, grids)
                        if (m := pat_plain.search(cap))
                    ),
                    "",
                )
        else:
            pat_plain = name_pattern(previous)
            matched = m.group(0) if pat_plain and (m := pat_plain.search(item.sentence)) else ""
        if matched:
            if previous != matched:
                hints[i] = previous
            item.record["verbatimScientificName"] = matched
    return hints


def derive_scientific_names(
    items: Sequence[LinkedItem], full_text: str, hints: Mapping[int, str]
) -> None:
    """Populate scientificName when verbatimScientificName is abbreviated or has sp. nov."""
    by_initial: dict[str, set[str]] = {}
    for item in items:
        for col in ("verbatimScientificName", "scientificName"):
            words = name_words(item.record.get(col, ""))
            if words and _GENUS.fullmatch(words[0]):
                by_initial.setdefault(words[0][0], set()).add(words[0])
    cache: dict[tuple[str, str], str] = {}
    for i, item in enumerate(items):
        verbatim = item.record.get("verbatimScientificName", "")
        if not verbatim or item.record.get("scientificName"):
            continue
        hint = hints.get(i, "")
        key = (verbatim, hint)
        if key not in cache:
            resolved = accepted_name(verbatim, full_text, hint=hint)
            if not resolved and (m := _ABBREV_GENUS.match(verbatim.strip())):
                initial, rest = m.group(1), m.group(2)
                hint_words = name_words(hint)
                if (
                    hint_words
                    and _GENUS.fullmatch(hint_words[0])
                    and hint_words[0].startswith(initial)
                ):
                    resolved = f"{hint_words[0]} {rest}"
                elif len(candidates := by_initial.get(initial, set())) == 1:
                    resolved = f"{next(iter(candidates))} {rest}"
            cache[key] = resolved
        resolved = cache[key]
        if resolved and resolved != verbatim:
            item.record["scientificName"] = resolved


def _effective_captions(table: TableGrid, grids: Mapping[str, TableGrid]) -> list[str]:
    texts = [table.caption, *(text for _, text in table.footnotes)]
    parent = grids.get(table.continues) if table.continues else None
    if parent is None and (m_cont := _CONTINUED_CAPTION.match(table.caption)):
        target = m_cont.group(1).casefold()
        for prev in grids.values():
            if prev.block_id == table.block_id:
                break
            m_prev = _TABLE_NUM.match(prev.caption)
            if (
                m_prev
                and m_prev.group(1).casefold() == target
                and not _CONTINUED_CAPTION.match(prev.caption)
            ):
                parent = prev
                break
    if parent is not None:
        texts = [
            table.caption,
            parent.caption,
            *(t for _, t in table.footnotes),
            *(t for _, t in parent.footnotes),
        ]
    return texts


def _found_context(
    texts: Sequence[str], words: Sequence[tuple[re.Pattern[str], str]], column: str, *, labels: bool
) -> list[str]:
    out: list[str] = []
    for text in texts:
        val = CELL_CODES.get(column, {}).get(text.strip().casefold()) if labels else None
        if val is None:
            val = next((v for pat, v in words if pat.search(text)), None)
            if val is not None and column == "sex" and val != "Mixed":
                both = re.search(r"\bfemales?\b|♀", text, re.IGNORECASE) and re.search(
                    r"(?<!fe)\bmales?\b|♂", text, re.IGNORECASE
                )
                if both:
                    out += [v for v in ("Female", "Male") if v not in out]
                    continue
        if val is not None and val not in out:
            out.append(val)
    return out


def article_context_fields(items: Sequence[LinkedItem], grids: Mapping[str, TableGrid]) -> None:
    """Ground sex, lifeStage, and statisticalMethod in value-cell labels, captions, or sentences."""
    for item in items:
        rec = item.record
        if item.table_id is not None and item.cells:
            table = grids[item.table_id]
            labels: list[str] = []
            for r, c in value_cells(rec, table, item.cells):
                col_l, row_l = cell_lines(table, r, c)
                labels += [*row_l, *col_l]
            places = [labels, _effective_captions(table, grids)]
            caption_level: int | None = 1
        else:
            places = [[item.sentence]]
            caption_level = None
        for col, words in (("sex", _SEX_WORDS), ("lifeStage", STAGE_PATTERNS)):
            levels = [
                _found_context(texts, words, col, labels=(n == 0 and item.table_id is not None))
                for n, texts in enumerate(places)
            ]
            chosen = ""
            for n, vals in enumerate(levels):
                if not vals:
                    continue
                if len(vals) == 1:
                    chosen = vals[0]
                elif rec.get(col, "") in vals:
                    chosen = rec[col]
                elif col == "sex" and n == caption_level and "Female" in vals and "Male" in vals:
                    chosen = "Mixed"
                break
            if chosen:
                rec[col] = chosen
            else:
                rec.pop(col, None)
        if rec.get("dispersion"):
            stated = next(
                (m.group(0) for texts in places for t in texts if (m := _STATISTIC.search(t))), ""
            )
            if stated:
                rec["statisticalMethod"] = stated


def clean_synthetic_fields(items: Sequence[LinkedItem]) -> None:
    """Drop synthetic training placeholders (UNITLESS, NA, Original study) not printed in PDFs."""
    for item in items:
        rec = item.record
        if rec.get("verbatimTraitUnit", "").strip().casefold() in _SYNTHETIC_UNITS:
            rec.pop("verbatimTraitUnit", None)
        if rec.get("associatedReferences", "").strip().casefold() == _ORIGINAL_STUDY:
            rec.pop("associatedReferences", None)


def refine_linked_items(
    items: Sequence[LinkedItem], grids: Mapping[str, TableGrid], full_text: str
) -> list[LinkedItem]:
    """Run all deterministic b4v6 refinements and deduplicate identical items at the same place."""
    correct_table_taxa(items, grids)
    article_trait_names(items, grids)
    hints = article_taxon_names(items, grids)
    derive_scientific_names(items, full_text, hints)
    article_context_fields(items, grids)
    clean_synthetic_fields(items)
    seen: set[tuple[Any, ...]] = set()
    out: list[LinkedItem] = []
    for item in items:
        place = (item.block_id, item.cells, item.sentence_start, item.sentence_end)
        key = (tuple(sorted((k, v) for k, v in item.record.items() if v)), place)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out
