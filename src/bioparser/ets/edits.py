"""Apply curator cell overrides on adapter ETS rows."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import ValidationError

from bioparser.ets.models import EtsRow
from bioparser.ets.vocab import match_aggregate, match_basis, match_sex

MAX_EDIT_VALUE_LENGTH: Final = 4000

_ZERO_WIDTH = re.compile(
    "[\u200b\u200c\u200d\ufeff\u2060\u00ad\u034f\u061c\u180e\u17b4\u17b5]"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_LINE_BREAK = re.compile(r"[\r\n\u2028\u2029]")
_INLINE_WS = re.compile(r"\s+")
_LIST_SEPARATOR = " | "

# API and JSON use the EtsRow alias for taxonClass.
_COLUMN_ALIASES: dict[str, str] = {"class": "taxonClass"}

_EDITABLE = frozenset(
    name
    for name in EtsRow.model_fields
    if name not in ("measurementID", "warnings")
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
    cleaned = _INLINE_WS.sub(
        lambda match: _LIST_SEPARATOR if _LINE_BREAK.search(match.group()) else " ",
        cleaned,
    ).strip()
    if len(cleaned) > MAX_EDIT_VALUE_LENGTH or _utf16_len(cleaned) > MAX_EDIT_VALUE_LENGTH:
        raise ValueError(f"{label} must be at most {MAX_EDIT_VALUE_LENGTH} characters")
    return cleaned


@dataclass(frozen=True, slots=True)
class CellEdit:
    observation_index: int
    column: str
    action: Literal["set", "clear", "revert"]
    value: str | None = None


def sanitize_cell_edit(edit: CellEdit) -> CellEdit:
    """Normalize ``set`` values; other actions pass through unchanged."""
    if edit.action != "set" or edit.value is None:
        return edit
    return CellEdit(
        edit.observation_index,
        edit.column,
        edit.action,
        normalize_edit_value(edit.column, edit.value),
    )


@dataclass(frozen=True, slots=True)
class StoredEdit:
    observation_index: int
    column: str
    value: str


def _named_columns_in_warning(code: str) -> frozenset[str]:
    separator = code.find(":")
    if separator < 0:
        return frozenset()
    return frozenset(
        part.strip()
        for part in code[separator + 1 :].split(",")
        if part.strip() != ""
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


def _parse_cell(field: str, raw: str) -> object:
    if field == "aggregateMeasure":
        parsed = match_aggregate(raw.strip())
        if parsed is None:
            raise ValueError("aggregateMeasure must be TRUE or FALSE")
        return parsed
    if field == "basisOfRecord":
        parsed = match_basis(raw.strip())
        if parsed is None:
            raise ValueError("basisOfRecord is not a recognized value")
        return parsed
    if field == "sex":
        parsed = match_sex(raw.strip())
        if parsed is None:
            raise ValueError("sex is not a recognized value")
        return parsed
    return raw


def _apply_value(row: EtsRow, field: str, raw: str) -> EtsRow:
    warnings = _strip_warnings_for_column(row.warnings, _serialize_column(field))
    warnings = _append_hand_edited(warnings, field)
    if raw == "":
        updated = row.model_copy(update={field: None, "warnings": warnings})
    else:
        column = _serialize_column(field)
        raw = normalize_edit_value(column, raw)
        parsed = _parse_cell(field, raw)
        updated = row.model_copy(update={field: parsed, "warnings": warnings})
    try:
        return EtsRow.model_validate(updated)
    except ValidationError as exc:
        raise ValueError("edit would make the row invalid") from exc


def normalize_cell_edit(edit: CellEdit, extractor_rows: list[EtsRow]) -> CellEdit:
    """Drop overrides when the edited value matches extraction."""
    if edit.action not in ("set", "clear"):
        return edit
    field = editable_column(edit.column)
    if field is None:
        return edit
    if edit.observation_index < 0 or edit.observation_index >= len(extractor_rows):
        return edit
    row = extractor_rows[edit.observation_index]
    extracted = _cell_text(row, field)
    if edit.action == "set":
        raw = edit.value or ""
        if field == "aggregateMeasure":
            parsed = match_aggregate(raw.strip())
            if parsed is not None and extracted == ("TRUE" if parsed else "FALSE"):
                return CellEdit(edit.observation_index, edit.column, "revert", None)
        if field == "sex":
            parsed = match_sex(raw.strip())
            if parsed is not None and parsed == extracted:
                return CellEdit(edit.observation_index, edit.column, "revert", None)
        if field == "basisOfRecord":
            parsed = match_basis(raw.strip())
            if parsed is not None and parsed == extracted:
                return CellEdit(edit.observation_index, edit.column, "revert", None)
        if raw == extracted:
            return CellEdit(edit.observation_index, edit.column, "revert", None)
    if edit.action == "clear" and extracted == "":
        return CellEdit(edit.observation_index, edit.column, "revert", None)
    return edit


def normalize_cell_edits(
    batch: list[CellEdit], extractor_rows: list[EtsRow]
) -> list[CellEdit]:
    return [normalize_cell_edit(edit, extractor_rows) for edit in batch]


def project_stored_edits(
    existing: list[StoredEdit], batch: list[CellEdit]
) -> list[StoredEdit]:
    """Apply ``batch`` on top of ``existing`` without touching the database."""
    by_key: dict[tuple[int, str], str] = {
        (edit.observation_index, edit.column): edit.value for edit in existing
    }
    for edit in batch:
        if editable_column(edit.column) is None:
            continue
        column = storage_column_name(edit.column)
        key = (edit.observation_index, column)
        if edit.action == "revert":
            by_key.pop(key, None)
        elif edit.action == "clear":
            by_key[key] = ""
        else:
            by_key[key] = edit.value or ""
    return [
        StoredEdit(observation_index=index, column=column, value=value)
        for (index, column), value in sorted(by_key.items())
    ]


def apply_job_edits(rows: list[EtsRow], edits: list[StoredEdit]) -> list[EtsRow]:
    """Return a copy of ``rows`` with stored overrides applied."""
    if not edits:
        return list(rows)
    by_index: dict[int, dict[str, str]] = {}
    for edit in edits:
        by_index.setdefault(edit.observation_index, {})[_serialize_column(edit.column)] = (
            edit.value
        )
    out: list[EtsRow] = []
    for index, row in enumerate(rows):
        overrides = by_index.get(index)
        if overrides is None:
            out.append(row)
            continue
        current = row
        for column, raw in overrides.items():
            field = editable_column(column)
            if field is None:
                continue
            current = _apply_value(current, field, raw)
        out.append(current)
    return out