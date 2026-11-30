"""The shared patch guard. A failure returns a neutral value and is logged once."""

import asyncio
import contextvars
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docker" / "patches"))

from patchkit import guard


def test_isolated_returns_the_fallback_and_logs_the_function_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    guard._reported.clear()

    @guard.isolated(guard.empty)
    def explode(_value: int) -> list[int]:
        raise RuntimeError("bad")

    with caplog.at_level(logging.ERROR, logger="bioparser.patchkit"):
        assert explode(1) == []
        assert explode(2) == []
    assert len(caplog.records) == 1
    assert caplog.records[0].message == "patch function explode failed"


def test_each_failure_counts_even_when_the_log_is_once() -> None:
    guard._reported.clear()
    guard.clear_errors()

    @guard.isolated(guard.empty)
    def explode() -> list[int]:
        raise RuntimeError("bad")

    explode()
    explode()
    assert guard.take_errors() == 2
    assert guard.recorded_patch_failure("INFO ready\nERROR patch function explode failed\n")
    assert not guard.recorded_patch_failure("patch applied\n")


def test_a_failure_in_one_stage_is_visible_in_a_later_stage() -> None:
    """Analysis runs inside the document scope. The document is stored after it closes."""

    async def without_a_document() -> int:
        await asyncio.to_thread(guard.note_failure)
        return await asyncio.to_thread(guard.take_errors)

    async def parse() -> tuple[int, int]:
        guard.open_document()
        try:
            await asyncio.to_thread(guard.note_failure)
        finally:
            guard.close_document()
        seen = await asyncio.to_thread(guard.take_errors)
        guard.open_document()
        try:
            pass
        finally:
            guard.close_document()
        return seen, await asyncio.to_thread(guard.take_errors)

    fresh = contextvars.Context()
    assert fresh.run(lambda: asyncio.run(without_a_document())) == 0
    assert fresh.run(lambda: asyncio.run(parse())) == (1, 0)


def test_isolated_returns_the_function_result() -> None:
    @guard.isolated(guard.nothing)
    def keep(value: int) -> int:
        return value + 1

    assert keep(2) == 3
