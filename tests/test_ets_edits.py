import pytest

from bioparser.ets.edits import (
    CellEdit,
    StoredEdit,
    apply_job_edits,
    normalize_cell_edit,
    project_stored_edits,
)
from bioparser.ets.models import EtsRow


def _row(**updates: object) -> EtsRow:
    base = {
        "verbatimTraitName": "body mass",
        "measurementID": "1",
        "warnings": "not_numeric:age",
        "verbatimTraitValue": "12.5",
        "age": "twelve",
    }
    return EtsRow.model_validate(base | updates)


def test_apply_set_overrides_value() -> None:
    row = _row()
    edits = [StoredEdit(0, "verbatimTraitValue", "9")]
    merged = apply_job_edits([row], edits)
    assert merged[0].verbatimTraitValue == "9"


def test_apply_set_strips_control_chars_from_stored_value() -> None:
    row = _row()
    edits = [StoredEdit(0, "verbatimTraitValue", "9\u0007.5")]
    merged = apply_job_edits([row], edits)
    assert merged[0].verbatimTraitValue == "9.5"


def test_apply_set_collapses_line_breaks() -> None:
    row = _row()
    edits = [StoredEdit(0, "measurementRemarks", "line 1\nline 2")]
    merged = apply_job_edits([row], edits)
    assert merged[0].measurementRemarks == "line 1 | line 2"


def test_apply_clear_empties_value() -> None:
    row = _row()
    edits = [StoredEdit(0, "verbatimTraitValue", "")]
    merged = apply_job_edits([row], edits)
    assert merged[0].verbatimTraitValue is None


def test_apply_set_strips_warning_for_column() -> None:
    row = _row()
    edits = [StoredEdit(0, "age", "3")]
    merged = apply_job_edits([row], edits)
    assert merged[0].age == "3"
    assert "not_numeric:age" not in merged[0].warnings
    assert "hand_edited:age" in merged[0].warnings


def test_normalize_set_to_revert_when_matching_extraction() -> None:
    row = _row(verbatimTraitValue="12.5")
    edit = CellEdit(0, "verbatimTraitValue", "set", "12.5")
    assert normalize_cell_edit(edit, [row]).action == "revert"


def test_apply_set_coerces_aggregate_measure() -> None:
    row = _row(aggregateMeasure="FALSE")
    edits = [StoredEdit(0, "aggregateMeasure", "TRUE")]
    merged = apply_job_edits([row], edits)
    assert merged[0].aggregateMeasure == "TRUE"


def test_apply_set_normalizes_sex() -> None:
    row = _row()
    edits = [StoredEdit(0, "sex", "Female")]
    merged = apply_job_edits([row], edits)
    assert merged[0].sex == "female"


def test_apply_set_rejects_unknown_sex() -> None:
    row = _row()
    edits = [StoredEdit(0, "sex", "M")]
    with pytest.raises(ValueError, match="sex is not a recognized value"):
        apply_job_edits([row], edits)


def test_normalize_sex_set_to_revert_when_matching_extraction() -> None:
    row = _row(sex="female")
    edit = CellEdit(0, "sex", "set", "Female")
    assert normalize_cell_edit(edit, [row]).action == "revert"


def test_normalize_aggregate_set_to_revert_when_matching_extraction() -> None:
    row = _row(aggregateMeasure="FALSE")
    edit = CellEdit(0, "aggregateMeasure", "set", "false")
    assert normalize_cell_edit(edit, [row]).action == "revert"


def test_normalize_basis_set_to_revert_when_matching_extraction() -> None:
    row = _row(basisOfRecord="literatureData")
    edit = CellEdit(0, "basisOfRecord", "set", "LITERATUREDATA")
    assert normalize_cell_edit(edit, [row]).action == "revert"


def test_apply_set_rejects_unknown_basis() -> None:
    row = _row()
    edits = [StoredEdit(0, "basisOfRecord", "not-a-basis")]
    with pytest.raises(ValueError, match="basisOfRecord is not a recognized value"):
        apply_job_edits([row], edits)


def test_apply_set_rejects_unknown_aggregate_value() -> None:
    row = _row(aggregateMeasure="FALSE")
    edits = [StoredEdit(0, "aggregateMeasure", "Yes")]
    with pytest.raises(ValueError, match="aggregateMeasure must be TRUE or FALSE"):
        apply_job_edits([row], edits)


def test_project_stored_edits_drops_revert_ops() -> None:
    existing = [StoredEdit(0, "verbatimTraitValue", "9")]
    batch = [CellEdit(0, "verbatimTraitValue", "revert", None)]
    assert project_stored_edits(existing, batch) == []


def test_revert_in_batch_not_in_apply() -> None:
    """Stored edits omit reverted cells; merge only sees remaining rows."""
    row = _row(verbatimTraitValue="12.5")
    merged = apply_job_edits([row], [])
    assert merged[0].verbatimTraitValue == "12.5"
