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
    genus_prefix_pattern,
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
_STATISTIC_LONG = re.compile(
    r"\b(?:(?i:standard deviations?|standard errors?(?: of the mean)?)|S\.E\.M\.|S\.D\.|S\.E\.)(?!\w)"
)
_STATISTIC_SHORT = re.compile(r"\b(?:SEM|SD|SE(?!\s+[A-Z][a-z]))(?!\w)")
_CONTINUED_CAPTION = re.compile(
    r"^\s*(?:table|tab\.|tabla|tabela|tableau)\s*([A-Z]?\d+)\b.*?(?:continued|cont\.|contd\.?)",
    re.IGNORECASE,
)
_TABLE_NUM = re.compile(r"^\s*(?:table|tab\.|tabla|tabela|tableau)\s*([A-Z]?\d+)\b", re.IGNORECASE)
_ABBREV_WORD_PREFIX = re.compile(r"[A-Z][a-z]?\.|[a-z]\.")
_VERB_WORDS = frozenset(
    {
        "we",
        "measured",
        "measure",
        "measuring",
        "measurements",
        "were",
        "was",
        "are",
        "is",
        "as",
        "include",
        "included",
        "includes",
        "including",
        "following",
        "taken",
        "recorded",
        "estimated",
        "estimate",
        "subtracting",
        "subtracted",
        "calculated",
        "calculating",
        "obtained",
        "using",
        "used",
        "defined",
        "named",
        "called",
    }
)
_LEAD_WORDS = frozenset(
    {"the", "a", "an", "and", "or", "of", "from", "by", "with", "also", "to", "in"}
)
_MEASUREMENT_WORD = re.compile(
    r"(?i)length|breadth|width|height|depth|mass|weight|diameter|distance|span|frequency|duration"
)
_PAREN_NAME_BEFORE = re.compile(r"([A-Za-z][A-Za-z\- ]{2,80}?)\s*$")
_LIST_DELIM_BEFORE = re.compile(r"(?:^|[;\n.(]\s*|,\s+)$")
_NOT_ABBR_UNITS = frozenset(
    {
        "mm",
        "cm",
        "m",
        "km",
        "g",
        "kg",
        "mg",
        "ml",
        "l",
        "hz",
        "khz",
        "mhz",
        "ms",
        "s",
        "db",
        "mm2",
        "mm3",
        "cm2",
        "cm3",
        "m2",
        "pc",
        "bp",
    }
)


_ORDINAL_TOKEN = re.compile(r"^\d+(?:st|nd|rd|th)$", re.IGNORECASE)


def is_trait_abbreviation(token: str) -> bool:
    """True for short trait abbreviations ('FA', 'GLS', 'CM³', '3MT'), not units or prose words."""
    clean = token.strip().translate(_SCRIPT_DIGITS)
    if (
        not (0 < len(clean) <= 12)
        or clean.casefold() in _NOT_ABBR_UNITS
        or _ORDINAL_TOKEN.fullmatch(clean)
    ):
        return False
    alnum = clean.replace("-", "").replace("/", "").replace(".", "")
    if not alnum or not alnum.isalnum():
        return False
    if len(clean) == 1:
        return clean.isupper()
    if any(ch.isdigit() for ch in clean):
        return any(ch.isalpha() for ch in clean)
    return sum(ch.isupper() for ch in clean) >= 2 or (clean.isupper() and len(clean) <= 6)


def _trim_trait_phrase(phrase: str) -> str:
    words = phrase.split()
    cut = max((i + 1 for i, w in enumerate(words) if w.casefold() in _VERB_WORDS), default=0)
    words = words[cut:]
    while words and words[0].casefold() in _LEAD_WORDS:
        words = words[1:]
    return " ".join(words)


def _label_pattern(label: str) -> str:
    out: list[str] = []
    for ch in label:
        if ch in "-–—−":
            out.append("[-–—−]")
        elif ch in "⁰¹²³⁴⁵⁶⁷⁸⁹":
            digit = "⁰¹²³⁴⁵⁶⁷⁸⁹".index(ch)
            out.append(rf"(?:\^?\{{?{digit}\}}?|{ch})")
        elif ch in "₀₁₂₃₄₅₆₇₈₉":
            digit = "₀₁₂₃₄₅₆₇₈₉".index(ch)
            out.append(rf"(?:_?\{{?{digit}\}}?|{ch})")
        else:
            out.append(re.escape(ch))
    return "".join(out)


def _word_boundary_before(text: str, pos: int) -> bool:
    return pos == 0 or not (text[pos - 1].isascii() and text[pos - 1].isalnum())


_MAX_TRAIT_LABEL_LEN = 120


@lru_cache(maxsize=256)
def _compiled_label_patterns(
    label: str,
) -> tuple[
    re.Pattern[str],
    tuple[tuple[int, re.Pattern[str]], ...],
    re.Pattern[str],
    re.Pattern[str],
]:
    lab = _label_pattern(label)
    return (
        re.compile(lab),
        (
            (0, re.compile(rf"{lab}\s*[=:]\s*([A-Za-z][^;.\n(),]*)")),
            (1, re.compile(rf"{lab}\s*\(\s*([a-z][^)]{{2,60}})\)")),
        ),
        re.compile(rf"{lab}(?:\s*[–—]\s*|\s+-\s*|\s*-\s+|,\s+)([A-Za-z][^;.\n(),]*)"),
        re.compile(rf"\(\s*{lab}\s*\)"),
    )


def defined_trait_name(label: str, text: str) -> str:
    """Expand an article-defined trait label ('FA' -> 'forearm length'), or keep a full name."""
    label = label.strip()
    if not label:
        return ""
    words = label.split()
    if len(words) >= 2 and not is_trait_abbreviation(words[0]) and _MEASUREMENT_WORD.search(label):
        return label
    candidates: list[tuple[int, int, str]] = []
    if text and len(label) <= _MAX_TRAIT_LABEL_LEN:
        lab_re, ranked_patterns, dash_re, paren_re = _compiled_label_patterns(label)
        if lab_re.search(text):
            for rank, pattern in ranked_patterns:
                for match in pattern.finditer(text):
                    if not _word_boundary_before(text, match.start()):
                        continue
                    name = _trim_trait_phrase(match.group(1))
                    if name and not is_trait_abbreviation(name.split()[0]):
                        measured = 0 if _MEASUREMENT_WORD.search(name) else 2
                        candidates.append((rank + measured, match.start(), name))
            for match in dash_re.finditer(text):
                if not _word_boundary_before(text, match.start()):
                    continue
                prefix = text[max(0, match.start() - 8) : match.start()]
                if not (match.start() == 0 or _LIST_DELIM_BEFORE.search(prefix)):
                    continue
                name = _trim_trait_phrase(match.group(1))
                if name and not is_trait_abbreviation(name.split()[0]):
                    measured = 0 if _MEASUREMENT_WORD.search(name) else 2
                    candidates.append((measured, match.start(), name))
            for match in paren_re.finditer(text):
                lo = max(0, match.start() - 85)
                prefix = text[lo : match.start()]
                if pm := _PAREN_NAME_BEFORE.search(prefix):
                    name = _trim_trait_phrase(pm.group(1))
                    if name and not is_trait_abbreviation(name.split()[0]):
                        measured = 0 if _MEASUREMENT_WORD.search(name) else 2
                        candidates.append((1 + measured, lo + pm.start(), name))
    if candidates:
        return min(candidates)[2]
    if not is_trait_abbreviation(words[0]) and re.search(r"[a-z]{3}", label):
        return label
    return ""


@lru_cache(maxsize=256)
def _taxa_pattern(genera: frozenset[str]) -> re.Pattern[str] | None:
    if not genera:
        return None
    stop = "|".join(sorted(NOT_EPITHETS))
    full = "|".join(re.escape(g) for g in sorted(genera))
    abbr = "|".join(rf"{genus_prefix_pattern(g)}\." for g in sorted(genera))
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
            for k in range(table.n_rows):
                if k != r and numbers_in(table.text_at(k, c), min_value=0) & wanted:
                    k_col, k_row = cell_lines(table, k, c)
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


def _abbrev_compatible(label: str, model_words: set[str], raw_trait: str) -> bool:
    """True when a short abbreviation label ('T', 'W', 'FL', 'GSL') matches model trait initials."""
    stripped = label.strip()
    if not stripped or not stripped.replace("-", "").replace(".", "").isalnum():
        return False
    letters = re.sub(r"[^A-Za-z]", "", stripped).casefold()
    if not (1 <= len(letters) <= 6):
        return False
    if len(letters) == 1:
        raw_words = re.findall(r"[a-z]+", raw_trait.casefold())
        return bool(raw_words) and letters == raw_words[0][0]
    initials = {w[0] for w in model_words if w and w[0].isalpha()}
    return bool(initials) and all(ch in initials for ch in letters)


def _pick_line_label(labels: Sequence[str], taxon: set[str]) -> str:
    clean = [lb for lb in labels if _is_clean_trait_label(lb, taxon)]
    non_qual = [lb for lb in clean if not qualifies_values(lb)]
    return non_qual[-1] if non_qual else (clean[-1] if clean else (labels[-1] if labels else ""))


def article_trait_names(
    items: Sequence[LinkedItem], grids: Mapping[str, TableGrid], full_text: str = ""
) -> None:
    """Restore verbatim table/sentence trait labels for verbatimTraitName."""
    def_cache: dict[str, str] = {}

    def _defined(label: str) -> str:
        if not full_text:
            return ""
        if label not in def_cache:
            def_cache[label] = defined_trait_name(label, full_text)
        return def_cache[label]

    for item in items:
        raw_trait = item.record.get("verbatimTraitName", "")
        parts = trait_name_parts(raw_trait, collapse_whitespace=True)
        if not parts:
            continue
        if item.table_id is not None and item.cells:
            table = grids[item.table_id]
            tagged: list[tuple[str, list[str]]] = []
            for r, c in value_cells(item.record, table, item.cells):
                col_l, row_l = cell_lines(table, r, c)
                if col_l:
                    tagged.append(("column", col_l))
                if row_l:
                    tagged.append(("row", row_l))
            if not tagged:
                continue
            keys = {k for p in parts if (k := _trait_key(p))}
            words = set().union(*(_trait_words(p) for p in parts))
            taxon = _trait_words(item.record.get("verbatimScientificName", ""))
            lines = [lbls for _, lbls in tagged]
            best = max(lines, key=lambda lbls: _trait_line_score(lbls, keys, words, taxon))
            if _trait_line_score(best, keys, words, taxon)[:2] != (False, 0):
                item.record["verbatimTraitName"] = _pick_line_label(best, taxon)
                continue
            # Step 2: match via article abbreviation definition ("GSL" <-> "Greatest Skull Length")
            matched_def = False
            for _, lbls in tagged:
                for lb in lbls:
                    if not _is_clean_trait_label(lb, taxon):
                        continue
                    expanded = _defined(lb)
                    if expanded:
                        exp_words = _trait_words(expanded)
                        needed = len(exp_words) if len(exp_words) <= 2 else len(exp_words) - 1
                        if _trait_key(expanded) in keys or (
                            bool(exp_words) and len(exp_words & words) >= needed
                        ):
                            item.record["verbatimTraitName"] = _pick_line_label(lbls, taxon)
                            matched_def = True
                            break
                if matched_def:
                    break
            if matched_def:
                continue
            # Step 3 (guarded): accept only initialism-compatible short abbreviations on the trait axis
            rows = [lbls for kind, lbls in tagged if kind == "row"]
            columns = [lbls for kind, lbls in tagged if kind == "column"]
            taxon_in_row = any(_trait_words(lb) & taxon for lbls in rows for lb in lbls)
            for lbls in columns if columns and (taxon_in_row or not rows) else rows:
                plain = [lb for lb in lbls if _is_clean_trait_label(lb, taxon)]
                if any(not qualifies_values(lb) for lb in plain):
                    candidate = _pick_line_label(plain, taxon)
                    if _abbrev_compatible(candidate, words, raw_trait):
                        item.record["verbatimTraitName"] = candidate
                        break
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
    """Populate scientificName for all resolved taxa, including 2nd-pass prefix expansion."""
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
    # Second pass: abbreviated prefixes resolved in other records ("Ch. p." -> "Chlorocebus pygerythrus")
    prefixes: dict[tuple[str, ...], set[tuple[str, ...]]] = {}
    for (verbatim, _), name in cache.items():
        if not name:
            continue
        words, full = verbatim.split(), name.split()
        k = 0
        while k < min(len(words), len(full)) and _ABBREV_WORD_PREFIX.fullmatch(words[k]):
            k += 1
            prefixes.setdefault(tuple(words[:k]), set()).add(tuple(full[:k]))
    for key, name in list(cache.items()):
        if name:
            continue
        verbatim, hint = key
        words = verbatim.split()
        for k in range(len(words), 0, -1):
            known = prefixes.get(tuple(words[:k]), set())
            if len(known) == 1:
                rest = " ".join([*next(iter(known)), *words[k:]])
                cache[key] = (
                    rest
                    if not any(_ABBREV_WORD_PREFIX.fullmatch(w) for w in words[k:])
                    else accepted_name(rest, full_text, hint=hint)
                )
                break
    for i, item in enumerate(items):
        verbatim = item.record.get("verbatimScientificName", "")
        if not verbatim or item.record.get("scientificName"):
            continue
        resolved = cache.get((verbatim, hints.get(i, "")), "")
        if resolved:
            item.record["scientificName"] = resolved


def derive_trait_names(items: Sequence[LinkedItem], full_text: str) -> None:
    """Derive article-defined traitName from verbatimTraitName using the full article text."""
    cache: dict[str, str] = {}
    for item in items:
        label = item.record.get("verbatimTraitName", "")
        if not label or item.record.get("traitName"):
            continue
        if label not in cache:
            cache[label] = defined_trait_name(label, full_text)
        if cache[label]:
            item.record["traitName"] = cache[label]


def _find_parent_table(table: TableGrid, grids: Mapping[str, TableGrid]) -> TableGrid | None:
    if table.continues:
        parent = grids.get(table.continues)
        if parent is not None:
            return parent
    if m_cont := _CONTINUED_CAPTION.match(table.caption):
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
                return prev
    return None


def _effective_captions(table: TableGrid, grids: Mapping[str, TableGrid]) -> list[str]:
    captions: list[str] = []
    footnotes: list[str] = []
    visited: set[str] = set()
    current: TableGrid | None = table
    while current is not None and current.block_id not in visited:
        visited.add(current.block_id)
        if current.caption:
            captions.append(current.caption)
        footnotes.extend(text for _, text in current.footnotes)
        current = _find_parent_table(current, grids)
    return [*captions, *footnotes]


def _found_context(
    texts: Sequence[str], words: Sequence[tuple[re.Pattern[str], str]], column: str, *, labels: bool
) -> list[str]:
    out: list[str] = []
    for text in texts:
        val = CELL_CODES.get(column, {}).get(text.strip().casefold()) if labels else None
        if val is not None:
            if val not in out:
                out.append(val)
            continue
        if column == "sex":
            matched = next((v for pat, v in words if pat.search(text)), None)
            if matched is not None and matched != "Mixed":
                both = re.search(r"\bfemales?\b|♀", text, re.IGNORECASE) and re.search(
                    r"(?<!fe)\bmales?\b|♂", text, re.IGNORECASE
                )
                if both:
                    out += [v for v in ("Female", "Male") if v not in out]
                    continue
            if matched is not None and matched not in out:
                out.append(matched)
        else:
            for pat, v in words:
                if pat.search(text) and v not in out:
                    out.append(v)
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
            # Within each specificity level (cell labels first, then captions/footnotes),
            # prefer unambiguous full/dotted statistic names before bare SD/SE.
            stated = ""
            for texts in places:
                stated = next(
                    (m.group(0) for t in texts if (m := _STATISTIC_LONG.search(t))),
                    "",
                ) or next(
                    (m.group(0) for t in texts if (m := _STATISTIC_SHORT.search(t))),
                    "",
                )
                if stated:
                    break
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
    article_trait_names(items, grids, full_text)
    hints = article_taxon_names(items, grids)
    derive_scientific_names(items, full_text, hints)
    derive_trait_names(items, full_text)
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
