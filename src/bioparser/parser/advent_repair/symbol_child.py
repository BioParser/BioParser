"""Repair one PDF in a process the worker can kill.

The PDF path and the output path are the arguments. Stdout is one line,
`success 3 0 0` or `skipped 0 0 0`. The numbers are unread glyphs, unchecked
glyphs, and pages that could not be counted. A failure exits 1 and leaves no
output file the parent should trust. Log lines go to stderr.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import tempfile
from pathlib import Path

from bioparser.parser.advent_repair.symbol_fonts import SymbolRepair, repair_pdf
from bioparser.parser.child import configure_child_logging, run_child
from bioparser.parser.models import RepairStatus

LOGGER = logging.getLogger(__name__)
# Soft/hard virtual-address-space ceiling for the child process on POSIX, kept below the
# 2 GiB parser-worker container ceiling so a malformed PDF hits the child limit before
# the cgroup OOM-killer terminates the parent worker.
_CHILD_MEMORY_LIMIT_BYTES = 1536 * 1024 * 1024


def _apply_memory_limit() -> None:
    try:
        import resource
    except ImportError:
        return
    rlimit_as = getattr(resource, "RLIMIT_AS", None)
    if rlimit_as is None:
        return
    try:
        soft, hard = resource.getrlimit(rlimit_as)
        new_hard = (
            _CHILD_MEMORY_LIMIT_BYTES
            if hard == resource.RLIM_INFINITY
            else min(hard, _CHILD_MEMORY_LIMIT_BYTES)
        )
        new_soft = new_hard if soft == resource.RLIM_INFINITY else min(soft, new_hard)
        resource.setrlimit(rlimit_as, (new_soft, new_hard))
    except (OSError, ValueError):
        return


def main(argv: list[str] | None = None) -> None:
    """Repair the PDF named on the command line and write it to the output path."""
    configure_child_logging()
    _apply_memory_limit()
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        raise SystemExit(1)
    source = Path(args[0])
    target = Path(args[1])
    repaired = repair_pdf(source.read_bytes())
    if repaired.status is RepairStatus.FAILED:
        raise SystemExit(1)
    target.write_bytes(repaired.data)
    line = (
        f"{repaired.status.value} {repaired.count} "
        f"{repaired.unchecked} {repaired.uncounted_pages}\n"
    )
    sys.stdout.buffer.write(line.encode())


async def repair_pdf_in_child(path: Path, *, original: bytes | None = None) -> SymbolRepair:
    """Run the repair in a child process. Cancellation kills that process.

    `original` is the PDF bytes when the caller already read them. The output
    file is read off the event loop.
    """
    if original is None:
        original = await asyncio.to_thread(path.read_bytes)
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as handle:
        output = Path(handle.name)
    try:
        returncode, stdout = await run_child(
            "bioparser.parser.advent_repair.symbol_child", str(path), str(output)
        )
        parsed = _child_result(stdout)
        if returncode != 0 or parsed is None or parsed[0] is RepairStatus.FAILED:
            LOGGER.warning("symbol font repair left the PDF unchanged")
            return SymbolRepair(original, 0, RepairStatus.FAILED)
        status, count, unchecked, uncounted = parsed
        try:
            repaired = await asyncio.to_thread(output.read_bytes)
        except OSError:
            LOGGER.warning("symbol font repair left the PDF unchanged", exc_info=True)
            return SymbolRepair(original, 0, RepairStatus.FAILED)
        return SymbolRepair(repaired, count, status, unchecked, uncounted)
    finally:
        output.unlink(missing_ok=True)


def _child_result(stdout: bytes) -> tuple[RepairStatus, int, int, int] | None:
    parts = stdout.decode("utf-8", "replace").split()
    if len(parts) != 4 or not all(part.isdigit() for part in parts[1:]):
        return None
    try:
        status = RepairStatus(parts[0])
    except ValueError:
        return None
    count, unchecked, uncounted = (int(part) for part in parts[1:])
    return status, count, unchecked, uncounted


if __name__ == "__main__":
    main()
