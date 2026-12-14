"""Apply curator cell overrides on adapter ETS rows."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from typing import Final

from bioparser.ets.assess import assess_edited_warnings
from bioparser.ets.models import EtsRow
from bioparser.ets.vocab import match_aggregate, match_basis, match_sex

MAX_EDIT_VALUE_LENGTH: Final = 4000
MAX_PATCH_ETS_EDITS: Final = 1000

_ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\ufeff\u2060\u00ad\u034f\u061c\u180e\u17b4\u17b5]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_LINE_BREAK = re.compile(r"[\r\n\u2028\u2029]")
_INLINE_WS = re.compile(r"\s+")
_LIST_SEPARATOR = " | "

# API and JSON use the EtsRow alias for taxonClass.
_COLUMN_ALIASES: dict[str, str] = {"class": "taxonClass"}

_EDITABLE = frozenset(
    name for name in EtsRow.model_fields if name not in ("measurementID", "warnings")
)
MAX_EDIT_COLUMN_LENGTH: Final = max(
    len("class"),
    *(len(name) for name in _COLUMN_ALIASES),
    *(len(name) for name in _EDITABLE),
)


def editable_column(name: str) -> str | None:
    """Return the EtsRow field name when ``name`` is editable, else None."""
    field = _COLUMN_ALIASES.get(name, name)
    if field not in _EDITABLE:
        return None
    return field


def _utf16_len(value: str) -> int:
    return sum(2 if ord(char) > 0xFFFF else 1 for char in value)


def _edit_column_label(column: str) -> str:
    field = editable_column(column)
    if field is None:
        return column
    return _serialize_column(field)


def normalize_edit_value(column: str, value: str) -> str:
    """Return NFC single-line text without control chars, within length limits."""
    label = _edit_column_label(column)
    if len(value) > MAX_EDIT_VALUE_LENGTH:
        raise ValueError(f"{label} must be at most {MAX_EDIT_VALUE_LENGTH} characters")
    cleaned = _ZERO_WIDTH.sub(
        "",
        _CONTROL.sub("", unicodedata.normalize("NFC", value)),
    )
    segments: list[str] = []
    for segment in _LINE_BREAK.split(cleaned):
        part = _INLINE_WS.sub(" ", segment).strip()
        if part != "":
            segments.append(part)
    cleaned = _LIST_SEPARATOR.join(segments)
    if len(cleaned) > MAX_EDIT_VALUE_LENGTH or _utf16_len(cleaned) > MAX_EDIT_VALUE_LENGTH:
        raise ValueError(f"{label} must be at most {MAX_EDIT_VALUE_LENGTH} characters")
    return cleaned


@dataclass(frozen=True, slots=True)
class CellEdit:
    """One PATCH change. ``value is None`` drops the stored override."""

    observation_index: int
    column: str
    value: str | None


@dataclass(frozen=True, slots=True)
class StoredEdit:
    observation_index: int
    column: str
    value: str


def sanitize_cell_edit(edit: CellEdit) -> CellEdit:
    """Normalize non-null cell text; drop and clear pass through unchanged."""
    if edit.value is None:
        return edit
    return CellEdit(
        edit.observation_index,
        edit.column,
        normalize_edit_value(edit.column, edit.value),
    )


def _named_columns_in_warning(code: str) -> frozenset[str]:
    separator = code.find(":")
    if separator < 0:
        return frozenset()
    return frozenset(
        part.strip() for part in code[separator + 1 :].split(",") if part.strip() != ""
    )


def _warning_names_column(code: str, column: str) -> bool:
    """True when ``code`` names ``column`` (ETS JSON name, e.g. ``class``)."""
    field = editable_column(column)
    if field is None:
        return False
    named = _named_columns_in_warning(code)
    return column in named or field in named


def _strip_warnings_for_column(warnings: str, column: str) -> str:
    if warnings == "":
        return ""
    kept = [
        part
        for part in (piece.strip() for piece in warnings.split("|"))
        if part != "" and not _warning_names_column(part, column)
    ]
    return " | ".join(kept)


def _hand_edited_code(json_column: str) -> str:
    return f"hand_edited:{json_column}"


def _append_hand_edited(warnings: str, field: str) -> str:
    code = _hand_edited_code(_serialize_column(field))
    parts = [piece.strip() for piece in warnings.split("|") if piece.strip() != ""]
    if code in parts:
        return " | ".join(parts)
    parts.append(code)
    return " | ".join(parts)


def _cell_text(row: EtsRow, field: str) -> str:
    value = getattr(row, field)
    if value is None:
        return ""
    if field == "aggregateMeasure":
        folded = str(value).strip().upper()
        if folded in ("TRUE", "FALSE"):
            return folded
        return "TRUE" if value else "FALSE"
    return str(value)


def _serialize_column(field: str) -> str:
    if field == "taxonClass":
        return "class"
    return field


def storage_column_name(column: str) -> str:
    """Column name as stored in ``job_ets_edits``."""
    field = editable_column(column)
    if field is None:
        return column
    return _serialize_column(field)


def validate_cell_edits(edits: list[CellEdit], *, row_count: int) -> None:
    """Raise ``ValueError`` when an edit targets an invalid row or column."""
    for edit in edits:
        if edit.observation_index < 0 or edit.observation_index >= row_count:
            raise ValueError("observation_index out of range")
        if editable_column(edit.column) is None:
            raise ValueError("column is not editable")


def validate_new_cell_values(edits: list[CellEdit], *, already_sanitized: bool = False) -> None:
    """Reject new PATCH values that fail closed-vocabulary or normalization rules."""
    for edit in edits:
        if edit.value is None or edit.value == "":
            continue
        field = editable_column(edit.column)
        if field is None:
            continue
        column = _serialize_column(field)
        normalized = edit.value if already_sanitized else normalize_edit_value(column, edit.value)
        _parse_cell(field, normalized)


def _parse_cell(field: str, raw: str) -> str:
    if field == "aggregateMeasure":
        aggregate = match_aggregate(raw.strip())
        if aggregate is None:
            raise ValueError("aggregateMeasure must be TRUE or FALSE")
        return "TRUE" if aggregate else "FALSE"
    if field == "basisOfRecord":
        basis = match_basis(raw.strip())
        if basis is None:
            raise ValueError("basisOfRecord is not a recognized value")
        return basis
    if field == "sex":
        sex = match_sex(raw.strip())
        if sex is None:
            raise ValueError("sex is not a recognized value")
        return sex
    return raw


def _append_warning_code(warnings: str, code: str) -> str:
    parts = [piece.strip() for piece in warnings.split("|") if piece.strip() != ""]
    if code not in parts:
        parts.append(code)
    return " | ".join(parts)


def _invalid_hand_edit_code(json_column: str) -> str:
    return f"invalid_hand_edit:{json_column}"


def _apply_value(row: EtsRow, field: str, raw: str, *, already_sanitized: bool = False) -> EtsRow:
    column = _serialize_column(field)
    warnings = _strip_warnings_for_column(row.warnings, column)
    if raw == "":
        warnings = _append_hand_edited(warnings, field)
        return row.model_copy(update={field: None, "warnings": warnings})
    normalized = raw if already_sanitized else normalize_edit_value(column, raw)
    try:
        parsed = _parse_cell(field, normalized)
    except ValueError:
        if field in ("sex", "basisOfRecord", "aggregateMeasure"):
            warnings = _append_warning_code(warnings, _invalid_hand_edit_code(column))
            return row.model_copy(update={"warnings": warnings})
        raise
    warnings = _append_hand_edited(warnings, field)
    return row.model_copy(update={field: parsed, "warnings": warnings})


def _matches_extraction(field: str, raw: str, extracted: str) -> bool:
    if field == "aggregateMeasure":
        aggregate = match_aggregate(raw.strip())
        if aggregate is not None and extracted == ("TRUE" if aggregate else "FALSE"):
            return True
    elif field == "sex":
        sex = match_sex(raw.strip())
        if sex is not None and sex == extracted:
            return True
    elif field == "basisOfRecord":
        basis = match_basis(raw.strip())
        if basis is not None and basis == extracted:
            return True
    return raw == extracted


def normalize_cell_edit(edit: CellEdit, extractor_rows: list[EtsRow]) -> CellEdit:
    """Drop overrides when the edited value matches extraction."""
    if edit.value is None:
        return edit
    field = editable_column(edit.column)
    if field is None:
        return edit
    if edit.observation_index < 0 or edit.observation_index >= len(extractor_rows):
        return edit
    row = extractor_rows[edit.observation_index]
    extracted = _cell_text(row, field)
    if _matches_extraction(field, edit.value, extracted):
        return CellEdit(edit.observation_index, edit.column, None)
    return edit


def normalize_cell_edits(batch: list[CellEdit], extractor_rows: list[EtsRow]) -> list[CellEdit]:
    return [normalize_cell_edit(edit, extractor_rows) for edit in batch]


def project_stored_edits(existing: list[StoredEdit], batch: list[CellEdit]) -> list[StoredEdit]:
    """Apply ``batch`` on top of ``existing`` without touching the database."""
    by_key: dict[tuple[int, str], str] = {
        (edit.observation_index, edit.column): edit.value for edit in existing
    }
    for edit in batch:
        if editable_column(edit.column) is None:
            continue
        column = storage_column_name(edit.column)
        key = (edit.observation_index, column)
        if edit.value is None:
            by_key.pop(key, None)
        else:
            by_key[key] = edit.value
    return [
        StoredEdit(observation_index=index, column=column, value=value)
        for (index, column), value in sorted(by_key.items())
    ]


def _reassess_edited_row(row: EtsRow, edited_fields: set[str]) -> EtsRow:
    """Re-run ETS numeric/date/coordinate/range checks on curator-edited fields."""
    if not edited_fields:
        return row
    warnings = row.warnings
    if "eventDate" in edited_fields:
        # Clear stale date_mismatch warnings against the previous eventDate before re-checking.
        kept = [
            part
            for part in (piece.strip() for piece in warnings.split("|"))
            if part != "" and not part.startswith("date_mismatch:")
        ]
        warnings = " | ".join(kept)
    row_values = {
        name: _cell_text(row, name) or None
        for name in (
            "individualCount",
            "age",
            "elevation",
            "dispersion",
            "measurementValue_min",
            "measurementValue_max",
            "year",
            "month",
            "day",
            "eventDate",
            "measurementDeterminedDate",
            "decimalLongitude",
            "decimalLatitude",
            "countryCode",
        )
    }
    for code in assess_edited_warnings(row_values, edited_fields):
        warnings = _append_warning_code(warnings, code)
    return row.model_copy(update={"warnings": warnings})


def apply_job_edits(
    rows: list[EtsRow],
    edits: list[StoredEdit],
    *,
    already_sanitized: bool = False,
    sanitized_keys: Collection[tuple[int, str]] | None = None,
) -> list[EtsRow]:
    """Return a copy of ``rows`` with stored overrides applied."""
    if not edits:
        return list(rows)
    known_sanitized = frozenset(sanitized_keys) if sanitized_keys else frozenset()
    by_index: dict[int, dict[str, str]] = {}
    for edit in edits:
        by_index.setdefault(edit.observation_index, {})[_serialize_column(edit.column)] = edit.value
    out: list[EtsRow] = []
    for index, row in enumerate(rows):
        overrides = by_index.get(index)
        if overrides is None:
            out.append(row)
            continue
        current = row
        edited_fields: set[str] = set()
        for column, raw in overrides.items():
            field = editable_column(column)
            if field is None:
                continue
            cell_sanitized = already_sanitized or (index, column) in known_sanitized
            current = _apply_value(current, field, raw, already_sanitized=cell_sanitized)
            edited_fields.add(field)
        current = _reassess_edited_row(current, edited_fields)
        out.append(current)
    return out
