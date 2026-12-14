"""Parse a printed ETS number. Absent-field defaults are the caller's choice."""

import re
from decimal import Decimal

# Longer than any printed measurement. Keeps int() and float() finite.
_MAX_LENGTH = 32
# No exponent. A leading zero is allowed and removed by the parser.
# "." is canonical; an unambiguous single decimal comma ("15,5", "−0,65") is also accepted.
_NON_NEGATIVE = re.compile(r"^(?:\d+(?:[.,]\d+)?|\.\d+)$", re.ASCII)
_SIGNED = re.compile(r"^[+-]?(?:\d+(?:[.,]\d+)?|\.\d+)$", re.ASCII)
_INTEGER = re.compile(r"^[+-]?\d+$", re.ASCII)
_COMMA_DECIMAL = re.compile(r"^[+-]?\d+,\d+$", re.ASCII)
_THOUSANDS_ONLY = re.compile(r"^[1-9]\d{0,2},\d{3}$", re.ASCII)


def normalize_decimal_text(text: str) -> str:
    """Normalize Unicode minus and an unambiguous decimal comma ("15,5" -> "15.5")."""
    s = text.strip().replace("−", "-")
    if _COMMA_DECIMAL.fullmatch(s) and not _THOUSANDS_ONLY.fullmatch(s.lstrip("+-")):
        return s.replace(",", ".")
    return s


def canonical_decimal(text: str) -> str | None:
    """Positive decimal without an exponent, or None when the text is not one.

    A leading zero is removed. Trailing zeros after the decimal point are removed.
    """
    normalized = normalize_decimal_text(text)
    if (
        len(normalized) > _MAX_LENGTH
        or _NON_NEGATIVE.fullmatch(normalized) is None
        or "," in normalized
    ):
        return None
    number = Decimal(normalized)
    if not number.is_finite() or number <= 0:
        return None
    rendered = format(number, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def parse_integer(text: str) -> int | None:
    """Integer, or None when the text is not one. A leading zero is removed."""
    normalized = text.strip().replace("−", "-")
    if len(normalized) > _MAX_LENGTH or _INTEGER.fullmatch(normalized) is None:
        return None
    return int(normalized)


def parse_decimal(text: str) -> float | None:
    """Non-negative decimal, or None when the text is not one."""
    return _decimal(text, signed=False)


def parse_signed_decimal(text: str) -> float | None:
    """Signed decimal, or None when the text is not one."""
    return _decimal(text, signed=True)


def _decimal(text: str, *, signed: bool) -> float | None:
    normalized = normalize_decimal_text(text)
    pattern = _SIGNED if signed else _NON_NEGATIVE
    if len(normalized) > _MAX_LENGTH or pattern.fullmatch(normalized) is None or "," in normalized:
        return None
    number = Decimal(normalized)
    if not number.is_finite():
        return None
    return float(number)
