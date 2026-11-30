"""The shared patch guard. A failure returns a neutral value and is logged once."""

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


def test_isolated_returns_the_function_result() -> None:
    @guard.isolated(guard.nothing)
    def keep(value: int) -> int:
        return value + 1

    assert keep(2) == 3
