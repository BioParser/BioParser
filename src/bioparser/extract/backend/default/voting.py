"""Multi-sample consensus voting and accepted-name resolution for b4v6 records."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation

Record = Mapping[str, str]
Fact = tuple[str, str, str]

VALUE_COLUMNS: tuple[str, ...] = (
    "verbatimTraitValue",
    "measurementValue_min",
    "measurementValue_max",
    "dispersion",
    "individualCount",
)
SUPPORT_COLUMNS: tuple[str, ...] = (
    "verbatimTraitValue",
    "measurementValue_min",
    "measurementValue_max",
    "dispersion",
)
CONTEXT_COLUMNS: tuple[str, ...] = (
    "verbatimTraitUnit",
    "statisticalMethod",
    "sex",
    "lifeStage",
    "verbatimLocality",
    "associatedReferences",
)
_MAIN_VALUES: tuple[str, ...] = (
    "verbatimTraitValue",
    "measurementValue_min",
    "measurementValue_max",
)
TAXON_KEY = "_taxon_key"

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
MAX_NUMBER_CHARS = 30
_QUALIFIERS = frozenset({"cf.", "aff.", "sp.", "spp.", "ssp.", "nov.", "nr."})
_ABBREVIATED_WORD = re.compile(r"[A-Z][a-z]?\.|[a-z]\.")
NEW_NAME = re.compile(r"(?<!\s)\s+(?:sp\.?\s*nov\.?|n\.\s*sp\.?|sp\.?\s*n\.?)$", re.IGNORECASE)
_GLUED_ABBREVIATION = re.compile(r"(?<![A-Za-z])([A-Z][a-z]?\.)(?=[a-z])")
_DOMINANCE_RATIO = 3


def norm_value(value: str) -> str:
    """Casefolded whitespace/decimal normal form, safe on extreme exponents."""
    cleaned = " ".join(value.split()).casefold()
    try:
        dec = Decimal(cleaned)
        if not dec.is_finite() or abs(dec.adjusted()) > 100:
            return cleaned
        return format(dec.normalize(), "f")
    except ArithmeticError:
        return cleaned


def _canonical_numbers(token: str) -> set[str]:
    variants = {token}
    if "," in token:
        variants.add(token.replace(",", ""))
        if token.count(",") == 1 and "." not in token:
            variants.add(token.replace(",", "."))
    out: set[str] = set()
    for variant in variants:
        try:
            out.add(format(Decimal(variant).normalize(), "f"))
        except InvalidOperation:
            continue
    return out


def numbers_in(text: str, *, min_value: int = 10) -> set[str]:
    """Canonical numbers in text, filtering integers below min_value."""
    out: set[str] = set()
    for token in _NUMBER.findall(text):
        if len(token) > MAX_NUMBER_CHARS:
            continue
        for canon in _canonical_numbers(token):
            if "." in canon or int(canon) >= min_value:
                out.add(canon)
    return out


def _pick_candidate(counts: Counter[str], hint_word: str = "") -> str:
    if not counts:
        return ""
    if len(counts) == 1:
        return next(iter(counts))
    if hint_word and hint_word in counts:
        return hint_word
    (first, n1), (_, n2) = counts.most_common(2)
    return first if n1 >= _DOMINANCE_RATIO * n2 else ""


def accepted_name(verbatim: str, text: str, *, hint: str = "") -> str:
    """Expand abbreviated genus/species words using the article text and optional hint."""
    cleaned = _GLUED_ABBREVIATION.sub(r"\1 ", " ".join(verbatim.split()))
    words = cleaned.split()
    hint_words = NEW_NAME.sub("", " ".join(hint.split())).split() if hint else []
    out = list(words)
    for i, word in enumerate(words):
        if not _ABBREVIATED_WORD.fullmatch(word):
            continue
        stem = re.escape(word[:-1])
        after = next((w for w in words[i + 1 :] if w.casefold() not in _QUALIFIERS), "")
        skip = r"(?:(?:cf|aff)\.\s+)?"
        found: Counter[str] = Counter()
        if after and not _ABBREVIATED_WORD.fullmatch(after):
            found = Counter(
                m.group(1)
                for m in re.finditer(rf"\b({stem}[a-z]+)\s+{skip}{re.escape(after)}\b", text)
            )
        if not found and after:
            found = Counter(
                m.group(1)
                for m in re.finditer(
                    rf"\b({stem}[a-z]+)\s+{skip}{re.escape(after.rstrip('.'))}[a-z]*\b", text
                )
            )
        if not found and i > 0:
            found = Counter(
                m.group(1)
                for m in re.finditer(rf"\b{re.escape(out[i - 1])}\s+({stem}[a-z]+)\b", text)
            )
        hint_word = (
            hint_words[i]
            if i < len(hint_words) and not _ABBREVIATED_WORD.fullmatch(hint_words[i])
            else ""
        )
        chosen = _pick_candidate(found, hint_word)
        if not chosen:
            return ""
        out[i] = chosen
    return NEW_NAME.sub("", " ".join(out))


def _taxon_key(record: Record) -> str:
    name = record.get("scientificName", "") or record.get("verbatimScientificName", "")
    return norm_value(NEW_NAME.sub("", " ".join(name.split())))


def _facts(record: Record) -> list[tuple[str, Fact]]:
    taxon = _taxon_key(record)
    return [
        (col, (taxon, col, v)) for col in VALUE_COLUMNS if (v := norm_value(record.get(col, "")))
    ]


def with_taxon_keys(runs: Sequence[Sequence[Record]], text: str) -> list[list[dict[str, str]]]:
    """Attach temporary accepted scientificName so abbreviated and full names vote together."""
    cache: dict[str, str] = {}
    out: list[list[dict[str, str]]] = []
    for run in runs:
        records: list[dict[str, str]] = []
        for record in run:
            verbatim = record.get("verbatimScientificName", "")
            copied = dict(record)
            if verbatim and not copied.get("scientificName"):
                if verbatim not in cache:
                    cache[verbatim] = accepted_name(verbatim, text)
                if cache[verbatim]:
                    copied["scientificName"] = cache[verbatim]
                    copied[TAXON_KEY] = "1"
            records.append(copied)
        out.append(records)
    return out


def drop_taxon_keys(records: Sequence[Record]) -> list[dict[str, str]]:
    """Remove temporary voting keys added by with_taxon_keys."""
    out: list[dict[str, str]] = []
    for record in records:
        kept = dict(record)
        if kept.pop(TAXON_KEY, None):
            kept.pop("scientificName", None)
        out.append(kept)
    return out


def vote_values(runs: Sequence[Sequence[Record]], min_votes: int) -> list[dict[str, str]]:
    """Keep numeric facts supported by at least min_votes sampled runs."""
    if not 1 <= min_votes <= len(runs):
        raise ValueError(f"min_votes must be 1 to {len(runs)}, not {min_votes}")
    counts = [Counter(fact for record in run for _, fact in _facts(record)) for run in runs]
    left: Counter[Fact] = Counter()
    for fact in set().union(*counts):
        votes = sorted((c[fact] for c in counts), reverse=True)
        if votes[min_votes - 1]:
            left[fact] = votes[min_votes - 1]
    out: list[dict[str, str]] = []
    for run in runs:
        for record in run:
            kept = dict(record)
            values = 0
            for col, fact in _facts(record):
                if left[fact] > 0:
                    left[fact] -= 1
                    values += 1
                else:
                    kept[col] = ""
            if values:
                out.append({k: v for k, v in kept.items() if v})
    return out


def _signature(record: Record) -> tuple[str, str, str]:
    value = next((v for c in _MAIN_VALUES if (v := norm_value(record.get(c, "")))), "")
    return _taxon_key(record), norm_value(record.get("verbatimTraitName", "")), value


def vote_context(kept: Sequence[Record], runs: Sequence[Sequence[Record]]) -> list[dict[str, str]]:
    """Set each context column to the majority value among runs matching (taxon, trait, value)."""
    pool: dict[tuple[str, str, str], list[Record]] = defaultdict(list)
    for run in runs:
        for record in run:
            pool[_signature(record)].append(record)
    result: list[dict[str, str]] = []
    for record in kept:
        updated = dict(record)
        same = pool.get(_signature(record), [])
        for col in CONTEXT_COLUMNS:
            counts = Counter(r.get(col, "") for r in same)
            if not counts:
                continue
            best, count = counts.most_common(1)[0]
            if count > counts[record.get(col, "")]:
                if best:
                    updated[col] = best
                else:
                    updated.pop(col, None)
        result.append(updated)
    return result


def consensus_records(
    runs: Sequence[Sequence[Record]],
    article_text: str,
    *,
    min_votes: int,
    context_vote: bool = True,
) -> list[dict[str, str]]:
    """Run full taxon-aligned value voting and optional context voting across sampled runs."""
    if not runs:
        return []
    keyed = with_taxon_keys(runs, article_text)
    kept = vote_values(keyed, min_votes)
    if context_vote and len(runs) > 1:
        kept = vote_context(kept, keyed)
    return drop_taxon_keys(kept)
