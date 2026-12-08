"""Persisted curator edits for a job's ETS rows.

Curator edits live in a separate mutable artifact (``jobs/<job_id>/ets-edits``)
keyed by 1-based ``measurementID`` so the original immutable extraction artifact
and its PDF evidence spans stay untouched.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

from bioparser.ets.adapter import EtsResult
from bioparser.ets.models import EtsRow

ETS_EDITS_SCHEMA_VERSION: Final = "1"
# Matched to HTML input/textarea maxLength (UTF-16 code units) so client and server agree
# on non-BMP characters (same convention as MAX_TITLE_UTF16_UNITS in uploads.py).
MAX_EDIT_VALUE_LENGTH: Final = 4000


def _utf16_len(value: str) -> int:
    return len(value.encode("utf-16-le", "surrogatepass")) // 2


# The 19 row-level curator/measurement columns from docs/annotation.md.
# Must stay in sync with ANNOTATION_COLUMNS in frontend/src/results/fields.ts.
EditableEtsColumn = Literal[
    "verbatimTraitName",
    "scientificName",
    "verbatimScientificName",
    "verbatimTraitValue",
    "verbatimTraitUnit",
    "taxonRank",
    "sex",
    "lifeStage",
    "measurementMethod",
    "measurementRemarks",
    "measurementDeterminedBy",
    "statisticalMethod",
    "individualCount",
    "dispersion",
    "measurementValue_min",
    "measurementValue_max",
    "measurementAccuracy",
    "references",
    "verbatimLocality",
]

EDITABLE_ETS_COLUMNS: Final[tuple[EditableEtsColumn, ...]] = get_args(EditableEtsColumn)
_REQUIRED_COLUMNS: Final[frozenset[EditableEtsColumn]] = frozenset({"verbatimTraitName"})
_MEASUREMENT_ID_RE = re.compile(r"^[1-9]\d*$")


class EtsEditError(ValueError):
    """A curator edit violates the ETS row bounds or field rules."""


class EtsEditsArtifact(BaseModel):
    """Stored overlay of curator-edited ETS field values for one job."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    schema_version: Literal["1"] = ETS_EDITS_SCHEMA_VERSION
    # Keyed by 1-based measurementID ("1", "2", ...), matching EtsRow.measurementID.
    rows: dict[str, dict[EditableEtsColumn, str | None]] = Field(default_factory=dict)

    @field_validator("rows")
    @classmethod
    def _validate_row_keys(
        cls,
        value: dict[str, dict[EditableEtsColumn, str | None]],
    ) -> dict[str, dict[EditableEtsColumn, str | None]]:
        for measurement_id, fields in value.items():
            if _MEASUREMENT_ID_RE.fullmatch(measurement_id) is None:
                raise ValueError("row key must be a 1-based decimal measurementID")
            for column, cell in fields.items():
                if cell is not None and (
                    len(cell) > MAX_EDIT_VALUE_LENGTH or _utf16_len(cell) > MAX_EDIT_VALUE_LENGTH
                ):
                    raise ValueError(f"{column} exceeds maximum edit length")
                if column in _REQUIRED_COLUMNS and (cell is None or not cell.strip()):
                    raise ValueError(f"{column} cannot be empty")
        return value


def normalize_edit_value(column: EditableEtsColumn, value: str | None) -> str | None:
    """Validate and clean one edited ETS field value.

    - Rejects raw strings longer than ``MAX_EDIT_VALUE_LENGTH`` before character scanning.
    - Normalizes line endings (CRLF/CR -> LF) and drops control characters other than
      newlines and tabs (``measurementRemarks`` supports multiline notes).
    - Converts blank/whitespace-only strings to ``None`` for optional columns, and rejects
      ``None`` or blank strings for required columns (``verbatimTraitName``).
    - Preserves non-blank text as typed so auto-save does not trim spaces mid-phrase.
    """
    if value is None:
        if column in _REQUIRED_COLUMNS:
            raise EtsEditError(f"{column} cannot be empty")
        return None

    if len(value) > MAX_EDIT_VALUE_LENGTH:
        raise EtsEditError(f"{column} must be at most {MAX_EDIT_VALUE_LENGTH} characters")

    normalized_newlines = value.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(
        char
        for char in normalized_newlines
        if char in ("\n", "\t") or not unicodedata.category(char).startswith("C")
    )

    if not cleaned.strip():
        if column in _REQUIRED_COLUMNS:
            raise EtsEditError(f"{column} cannot be empty")
        return None

    if _utf16_len(cleaned) > MAX_EDIT_VALUE_LENGTH:
        raise EtsEditError(f"{column} must be at most {MAX_EDIT_VALUE_LENGTH} characters")

    return cleaned


def validate_patch_values(
    patches: Sequence[tuple[int, Mapping[EditableEtsColumn, str | None]]],
) -> None:
    """Validate field values in a patch batch before acquiring locks or reading storage."""
    for _, fields in patches:
        for column, raw_value in fields.items():
            normalize_edit_value(column, raw_value)


def merge_ets_edits(
    base: EtsResult,
    existing: EtsEditsArtifact,
    patches: Sequence[tuple[int, Mapping[EditableEtsColumn, str | None]]],
) -> EtsEditsArtifact:
    """Merge a sequence of ``(row_index, fields)`` patches into ``existing``.

    Values matching the underlying extracted row are pruned so reverting a cell leaves
    no redundant override behind.
    """
    row_count = len(base.rows)
    merged: dict[str, dict[EditableEtsColumn, str | None]] = {
        mid: dict(cols) for mid, cols in existing.rows.items()
    }

    for row_index, fields in patches:
        if row_index < 0 or row_index >= row_count:
            raise EtsEditError(f"row_index {row_index} is out of range for {row_count} rows")
        base_row = base.rows[row_index]
        mid = base_row.measurementID
        row_overrides = merged.get(mid, {})
        for column, raw_value in fields.items():
            cleaned = normalize_edit_value(column, raw_value)
            base_value = getattr(base_row, column)
            if cleaned == base_value:
                row_overrides.pop(column, None)
            else:
                row_overrides[column] = cleaned
        if row_overrides:
            merged[mid] = row_overrides
        else:
            merged.pop(mid, None)

    return EtsEditsArtifact(rows=merged)


def apply_ets_edits(base: EtsResult, edits: EtsEditsArtifact) -> EtsResult:
    """Apply persisted curator edits on top of the base ETS rows."""
    if not edits.rows:
        return base

    updated_rows: list[EtsRow] = []
    for row in base.rows:
        overrides = edits.rows.get(row.measurementID)
        if not overrides:
            updated_rows.append(row)
            continue
        data = row.model_dump(by_alias=True)
        for column, value in overrides.items():
            data[column] = value
        # Editing scientificName invalidates any previously linked taxonID (both when
        # clearing scientificName and when changing it to a different taxon).
        if "scientificName" in overrides and data.get("taxonID") is not None:
            data["taxonID"] = None
        updated_rows.append(EtsRow.model_validate(data))

    return EtsResult(
        bibliographicCitation=base.bibliographicCitation,
        author=base.author,
        rows=updated_rows,
    )
