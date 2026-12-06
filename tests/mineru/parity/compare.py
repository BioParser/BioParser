"""Compare two MinerU middle.json documents after the patches' own extensions are removed.

No Docker and no network. The live command calls this module.
"""

from __future__ import annotations

import copy
import itertools
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# Working fields. A finished document that still carries one has leaked patch state.
LEAK_KEYS = ("_lines", "bioparser_table_cells", "bioparser_chars")
# The extensions the patches are meant to add. Everything else is compared.
STRIP_EXTENSIONS = ("bioparser_lines", "bioparser_tables")
# table_body.content is the HTML. A change there is reported and does not fail the run.
_TABLE_BODY = "table_body"
_INDEX = re.compile(r"\[\d+\]")
# The report keeps the first paths in full and groups the rest by this pattern.
FIRST_PATHS = 40


@dataclass(frozen=True)
class TableHtmlChange:
    """One table body whose HTML differs. The path is a location inside middle.json."""

    path: str
    baseline: str
    patched: str


@dataclass(frozen=True)
class CompareResult:
    """One baseline document against one patched document."""

    leaks: tuple[str, ...]
    diffs: tuple[str, ...]
    grouped: Mapping[str, int]
    table_html: tuple[TableHtmlChange, ...]
    errors: int

    @property
    def ok(self) -> bool:
        """True when nothing but table HTML differs and the patched document recorded no errors."""
        return not self.leaks and not self.diffs and self.errors == 0


@dataclass(frozen=True)
class RepeatJitter:
    """Paths that differ between repeats of one PDF on one image.

    Table HTML is listed on its own. These paths stay in the patched comparison.
    """

    diffs: tuple[str, ...]
    table_html: tuple[str, ...]


def path_pattern(path: str) -> str:
    """``pages[0].blocks[2].bbox`` becomes ``pages[].blocks[].bbox``."""
    return _INDEX.sub("[]", path)


def line_errors(document: Any) -> int:
    """``extensions.bioparser_lines.errors`` when it is an int, else 0."""
    if not isinstance(document, dict):
        return 0
    extensions = document.get("extensions")
    if not isinstance(extensions, dict):
        return 0
    lines = extensions.get("bioparser_lines")
    if not isinstance(lines, dict):
        return 0
    errors = lines.get("errors", 0)
    return errors if isinstance(errors, int) and not isinstance(errors, bool) else 0


def compare_documents(baseline: Any, patched: Any) -> CompareResult:
    """Strip the two patch extensions, drop table HTML, and list the remaining differences."""
    leaks = leak_paths(baseline) + leak_paths(patched)
    left, left_html = _prepare(baseline)
    right, right_html = _prepare(patched)
    diffs = tuple(diff_paths(left, right))
    grouped: dict[str, int] = {}
    for path in diffs:
        pattern = path_pattern(path)
        grouped[pattern] = grouped.get(pattern, 0) + 1
    return CompareResult(
        leaks=tuple(leaks),
        diffs=diffs,
        grouped=grouped,
        table_html=tuple(_table_html_changes(left_html, right_html)),
        errors=line_errors(patched),
    )


def repeat_jitter(documents: Sequence[Any]) -> RepeatJitter:
    """Differences between consecutive parses of one PDF on one image.

    One document has no pair, so the result is empty.
    """
    if len(documents) < 2:
        return RepeatJitter((), ())
    prepared = [_prepare(document) for document in documents]
    paths: list[str] = []
    tables: list[str] = []
    for (left, left_html), (right, right_html) in itertools.pairwise(prepared):
        for path in diff_paths(left, right):
            if path not in paths:
                paths.append(path)
        other = dict(right_html)
        for path, html in left_html:
            if path in other and other[path] != html and path not in tables:
                tables.append(path)
    return RepeatJitter(tuple(paths), tuple(tables))


def length_jitter_paths(baseline: RepeatJitter, patched: RepeatJitter) -> tuple[str, ...]:
    """Jitter paths that are a list length.

    One added or removed item shifts every later index. Those indexes are not
    independent movement, so a PDF with one of these paths is inconclusive.
    """
    found: list[str] = []
    for path in (*baseline.diffs, *patched.diffs):
        if _is_length_path(path) and path not in found:
            found.append(path)
    return tuple(found)


def under_length_jitter(path: str, length_paths: Sequence[str]) -> bool:
    """True when ``path`` is a length change or an index on that list."""
    for prefix in _length_prefixes(length_paths):
        if prefix == "":
            if path == "length" or path.startswith("["):
                return True
            continue
        if path == f"{prefix}.length" or path.startswith(f"{prefix}["):
            return True
    return False


def stable_diffs(
    compared: Sequence[CompareResult], baseline: RepeatJitter, patched: RepeatJitter
) -> tuple[str, ...]:
    """Cross-image differences that neither image moved between its own repeats.

    A path that changes from one repeat to the next is MinerU moving its own output.
    It stays in the jitter report and does not fail the run. A list length is not
    that kind of movement. The length path and the indexes after it stay in the
    result, and the PDF is inconclusive. Two repeats can miss a path that would
    move on a third.
    """
    unstable = set(baseline.diffs) | set(patched.diffs)
    length_paths = length_jitter_paths(baseline, patched)
    found: list[str] = []
    for result in compared:
        for path in result.diffs:
            if path in unstable and not under_length_jitter(path, length_paths):
                continue
            if path not in found:
                found.append(path)
    return tuple(found)


def diff_paths(left: Any, right: Any, prefix: str = "") -> list[str]:
    """Locations inside the two values that are not equal. A path has no file component."""
    if type(left) is not type(right):
        return [_here(prefix)]
    if isinstance(left, dict):
        found: list[str] = []
        for key in sorted(set(left) | set(right), key=str):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in left or key not in right:
                found.append(path)
            else:
                found.extend(diff_paths(left[key], right[key], path))
        return found
    if isinstance(left, list):
        found = []
        if len(left) != len(right):
            found.append(f"{prefix}.length" if prefix else "length")
        for index, (item, other) in enumerate(zip(left, right, strict=False)):
            found.extend(diff_paths(item, other, f"{prefix}[{index}]"))
        longer = left if len(left) > len(right) else right
        for index in range(min(len(left), len(right)), len(longer)):
            found.append(f"{prefix}[{index}]")
        return found
    if left != right:
        return [_here(prefix)]
    return []


def leak_paths(document: Any, prefix: str = "") -> list[str]:
    """Paths of private keys that should not remain on a finished document."""
    found: list[str] = []
    if isinstance(document, dict):
        for key, value in document.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if key in LEAK_KEYS:
                found.append(path)
            found.extend(leak_paths(value, path))
    elif isinstance(document, list):
        for index, item in enumerate(document):
            found.extend(leak_paths(item, f"{prefix}[{index}]"))
    return found


def json_size(document: Any) -> int:
    """UTF-8 size of the document as compact JSON, so two runs are comparable."""
    return len(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode())


def stripped_document(document: Any) -> Any:
    """The document comparison uses, including table HTML removed."""
    prepared, _html = _prepare(document)
    return prepared


def percent_change(baseline: float, patched: float) -> float | None:
    """How far ``patched`` sits from ``baseline``, in percent. None when the baseline is 0."""
    if baseline == 0:
        return None
    return (patched - baseline) / baseline * 100.0


def _prepare(document: Any) -> tuple[Any, list[tuple[str, str]]]:
    copied = copy.deepcopy(document)
    html: list[tuple[str, str]] = []
    _pull_table_html(copied, "", html)
    if isinstance(copied, dict):
        extensions = copied.get("extensions")
        if isinstance(extensions, dict):
            for key in STRIP_EXTENSIONS:
                extensions.pop(key, None)
    return copied, html


def _pull_table_html(value: Any, prefix: str, found: list[tuple[str, str]]) -> None:
    if isinstance(value, dict):
        if value.get("type") == _TABLE_BODY and isinstance(value.get("content"), str):
            path = f"{prefix}.content" if prefix else "content"
            found.append((path, value["content"]))
            value["content"] = ""
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            _pull_table_html(child, path, found)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _pull_table_html(item, f"{prefix}[{index}]", found)


def _table_html_changes(
    baseline: Sequence[tuple[str, str]], patched: Sequence[tuple[str, str]]
) -> list[TableHtmlChange]:
    other = dict(patched)
    return [
        TableHtmlChange(path, html, other[path])
        for path, html in baseline
        if path in other and other[path] != html
    ]


def _here(prefix: str) -> str:
    return prefix or "$"


def _is_length_path(path: str) -> bool:
    return path == "length" or path.endswith(".length")


def _length_prefixes(length_paths: Sequence[str]) -> tuple[str, ...]:
    prefixes: list[str] = []
    for path in length_paths:
        if not _is_length_path(path):
            continue
        prefix = "" if path == "length" else path[: -len(".length")]
        if prefix not in prefixes:
            prefixes.append(prefix)
    return tuple(prefixes)
