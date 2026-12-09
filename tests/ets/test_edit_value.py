import pytest

from bioparser.ets.edits import MAX_EDIT_VALUE_LENGTH, normalize_edit_value


def test_normalize_edit_value_strips_control_chars_and_collapses_whitespace() -> None:
    assert normalize_edit_value("verbatimTraitValue", "a\u0007.5") == "a.5"
    assert normalize_edit_value("measurementRemarks", "line 1\nline 2") == "line 1 | line 2"
    assert normalize_edit_value("measurementRemarks", "a\nb\nc\nd") == "a | b | c | d"
    assert normalize_edit_value("measurementRemarks", "abc\n") == "abc"
    assert normalize_edit_value("measurementRemarks", "\n") == ""
    assert normalize_edit_value("verbatimTraitValue", "  spaced  ") == "spaced"


def test_normalize_edit_value_rejects_too_long_values() -> None:
    with pytest.raises(ValueError, match=str(MAX_EDIT_VALUE_LENGTH)):
        normalize_edit_value("measurementRemarks", "x" * (MAX_EDIT_VALUE_LENGTH + 1))


def test_normalize_edit_value_counts_utf16_code_units() -> None:
    non_bmp_max = "𝑀" * (MAX_EDIT_VALUE_LENGTH // 2)
    assert normalize_edit_value("measurementRemarks", non_bmp_max) == non_bmp_max
    with pytest.raises(ValueError, match=str(MAX_EDIT_VALUE_LENGTH)):
        normalize_edit_value("measurementRemarks", non_bmp_max + "𝑀")
