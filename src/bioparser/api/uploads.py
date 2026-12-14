from __future__ import annotations

import unicodedata
import urllib.parse

from fastapi import UploadFile
from pydantic import ValidationError

from . import config
from .errors import (
    CONTENT_TOO_LARGE,
    EMPTY_FILE,
    INVALID_CONTENT_LENGTH,
    INVALID_PDF,
    MISSING_FILE,
    TITLE_TOO_LONG,
    UNSUPPORTED_CONTENT_TYPE,
    http_error,
)

_CHUNK_SIZE = 1024 * 1024  # 1 MiB
_PDF_MAGIC = b"%PDF-"
_MAX_DISPLAY_NAME_LENGTH = 255
# Matched to HTML input maxLength (UTF-16 code units) so client and server agree on non-BMP titles.
MAX_TITLE_UTF16_UNITS = 500
# Hard cap on raw title input before character scanning to prevent event-loop stalls on huge bodies.
MAX_RAW_TITLE_LENGTH = 2000

# Room for the multipart boundary, part headers and a long file name. The file bytes
# themselves are still held to max_upload_bytes exactly, in read_upload().
MULTIPART_ALLOWANCE = 64 * 1024


def max_body_bytes() -> int:
    """The request-body limit: the file limit plus the multipart envelope."""
    try:
        limit = config.get_api_settings().max_upload_bytes
    except ValidationError:
        limit = config.DEFAULT_MAX_UPLOAD_BYTES
    return limit + MULTIPART_ALLOWANCE


def sanitize_display_name(
    filename: str | None, max_length: int = _MAX_DISPLAY_NAME_LENGTH
) -> str | None:
    """Sanitize an uploaded filename for safe storage as display_name and HTTP header usage.

    Drops control characters (newlines, tabs, etc.), strips quotes ('"', "'") and
    path separators ('/', '\\'), trims whitespace, and caps length. Returns None if
    the resulting string is empty.
    """
    if not filename:
        return None
    unquoted = urllib.parse.unquote(filename)
    cleaned = "".join(
        c
        for c in unquoted
        if c not in ('"', "'", "\\", "/") and not unicodedata.category(c).startswith("C")
    ).strip()
    if not cleaned:
        return None
    return cleaned[:max_length]


def ascii_filename(filename: str) -> str:
    """ASCII fallback for Content-Disposition filename using NFKD decomposition."""
    normalized = unicodedata.normalize("NFKD", filename)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    return "".join(
        c
        for c in ascii_only
        if c not in ('"', "'", "\\", "/") and not unicodedata.category(c).startswith("C")
    ).strip()


def inline_content_disposition(filename: str) -> str:
    """Build an RFC 6266 / RFC 5987 Content-Disposition header with ASCII fallback and UTF-8 encoding."""
    fallback = ascii_filename(filename)
    stem = fallback.rsplit(".", 1)[0] if "." in fallback else fallback
    if not fallback or fallback.startswith(".") or not any(c.isalnum() for c in stem):
        fallback = "document.pdf"
    encoded = urllib.parse.quote(filename, safe="")
    return f"inline; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


def require_file(file: UploadFile | None) -> UploadFile:
    if file is None:
        raise http_error(400, MISSING_FILE)
    return file


_ACCEPTED_PDF_CONTENT_TYPES = frozenset(
    {"application/pdf", "application/x-pdf", "application/octet-stream", ""}
)


def validate_content_type(file: UploadFile) -> None:
    content_type = (file.content_type or "").split(";", 1)[0].strip().lower()
    if content_type not in _ACCEPTED_PDF_CONTENT_TYPES:
        raise http_error(415, UNSUPPORTED_CONTENT_TYPE)


def validate_content_length(header: str | None) -> None:
    if header is None:
        return
    try:
        length = int(header)
    except ValueError:
        raise http_error(400, INVALID_CONTENT_LENGTH) from None
    if length < 0:
        raise http_error(400, INVALID_CONTENT_LENGTH)
    if length > max_body_bytes():
        raise http_error(413, CONTENT_TOO_LARGE)


async def read_upload(file: UploadFile) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(_CHUNK_SIZE):
        total += len(chunk)
        if total > config.get_api_settings().max_upload_bytes:
            raise http_error(413, CONTENT_TOO_LARGE)
        chunks.append(chunk)
    return b"".join(chunks)


def validate_pdf_content(content: bytes) -> None:
    if not content:
        raise http_error(400, EMPTY_FILE)
    if not content.startswith(_PDF_MAGIC):
        raise http_error(400, INVALID_PDF)


def sanitize_title(title: str | None) -> str | None:
    """Normalize title whitespace, remove control characters and validate its length."""
    if title is None:
        return None

    if len(title) > MAX_RAW_TITLE_LENGTH:
        raise http_error(422, TITLE_TOO_LONG)

    kept = "".join(
        char for char in title if char.isspace() or not unicodedata.category(char).startswith("C")
    )
    cleaned = " ".join(kept.split())

    if not cleaned:
        return None

    if len(cleaned.encode("utf-16-le")) // 2 > MAX_TITLE_UTF16_UNITS:
        raise http_error(422, TITLE_TOO_LONG)

    return cleaned
