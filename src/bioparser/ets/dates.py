"""Parse a printed ETS date while preserving its precision (locale-independent)."""

from __future__ import annotations

import re
from datetime import datetime

_ENGLISH_MONTHS: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

# Numeric year-first & month-year patterns (ASCII digits only, independent of LC_TIME).
_ISO_YMD = re.compile(r"^([0-9]{4})([-/.])([0-9]{1,2})\2([0-9]{1,2})$")
_ISO_YM = re.compile(r"^([0-9]{4})([-/.])([0-9]{1,2})$")
_MY_NUM = re.compile(r"^([0-9]{1,2})([-/.])([0-9]{4})$")

# English written month patterns (independent of process locale LC_TIME).
_MONTH_WORD = r"([A-Za-z]+)"
_MONTH_YEAR = re.compile(rf"^{_MONTH_WORD}\s+([0-9]{{4}})$")
_YEAR_MONTH = re.compile(rf"^([0-9]{{4}})\s+{_MONTH_WORD}$")
_DAY_MONTH_YEAR_SP = re.compile(rf"^([0-9]{{1,2}})\.?\s+{_MONTH_WORD},?\s+([0-9]{{4}})$")
_DAY_MONTH_YEAR_SEP = re.compile(rf"^([0-9]{{1,2}})([-/]){_MONTH_WORD}\2([0-9]{{4}})$")
_YEAR_MONTH_DAY_SP = re.compile(rf"^([0-9]{{4}})\s+{_MONTH_WORD}\s+([0-9]{{1,2}})$")
_YEAR_MONTH_DAY_DASH = re.compile(rf"^([0-9]{{4}})-{_MONTH_WORD}-([0-9]{{1,2}})$")
_MONTH_DAY_YEAR = re.compile(rf"^{_MONTH_WORD}\s+([0-9]{{1,2}}),?\s+([0-9]{{4}})$")

_NUMERIC_DAY_MONTH = re.compile(r"^([0-9]{1,2})([./-])([0-9]{1,2})\2([0-9]{4})$")
_ORDINAL = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.IGNORECASE | re.ASCII)
_LEADING_THE = re.compile(r"^the\s+", re.IGNORECASE)
_OF = re.compile(r"\b(\d{1,2})\s+of\s+", re.IGNORECASE | re.ASCII)
_SEPT = re.compile(r"\bSept\.?(?!\w)", re.IGNORECASE)
_ABBREV_PERIOD = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.(?!\w)",
    re.IGNORECASE,
)
_PERIOD_BEFORE_YEAR = re.compile(r"([A-Za-z])\s+([0-9]{1,2})\.(?=\s*[0-9]{4}\b)")
_DASHES = str.maketrans({"\u2013": "-", "\u2014": "-"})


def _month_number(word: str) -> int | None:
    return _ENGLISH_MONTHS.get(word.lower())


def _valid_date(year: int, month: int, day: int) -> str | None:
    if year < 1:
        return None
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return None


def _valid_year_month(year: int, month: int) -> str | None:
    if year < 1 or not 1 <= month <= 12:
        return None
    return f"{year:04d}-{month:02d}"


def parse_date(text: str) -> str | None:
    """Date as ``YYYY``, ``YYYY-MM``, or ``YYYY-MM-DD``, or None if invalid or ambiguous.

    A numeric day and month is accepted when one number is greater than 12,
    because that number is the day. ``08/03/1963`` returns None.
    """
    prepared = _prepare(text)

    if re.fullmatch(r"[0-9]{4}", prepared):
        return prepared if int(prepared) >= 1 else None

    if m := _ISO_YM.fullmatch(prepared):
        return _valid_year_month(int(m.group(1)), int(m.group(3)))
    if m := _MY_NUM.fullmatch(prepared):
        return _valid_year_month(int(m.group(3)), int(m.group(1)))
    if m := _MONTH_YEAR.fullmatch(prepared):
        month = _month_number(m.group(1))
        return None if month is None else _valid_year_month(int(m.group(2)), month)
    if m := _YEAR_MONTH.fullmatch(prepared):
        month = _month_number(m.group(2))
        return None if month is None else _valid_year_month(int(m.group(1)), month)

    if m := _ISO_YMD.fullmatch(prepared):
        return _valid_date(int(m.group(1)), int(m.group(3)), int(m.group(4)))
    if m := _DAY_MONTH_YEAR_SP.fullmatch(prepared):
        month = _month_number(m.group(2))
        return None if month is None else _valid_date(int(m.group(3)), month, int(m.group(1)))
    if m := _DAY_MONTH_YEAR_SEP.fullmatch(prepared):
        month = _month_number(m.group(3))
        return None if month is None else _valid_date(int(m.group(4)), month, int(m.group(1)))
    if m := _YEAR_MONTH_DAY_SP.fullmatch(prepared):
        month = _month_number(m.group(2))
        return None if month is None else _valid_date(int(m.group(1)), month, int(m.group(3)))
    if m := _YEAR_MONTH_DAY_DASH.fullmatch(prepared):
        month = _month_number(m.group(2))
        return None if month is None else _valid_date(int(m.group(1)), month, int(m.group(3)))
    if m := _MONTH_DAY_YEAR.fullmatch(prepared):
        month = _month_number(m.group(1))
        return None if month is None else _valid_date(int(m.group(3)), month, int(m.group(2)))

    # One number greater than 12 is the day. Both at most 12 could be either order.
    match = _NUMERIC_DAY_MONTH.fullmatch(prepared)
    if match is None:
        return None
    first = int(match.group(1))
    second = int(match.group(3))
    year = int(match.group(4))
    if first > 12 and second <= 12:
        day, month = first, second
    elif second > 12 and first <= 12:
        month, day = first, second
    else:
        return None
    return _valid_date(year, month, day)


def is_ambiguous_date(text: str) -> bool:
    match = _NUMERIC_DAY_MONTH.fullmatch(_prepare(text))
    if match is None:
        return False

    first = int(match.group(1))
    second = int(match.group(3))
    year = int(match.group(4))

    return 1 <= first <= 12 and 1 <= second <= 12 and year >= 1


def _prepare(text: str) -> str:
    """Turn printed punctuation and prose into a canonical form for date parsing."""
    text = text.strip().translate(_DASHES)
    text = _ORDINAL.sub(r"\1", text)
    text = _LEADING_THE.sub("", text)
    text = _OF.sub(r"\1 ", text)
    text = _SEPT.sub("Sep", text)
    text = _ABBREV_PERIOD.sub(r"\1", text)
    return _PERIOD_BEFORE_YEAR.sub(r"\1 \2", text)
