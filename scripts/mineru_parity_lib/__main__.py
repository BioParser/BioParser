"""Parity CLI implementation. Run ``uv run python scripts/mineru_parity.py``."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from bioparser.services.mineru.client import MAX_WAIT_SECONDS, MINERU_TIERS, MinerUTier

from .run import Options, execute

_CPU_TIERS: tuple[MinerUTier, ...] = ("flash", "basic")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mineru_parity",
        description="Compare an unpatched MinerU image with the patched image.",
    )
    parser.add_argument("--device", choices=("cpu", "gpu"), required=True)
    parser.add_argument("--baseline-image", required=True)
    parser.add_argument("--patched-image", required=True)
    parser.add_argument("--pdf-dir", type=Path, required=True)
    parser.add_argument(
        "--tiers",
        nargs="+",
        default=None,
        help="Defaults to flash and basic on cpu, and every tier on gpu.",
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--out", type=Path, default=Path("parity-out"))
    parser.add_argument("--timeout", type=float, default=MAX_WAIT_SECONDS)
    parser.add_argument(
        "--leak-run",
        type=int,
        default=0,
        help="Extra back to back parses on the patched image. 0 skips them.",
    )
    args = parser.parse_args(argv)
    try:
        options = _options(args)
    except ValueError as exc:
        parser.error(str(exc))
    return asyncio.run(execute(options))


def _options(args: argparse.Namespace) -> Options:
    if args.repeats < 1:
        raise ValueError("--repeats must be at least 1")
    if args.leak_run < 0:
        raise ValueError("--leak-run must be 0 or more")
    if args.timeout <= 0:
        raise ValueError("--timeout must be positive")
    names = args.tiers
    if names is None:
        names = list(_CPU_TIERS if args.device == "cpu" else MINERU_TIERS)
    unknown = [name for name in names if name not in MINERU_TIERS]
    if unknown:
        raise ValueError(f"unknown tier {', '.join(unknown)}")
    tiers: tuple[MinerUTier, ...] = tuple(names)
    return Options(
        device=args.device,
        baseline_image=args.baseline_image,
        patched_image=args.patched_image,
        pdf_dir=args.pdf_dir,
        tiers=tiers,
        repeats=args.repeats,
        out=args.out,
        timeout=args.timeout,
        leak_run=args.leak_run,
    )


if __name__ == "__main__":
    sys.exit(main())
