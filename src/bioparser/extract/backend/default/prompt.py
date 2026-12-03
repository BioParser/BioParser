"""ets-v6 keyed system prompt and output parser for bioparser-qwen3.5-4b-b4v6."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping
from types import MappingProxyType

Record = dict[str, str]

NO_RECORDS = "no records"
RECORDS_START = "ref"
DITTO = '"'
LIST_SEPARATOR = " | "
LOOP_WINDOW = 40
LOOP_MAX_DISTINCT = 10

MODEL_COLUMNS: tuple[str, ...] = (
    "references",
    "verbatimScientificName",
    "taxonRank",
    "verbatimTraitName",
    "verbatimTraitUnit",
    "individualCount",
    "measurementValue_min",
    "measurementValue_max",
    "dispersion",
    "statisticalMethod",
    "verbatimTraitValue",
    "sex",
    "lifeStage",
    "measurementDeterminedBy",
    "verbatimLocality",
    "associatedReferences",
)

OUTPUT_KEYS: Mapping[str, str] = MappingProxyType(
    {
        "references": "ref",
        "verbatimScientificName": "taxon",
        "taxonRank": "rank",
        "verbatimTraitName": "trait",
        "verbatimTraitUnit": "unit",
        "individualCount": "n",
        "measurementValue_min": "min",
        "measurementValue_max": "max",
        "dispersion": "disp",
        "statisticalMethod": "stat",
        "verbatimTraitValue": "value",
        "sex": "sex",
        "lifeStage": "stage",
        "measurementDeterminedBy": "by",
        "verbatimLocality": "locality",
        "associatedReferences": "source",
    }
)
COLUMN_OF_KEY: Mapping[str, str] = MappingProxyType({k: col for col, k in OUTPUT_KEYS.items()})
DOCUMENT_COLUMNS: tuple[str, ...] = ("references",)
NUMBER_COLUMNS: tuple[str, ...] = (
    "individualCount",
    "measurementValue_min",
    "measurementValue_max",
    "dispersion",
    "verbatimTraitValue",
)
DITTO_READ_COLUMNS: tuple[str, ...] = tuple(
    c for c in MODEL_COLUMNS if c not in NUMBER_COLUMNS and c not in DOCUMENT_COLUMNS
)

SYSTEM_PROMPT = (
    "You are BioParser. Extract every trait measurement reported in the scientific "
    "article (Markdown converted from a PDF) as records.\n\n"
    "Output rules:\n"
    "- One line per record: one taxon, one trait, one reported value group "
    "(e.g. per sex, life stage or locality as reported).\n"
    "- Write each field that has a value as key=value, and separate the fields with one TAB. "
    "Leave out a field when the article does not state it. Use the keys in this order:\n"
    "ref taxon rank trait unit n min max disp stat value sex stage by locality source\n"
    "- Never put a TAB or a line break inside a value.\n"
    "- Write ref on the first line only. When taxon, trait, by, locality, source has the same "
    'value as in the line above, write key=". Write all the other fields in full on each line.\n'
    '- A long article comes in parts, for example <article part="2/5">. A part after the first '
    "starts with the title and the authors of the article, then [...]. A part can then have "
    "<definitions>: sentences from other parts that define the abbreviations of this part. "
    "Extract only the measurements in this part, not in <definitions>. If this part has no "
    "measurements, write only: no records\n"
    "- Output only the records: no Markdown, no code fences, no comments.\n\n"
    "Keys:\n"
    '- ref (references): Harvard citation of this article in Google Scholar "Cite > Harvard" '
    'style, e.g. "Abi-Said, M.R. and El Haddad, E., 2023. The first documented record of Acomys '
    "dimidiatus (Cretzschmar, 1826), Eastern Spiny Mouse (Rodentia, Muridae) from Lebanon. "
    'Check List, 19(6), pp.1061-1064." Write it on the first data row only.\n'
    "- taxon (verbatimScientificName): full scientific name of the measured taxon. Expand "
    'abbreviated genus names (e.g. "H. sapiens" -> "Homo sapiens").\n'
    "- rank (taxonRank): Genus (one word: Canis), Species (two words: Canis lupus) or Subspecies "
    "(three words: Canis lupus familiaris); for higher taxa by suffix: -oidea Superfamily, "
    "-idae Family, -inae Subfamily, -ini Tribe.\n"
    "- trait (verbatimTraitName): trait name as written. If the article defines the abbreviation "
    "of a table (also in <definitions>), write the definition as the article writes it, e.g. "
    '"Head and body length (HB)" or "HB - head and body length".\n'
    "- unit (verbatimTraitUnit): unit as written, e.g. mm, g, kHz. UNITLESS for a number without "
    "a unit (e.g. a ratio), NA for a trait without a number (e.g. a guild).\n"
    "- n (individualCount): number of individuals the value is based on (n).\n"
    "- min (measurementValue_min): minimum of the reported range.\n"
    "- max (measurementValue_max): maximum of the reported range.\n"
    "- disp (dispersion): the variation value, e.g. the SD or SE number.\n"
    "- stat (statisticalMethod): type of the dispersion value: SD or SE, only with disp and if "
    "the article states it.\n"
    "- value (verbatimTraitValue): the reported value (usually the mean), as written.\n"
    "- sex (sex): Male, Female, Mixed or Unknown.\n"
    "- stage (lifeStage): e.g. Adult, Juvenile, Subadult.\n"
    "- by (measurementDeterminedBy): who took the measurement, if stated.\n"
    "- locality (verbatimLocality): sampling locality as written.\n"
    '- source (associatedReferences): the source the article cites for this value (e.g. "Darwin '
    'et al., 1830"); "Original study" when the article reports its own measurement.'
)

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_ZERO_WIDTH = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
_LINE_BREAK = re.compile(r"[\r\n\u2028\u2029]")
_INLINE_WS = re.compile(r"\s+")
_FENCE = re.compile(r"^\s*```")


def _strip_think_blocks(text: str) -> str:
    """Remove ``<think>...</think>`` spans in linear time without regex backtracking."""
    if "<think>" not in text:
        return text
    parts: list[str] = []
    pos = 0
    while True:
        start = text.find("<think>", pos)
        if start == -1:
            parts.append(text[pos:])
            break
        end = text.find("</think>", start + len("<think>"))
        if end == -1:
            parts.append(text[pos:])
            break
        parts.append(text[pos:start])
        pos = end + len("</think>")
    return "".join(parts)


def normalize_cell(value: str | None) -> str:
    """Normalize a single record field to NFC single-line text without control chars."""
    if not value:
        return ""
    cleaned = _ZERO_WIDTH.sub("", _CONTROL.sub("", unicodedata.normalize("NFC", value))).strip()
    return _INLINE_WS.sub(
        lambda m: LIST_SEPARATOR if _LINE_BREAK.search(m.group()) else " ", cleaned
    ).strip()


def stop_loop(text: str) -> tuple[str, bool]:
    """Truncate output when a sliding window collapses into a repetition loop."""
    lines = text.split("\n")
    window: list[str] = []
    counts: Counter[str] = Counter()
    for idx, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        window.append(stripped)
        counts[stripped] += 1
        if len(window) > LOOP_WINDOW:
            old = window.pop(0)
            counts[old] -= 1
            if counts[old] == 0:
                del counts[old]
        if len(window) == LOOP_WINDOW and len(counts) <= LOOP_MAX_DISTINCT:
            return "\n".join(lines[:idx]), True
    return text, False


def parse_model_text(text: str, *, complete: bool = True, dedupe: bool = True) -> list[Record]:
    """Parse keyed b4v6 output into MODEL_COLUMNS dicts."""
    text = _strip_think_blocks(text)
    if "<think>" in text:
        text = text.split("<think>", 1)[0]
    lines = [line.rstrip("\r") for line in text.split("\n")]
    if not complete and lines and lines[-1].strip():
        lines.pop()

    records: list[Record] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or _FENCE.match(line) or stripped.casefold() == NO_RECORDS:
            continue
        pairs: list[tuple[str, str]] = []
        for field_text in line.split("\t"):
            key, sep, val = field_text.partition("=")
            if sep:
                pairs.append((key, val))
        if not pairs:
            continue
        rec = dict.fromkeys(MODEL_COLUMNS, "")
        known = False
        for key, val in pairs:
            col = COLUMN_OF_KEY.get(key.strip())
            if col is None:
                continue
            rec[col] = normalize_cell(val)
            known = known or bool(rec[col])
        if known:
            records.append(rec)

    last_doc: dict[str, str] = {}
    above: dict[str, str] = {}
    for rec in records:
        for col in DOCUMENT_COLUMNS:
            if rec[col]:
                last_doc[col] = rec[col]
            elif col in last_doc:
                rec[col] = last_doc[col]
        for col in DITTO_READ_COLUMNS:
            if rec[col] == DITTO:
                rec[col] = above.get(col, "")
            above[col] = rec[col]

    if not dedupe:
        return records
    unique: list[Record] = []
    seen: set[tuple[str, ...]] = set()
    for rec in records:
        key_tuple = tuple(rec[c] for c in MODEL_COLUMNS)
        if key_tuple not in seen:
            seen.add(key_tuple)
            unique.append(rec)
    return unique
