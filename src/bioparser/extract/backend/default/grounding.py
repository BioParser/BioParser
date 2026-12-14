"""Ground refined b4v6 records into verified BioParser Observations."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from bioparser.ets.numbers import normalize_decimal_text
from bioparser.extract.backend.default.linker import (
    ArtifactIndex,
    TextSource,
    index_artifact,
    link_records,
)
from bioparser.extract.backend.default.postprocess import (
    STAGE_PATTERNS,
    refine_linked_items,
    trait_name_parts,
)
from bioparser.extract.backend.default.table_grid import (
    LinkedItem,
    first_value_row,
    name_pattern,
    value_cells,
)
from bioparser.extract.models import (
    Citation,
    CitationOrCorrection,
    CitationOrInterpretation,
    Correction,
    Interpretation,
    Observation,
    TextRange,
)
from bioparser.parser.models import ParserArtifact

_NUMBER_TOKEN = re.compile(r"(?<!\d)[-−]?\d+(?:[.,]\d+)*")
_UNIT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "mm": ("mm", "millimeters", "millimetres", "millimeter", "millimetre"),
    "cm": ("cm", "centimeters", "centimetres", "centimeter", "centimetre"),
    "m": ("m", "meters", "metres", "meter", "metre"),
    "g": ("g", "grams", "gram", "gr", "gms"),
    "kg": ("kg", "kilograms", "kilogram"),
    "mg": ("mg", "milligrams", "milligram"),
    "khz": ("khz", "kilohertz"),
    "hz": ("hz", "hertz"),
    "ms": ("ms", "milliseconds", "millisecond"),
}
_STAT_SYNONYMS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:standard deviations?|S\.D\.|SD)\b", re.IGNORECASE), "SD"),
    (
        re.compile(
            r"\b(?:standard errors?(?: of the mean)?|S\.E\.M\.|S\.E\.|SEM|SE)\b", re.IGNORECASE
        ),
        "SE",
    ),
)
_SEX_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:both sexes|sexes (?:combined|pooled))\b", re.IGNORECASE), ""),
    (re.compile(r"\bfemales?\b|♀♀?|(?<!\w)fem\.(?!\w)|(?<!\w)F(?!\w)", re.IGNORECASE), "female"),
    (re.compile(r"(?<!fe)\bmales?\b|♂♂?|(?<!\w)M(?!\w)", re.IGNORECASE), "male"),
    (re.compile(r"\bunknown\b", re.IGNORECASE), "unknown"),
)
_STAGE_VOCAB_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (pat, label.casefold()) for pat, label in STAGE_PATTERNS
)


def _same_token_char(a: str, b: str) -> bool:
    return (a.isalpha() and b.isalpha()) or (a.isdigit() and b.isdigit())


def _bounded(text: str, start: int, end: int) -> bool:
    left_ok = start == 0 or not _same_token_char(text[start - 1], text[start])
    right_ok = end == len(text) or not _same_token_char(text[end - 1], text[end])
    return left_ok and right_ok


def _make_citation(source: TextSource, start: int, end: int) -> Citation:
    block_id, text, offset, row, col = source
    return Citation(
        text=text[start:end],
        evidence=[
            TextRange(
                block_id=block_id, start=offset + start, end=offset + end, row=row, column=col
            )
        ],
    )


def _cite_text(needle: str, sources: Sequence[TextSource]) -> Citation | None:
    needle = needle.strip()
    if not needle:
        return None
    for ignore_case in (False, True):
        q = needle.casefold() if ignore_case else needle
        for source in sources:
            raw = source[1]
            hay = raw.casefold() if ignore_case else raw
            if ignore_case and (len(hay) != len(raw) or len(q) != len(needle)):
                for m in re.finditer(re.escape(needle), raw, re.IGNORECASE):
                    if _bounded(raw, m.start(), m.end()):
                        return _make_citation(source, m.start(), m.end())
                continue
            pos = 0
            while (idx := hay.find(q, pos)) >= 0:
                if _bounded(raw, idx, idx + len(needle)):
                    return _make_citation(source, idx, idx + len(needle))
                pos = idx + 1
    words = needle.split()
    if len(words) > 1:
        ws_pattern = r"\s+".join(re.escape(w) for w in words)
        for flags in (0, re.IGNORECASE):
            regex = re.compile(ws_pattern, flags)
            for source in sources:
                for m in regex.finditer(source[1]):
                    if _bounded(source[1], m.start(), m.end()):
                        return _make_citation(source, m.start(), m.end())
    return None


def _cite_taxon(needle: str, sources: Sequence[TextSource]) -> Citation | None:
    cited = _cite_text(needle, sources)
    if cited is not None:
        return cited
    pat = name_pattern(needle)
    if pat is None:
        return None
    for source in sources:
        if m := pat.search(source[1]):
            return _make_citation(source, m.start(), m.end())
    return None


_MAX_DECIMAL_TOKEN_LEN = 64
_MAX_DECIMAL_EXPONENT = 100
_MAX_REFERENCE_LEN = 300
_MAX_REFERENCE_TOKENS = 24


@lru_cache(maxsize=256)
def _flex_reference_pattern(tokens: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"[^\w\n]{0,5}".join(re.escape(t) for t in tokens), re.IGNORECASE)


_THOUSANDS_GROUPED = re.compile(r"^[+-]?[1-9]\d{0,2}(?:,\d{3})+$", re.ASCII)


def _canon_decimal(token: str) -> str | None:
    if len(token) > _MAX_DECIMAL_TOKEN_LEN or "_" in token:
        return None
    token = token.replace("−", "-")
    if token.count(",") > 1 or "." in token or _THOUSANDS_GROUPED.fullmatch(token):
        cleaned = token.replace(",", "")
    else:
        cleaned = token.replace(",", ".")
    try:
        dec = Decimal(cleaned)
        if not dec.is_finite() or abs(dec.adjusted()) > _MAX_DECIMAL_EXPONENT:
            return None
        return format(dec.normalize(), "f")
    except (InvalidOperation, ArithmeticError):
        return None


def _cite_number(value: str, sources: Sequence[TextSource]) -> Citation | None:
    target = _canon_decimal(value.strip())
    if target is None:
        return _cite_text(value, sources)
    for source in sources:
        for m in _NUMBER_TOKEN.finditer(source[1]):
            if _canon_decimal(m.group(0)) == target:
                return _make_citation(source, m.start(), m.end())
    return _cite_text(value, sources)


def _cite_or_interpret_number(
    value: str, sources: Sequence[TextSource], anchor: Citation
) -> CitationOrInterpretation | None:
    value = value.strip()
    if not value:
        return None
    cited = _cite_number(value, sources)
    return cited if cited is not None else Interpretation(value=value, passage=anchor)


def _cite_or_interpret_decimal(
    value: str, sources: Sequence[TextSource], anchor: Citation
) -> CitationOrInterpretation | None:
    """Cite a standardized decimal column (min, max, dispersion), normalizing decimal commas."""
    value = value.strip()
    if not value:
        return None
    cited = _cite_number(value, sources)
    if cited is not None:
        normalized = normalize_decimal_text(cited.text)
        if normalized != cited.text:
            return Interpretation(value=normalized, passage=cited)
        return cited
    return Interpretation(value=normalize_decimal_text(value), passage=anchor)


def _cite_unit(
    value: str, sources: Sequence[TextSource]
) -> tuple[Citation | None, Interpretation | None]:
    """Cite the printed unit, and keep a normalized synonym as a separate reading.

    The model often writes ``mm`` when the paper prints ``millimetres``. The
    citation is the printed token. The interpretation is the model's unit, and
    only when that printed synonym is found in the text.
    """
    value = value.strip()
    if not value:
        return None, None
    if cited := _cite_text(value, sources):
        return cited, None
    for syn in _UNIT_SYNONYMS.get(value.casefold(), ()):
        if syn != value.casefold() and (cited := _cite_text(syn, sources)):
            return cited, Interpretation(value=value, passage=cited)
    return None, None


def _cite_statistical_method(
    value: str, sources: Sequence[TextSource]
) -> CitationOrCorrection | None:
    """Cite statisticalMethod directly or via a printed synonym ('SD' <-> 'standard deviation')."""
    value = value.strip()
    if not value:
        return None
    if cited := _cite_text(value, sources):
        return cited
    want_upper = value.upper()
    for pat, canon in _STAT_SYNONYMS:
        if want_upper == canon or pat.fullmatch(value):
            for source in sources:
                if m := pat.search(source[1]):
                    cited = _make_citation(source, m.start(), m.end())
                    return Correction(
                        citation=cited,
                        interpretation=Interpretation(value=value, passage=cited),
                    )
    return None


def _cite_reference(value: str, sources: Sequence[TextSource]) -> CitationOrCorrection | None:
    """Cite an external reference directly or with flexible punctuation ('et al., 2020' <-> 'et al. (2020)')."""
    value = value.strip()
    if not value:
        return None
    if cited := _cite_text(value, sources):
        return cited
    if len(value) <= _MAX_REFERENCE_LEN:
        tokens = re.findall(r"[A-Za-z0-9]+", value)
        if 2 <= len(tokens) <= _MAX_REFERENCE_TOKENS:
            flex = _flex_reference_pattern(tuple(tokens))
            for source in sources:
                if (m := flex.search(source[1])) and _bounded(source[1], m.start(), m.end()):
                    start, end = m.start(), m.end()
                    matched = source[1][start:end]
                    if (
                        matched.count("(") > matched.count(")")
                        and end < len(source[1])
                        and source[1][end] == ")"
                    ):
                        end += 1
                    return _make_citation(source, start, end)
    return None


def _cite_vocab(
    value: str,
    sources: Sequence[TextSource],
    patterns: Sequence[tuple[re.Pattern[str], str]],
) -> CitationOrCorrection | None:
    value = value.strip()
    if not value:
        return None
    want = value.casefold()
    for source in sources:
        for pat, canonical in patterns:
            if m := pat.search(source[1]):
                if want == "mixed" and canonical:
                    continue
                if (canonical and want in (canonical, f"{canonical}s")) or want == "mixed":
                    cited = _make_citation(source, m.start(), m.end())
                    if canonical and cited.text.casefold() != canonical:
                        return Correction(
                            citation=cited,
                            interpretation=Interpretation(value=canonical, passage=cited),
                        )
                    return cited
    return _cite_text(value, sources)


def _item_sources(
    item: LinkedItem, index: ArtifactIndex
) -> tuple[list[TextSource], list[TextSource], list[TextSource], Citation | None]:
    """Return (value_sources, local_sources, doc_sources, anchor_passage)."""
    if item.table_id is not None and item.cells:
        grid = index.grids[item.table_id]
        val_srcs: list[TextSource] = []
        seen: set[tuple[int, int]] = set()
        for r, c in item.cells:
            ar, ac = grid.anchor_at(r, c)
            if ar >= 0 and (ar, ac) not in seen and grid.text_at(r, c):
                seen.add((ar, ac))
                val_srcs.append((grid.block_id, grid.text_at(r, c), 0, ar, ac))
        label_srcs: list[TextSource] = []
        seen_ext: set[tuple[str, int, int]] = set()
        top = first_value_row(grid)
        for r, c in value_cells(item.record, grid, item.cells):
            for parent_block_id, h_row in grid.inherited_headers:
                if c < len(h_row):
                    hc = h_row[c]
                    ext_key = (parent_block_id, hc.anchor_row, hc.anchor_col)
                    if hc.anchor_row >= 0 and ext_key not in seen_ext and hc.text:
                        seen_ext.add(ext_key)
                        label_srcs.append(
                            (parent_block_id, hc.text, 0, hc.anchor_row, hc.anchor_col)
                        )
            for hr in range(min(top, r)):
                ar, ac = grid.anchor_at(hr, c)
                if ar >= 0 and (ar, ac) not in seen and grid.text_at(hr, c):
                    seen.add((ar, ac))
                    label_srcs.append((grid.block_id, grid.text_at(hr, c), 0, ar, ac))
            for lc in range(c):
                ar, ac = grid.anchor_at(r, lc)
                if ar >= 0 and (ar, ac) not in seen and grid.text_at(r, lc):
                    seen.add((ar, ac))
                    label_srcs.append((grid.block_id, grid.text_at(r, lc), 0, ar, ac))
        extra_srcs: list[TextSource] = []
        if grid.caption and grid.caption_block_id is not None:
            extra_srcs.append((grid.caption_block_id, grid.caption, 0, None, None))
        for fn_id, fn_text in grid.footnotes:
            extra_srcs.append((fn_id, fn_text, 0, None, None))
        anchor = _make_citation(val_srcs[0], 0, len(val_srcs[0][1])) if val_srcs else None
        return val_srcs, [*val_srcs, *label_srcs, *extra_srcs], index.text_sources, anchor
    if item.sentence:
        src: TextSource = (item.block_id, item.sentence, item.sentence_start, None, None)
        anchor = _make_citation(src, 0, len(item.sentence))
        return [src], [src], index.text_sources, anchor
    return [], [], index.text_sources, None


def _cite_trait(
    item: LinkedItem,
    local: Sequence[TextSource],
    doc: Sequence[TextSource],
    index: ArtifactIndex,
) -> Citation | None:
    """Cite verbatimTraitName from local evidence, document text, or table sources.

    Do not overwrite an ungrounded model trait name with an unrelated nearby table cell
    (e.g. an author header or bare unit); `_to_observation` preserves it as an `Interpretation`
    anchored to the grounded value passage instead.
    """
    candidates = trait_name_parts(item.record.get("verbatimTraitName", ""))
    for cand in candidates:
        if cited := _cite_text(cand, local):
            return cited
    for cand in candidates:
        if cited := _cite_text(cand, doc):
            return cited
    for cand in candidates:
        if cited := _cite_text(cand, index.table_sources):
            return cited
    return None


def _to_observation(item: LinkedItem, index: ArtifactIndex) -> Observation | None:
    val_srcs, local_srcs, doc_srcs, anchor = _item_sources(item, index)
    if anchor is None:
        return None
    rec = item.record
    raw_val = rec.get("verbatimTraitValue", "").strip()
    val = _cite_number(raw_val, val_srcs) if raw_val else None
    if val is None and raw_val:
        val = _cite_text(raw_val, val_srcs)
    vmin = _cite_or_interpret_decimal(rec.get("measurementValue_min", ""), val_srcs, anchor)
    vmax = _cite_or_interpret_decimal(rec.get("measurementValue_max", ""), val_srcs, anchor)
    if val is None and vmin is None and vmax is None:
        return None
    cited_trait = _cite_trait(item, local_srcs, doc_srcs, index)
    raw_trait = rec.get("verbatimTraitName", "").strip()
    trait: CitationOrInterpretation | None = cited_trait
    if trait is None:
        if not raw_trait:
            return None
        trait = Interpretation(value=raw_trait, passage=anchor)
    trait_passage = cited_trait if cited_trait is not None else anchor
    trait_name_raw = rec.get("traitName", "").strip()
    trait_name = (
        Interpretation(value=trait_name_raw, passage=trait_passage) if trait_name_raw else None
    )

    all_srcs = [*local_srcs, *doc_srcs, *index.table_sources]
    verbatim_unit, trait_unit = _cite_unit(rec.get("verbatimTraitUnit", ""), all_srcs)
    raw_verbatim_taxon = rec.get("verbatimScientificName", "").strip()
    verbatim_taxon = _cite_taxon(raw_verbatim_taxon, all_srcs)
    sci_name_raw = rec.get("scientificName", "").strip()
    if (
        not sci_name_raw
        and verbatim_taxon is not None
        and raw_verbatim_taxon
        and re.match(r"^[A-Z][a-z]{2,}\b", raw_verbatim_taxon)
    ):
        sci_name_raw = raw_verbatim_taxon
    sci_name = (
        Interpretation(value=sci_name_raw, passage=verbatim_taxon or anchor)
        if sci_name_raw
        else None
    )
    sex = _cite_vocab(rec.get("sex", ""), local_srcs, _SEX_PATTERNS) or _cite_vocab(
        rec.get("sex", ""), doc_srcs, _SEX_PATTERNS
    )
    stage = _cite_vocab(rec.get("lifeStage", ""), local_srcs, _STAGE_VOCAB_PATTERNS) or _cite_vocab(
        rec.get("lifeStage", ""), doc_srcs, _STAGE_VOCAB_PATTERNS
    )
    return Observation(
        traitName=trait_name,
        verbatimTraitName=trait,
        verbatimScientificName=verbatim_taxon,
        scientificName=sci_name,
        verbatimTraitValue=val,
        traitUnit=trait_unit,
        verbatimTraitUnit=verbatim_unit,
        sex=sex,
        lifeStage=stage,
        measurementDeterminedBy=_cite_text(rec.get("measurementDeterminedBy", ""), all_srcs),
        statisticalMethod=_cite_statistical_method(rec.get("statisticalMethod", ""), all_srcs),
        individualCount=_cite_or_interpret_number(
            rec.get("individualCount", ""), local_srcs, anchor
        ),
        dispersion=_cite_or_interpret_decimal(rec.get("dispersion", ""), val_srcs, anchor),
        measurementValueMin=vmin,
        measurementValueMax=vmax,
        verbatimLocality=_cite_text(rec.get("verbatimLocality", ""), all_srcs),
        references=_cite_reference(rec.get("associatedReferences", ""), all_srcs),
    )


def ground_records(
    artifact: ParserArtifact,
    records: Sequence[Mapping[str, str]],
    *,
    index: ArtifactIndex | None = None,
) -> list[Observation]:
    """Link, post-process, and ground b4v6 records into verified BioParser Observations."""
    if not records:
        return []
    resolved_index = index if index is not None else index_artifact(artifact)
    linked = link_records(records, resolved_index)
    refined = refine_linked_items(linked, resolved_index.grids, resolved_index.full_text)
    observations: list[Observation] = []
    for item in refined:
        obs = _to_observation(item, resolved_index)
        if obs is not None:
            observations.append(obs)
    return observations
