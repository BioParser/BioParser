"""Unit tests for ETS curator edits validation, merging, and application."""

from __future__ import annotations

import pytest

from bioparser.ets.adapter import EtsResult
from bioparser.ets.edits import (
    EDITABLE_ETS_COLUMNS,
    MAX_EDIT_VALUE_LENGTH,
    EtsEditError,
    EtsEditsArtifact,
    apply_ets_edits,
    merge_ets_edits,
    normalize_edit_value,
)
from bioparser.ets.models import EtsRow


def _base_result(*rows: EtsRow) -> EtsResult:
    if not rows:
        rows = (
            EtsRow(
                verbatimTraitName="body mass",
                scientificName="Mus musculus",
                verbatimScientificName="M. musculus",
                verbatimTraitValue="21.5",
                verbatimTraitUnit="g",
                measurementID="1",
                warnings="not_verified:scientificName",
                references="Smith 2020",
            ),
        )
    return EtsResult(
        bibliographicCitation="a" * 64,
        author="BioParser",
        rows=list(rows),
    )


def test_every_editable_column_is_an_ets_row_field() -> None:
    assert set(EDITABLE_ETS_COLUMNS) <= set(EtsRow.model_fields)


def test_normalize_edit_value_cleans_and_preserves_multiline_text() -> None:
    assert normalize_edit_value("measurementMethod", "digital calipers") == "digital calipers"
    # Preserves trailing space while typing mid-phrase.
    assert normalize_edit_value("measurementMethod", "digital ") == "digital "
    assert (
        normalize_edit_value("measurementRemarks", "line 1\r\nline 2\x00\t!") == "line 1\nline 2\t!"
    )
    assert normalize_edit_value("sex", "   ") is None
    assert normalize_edit_value("sex", None) is None


@pytest.mark.parametrize("blank", [None, "", "   ", "\x00\x07"])
def test_normalize_rejects_empty_verbatim_trait_name(blank: str | None) -> None:
    with pytest.raises(EtsEditError, match="verbatimTraitName"):
        normalize_edit_value("verbatimTraitName", blank)


def test_normalize_rejects_overlength_value() -> None:
    with pytest.raises(EtsEditError, match=str(MAX_EDIT_VALUE_LENGTH)):
        normalize_edit_value("measurementRemarks", "x" * (MAX_EDIT_VALUE_LENGTH + 1))
    assert normalize_edit_value("measurementRemarks", "x" * MAX_EDIT_VALUE_LENGTH) == (
        "x" * MAX_EDIT_VALUE_LENGTH
    )
    # Non-BMP characters count as 2 UTF-16 code units (matching HTML maxLength).
    non_bmp_max = "𝑀" * (MAX_EDIT_VALUE_LENGTH // 2)
    assert normalize_edit_value("measurementRemarks", non_bmp_max) == non_bmp_max
    with pytest.raises(EtsEditError, match=str(MAX_EDIT_VALUE_LENGTH)):
        normalize_edit_value("measurementRemarks", non_bmp_max + "𝑀")
    with pytest.raises(ValueError, match="maximum edit length"):
        EtsEditsArtifact(rows={"1": {"measurementRemarks": non_bmp_max + "𝑀"}})


def test_merge_and_apply_prunes_reverted_fields() -> None:
    base = _base_result()
    first = merge_ets_edits(
        base,
        EtsEditsArtifact(),
        [
            (
                0,
                {
                    "measurementMethod": "digital calipers",
                    "sex": "female",
                    "verbatimTraitValue": "22.0",
                },
            )
        ],
    )
    assert first.rows == {
        "1": {
            "measurementMethod": "digital calipers",
            "sex": "female",
            "verbatimTraitValue": "22.0",
        }
    }

    applied = apply_ets_edits(base, first)
    assert applied.rows[0].measurementMethod == "digital calipers"
    assert applied.rows[0].sex == "female"
    assert applied.rows[0].verbatimTraitValue == "22.0"
    assert applied.rows[0].warnings == "not_verified:scientificName"

    # Reverting verbatimTraitValue to the original extracted value prunes it from storage.
    reverted = merge_ets_edits(
        base,
        first,
        [(0, {"verbatimTraitValue": "21.5", "sex": ""})],
    )
    assert reverted.rows == {"1": {"measurementMethod": "digital calipers"}}


def test_merge_rejects_out_of_range_row_index() -> None:
    base = _base_result()
    with pytest.raises(EtsEditError, match="row_index"):
        merge_ets_edits(base, EtsEditsArtifact(), [(1, {"sex": "male"})])
    with pytest.raises(EtsEditError, match="row_index"):
        merge_ets_edits(base, EtsEditsArtifact(), [(-1, {"sex": "male"})])


def test_editing_or_clearing_scientific_name_clears_taxon_id_invariant() -> None:
    base = _base_result(
        EtsRow(
            verbatimTraitName="body mass",
            scientificName="Mus musculus",
            taxonID="GBIF:2438775",
            measurementID="1",
            warnings="",
        )
    )
    cleared = merge_ets_edits(base, EtsEditsArtifact(), [(0, {"scientificName": None})])
    applied_cleared = apply_ets_edits(base, cleared)
    assert applied_cleared.rows[0].scientificName is None
    assert applied_cleared.rows[0].taxonID is None

    renamed = merge_ets_edits(
        base, EtsEditsArtifact(), [(0, {"scientificName": "Rattus norvegicus"})]
    )
    applied_renamed = apply_ets_edits(base, renamed)
    assert applied_renamed.rows[0].scientificName == "Rattus norvegicus"
    assert applied_renamed.rows[0].taxonID is None
