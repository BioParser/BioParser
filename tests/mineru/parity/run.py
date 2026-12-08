"""Drive one MinerU container at a time and write the parity report.

The command does not build images. A live run binds 127.0.0.1:8001.
GPU memory is sampled only for ``--device gpu``.
"""

from __future__ import annotations

import asyncio
import json
import re
import statistics
import sys
import time
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_PATCHES = Path(__file__).resolve().parents[3] / "docker" / "patches"
if str(_PATCHES) not in sys.path:
    sys.path.insert(0, str(_PATCHES))

from patchkit.guard import recorded_patch_failure

from bioparser.services.mineru.client import MinerUClient, MinerUError, MinerUTier

from .compare import (
    FIRST_PATHS,
    CompareResult,
    TableHtmlChange,
    compare_documents,
    json_size,
    length_jitter_paths,
    path_pattern,
    percent_change,
    repeat_jitter,
    stable_diffs,
    stripped_document,
    under_length_jitter,
)

BASE_URL = "http://127.0.0.1:8001"
CONTAINER = "mineru-parity"
_REPO = Path(__file__).resolve().parents[3]
NOISE_PDF = _REPO / "tests" / "parser" / "fixtures" / "plos-biology-3000248.pdf"
_HEALTH_WAIT_S = 900.0
_CONNECT_TIMEOUT_S = 10.0
_SAMPLE_INTERVAL_S = 0.5
_MEMORY = re.compile(r"([0-9]*\.?[0-9]+)\s*([KMGT]i?B|B)\b")
_MEMORY_SCALE = {
    "B": 1,
    "KB": 1_000,
    "MB": 1_000**2,
    "GB": 1_000**3,
    "TB": 1_000**4,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "TiB": 1024**4,
}
_STAGE = re.compile(r"stage", re.IGNORECASE)


@dataclass
class Options:
    device: str
    baseline_image: str
    patched_image: str
    pdf_dir: Path
    tiers: tuple[MinerUTier, ...]
    repeats: int
    out: Path
    timeout: float
    leak_run: int


@dataclass
class Measurement:
    wall_s: float
    memory_peak_bytes: int | None
    gpu_rise_bytes: int | None
    middle_bytes: int
    stripped_bytes: int
    stage_lines: tuple[str, ...]
    patch_log: bool


@dataclass
class _PdfRun:
    baseline: list[Measurement] = field(default_factory=list)
    patched: list[Measurement] = field(default_factory=list)
    compared: list[CompareResult] = field(default_factory=list)
    baseline_docs: list[Any] = field(default_factory=list)
    patched_docs: list[Any] = field(default_factory=list)


class RunError(RuntimeError):
    """The run could not finish. The report still records the message."""


# Measured parses on one container before the other image gets the card.
# A batch may land a little over or under this so it ends on a whole PDF and tier.
_BATCH_PARSES = 30


def batch_cell_counts(cell_parses: int, cell_count: int, target: int = _BATCH_PARSES) -> list[int]:
    """How many cells go in each container visit.

    A cell is one PDF at one tier, and it holds ``cell_parses`` repeats. The visits share the
    cells evenly. Their parse counts stay near ``target``. One cell is never split, so a cell
    that is already past the target is its own visit.
    """
    if cell_count <= 0 or cell_parses <= 0:
        return []
    total = cell_parses * cell_count
    visits = min(cell_count, max(1, round(total / target)))
    while visits < cell_count and total / visits > target * 1.2:
        visits += 1
    base, extra = divmod(cell_count, visits)
    return [base + (1 if index < extra else 0) for index in range(visits)]


async def execute(options: Options) -> int:
    """Run the comparison and write the report. Return 0 when parity holds."""
    report: dict[str, Any] = {
        "device": options.device,
        "baseline_image": options.baseline_image,
        "patched_image": options.patched_image,
        "batch_parses": _BATCH_PARSES,
        "batches": [],
        "tiers": {},
        "leak_run": None,
        "error": None,
    }
    code = 0
    run_dir = _run_directory(options.out)
    try:
        pdfs = _pdfs(options.pdf_dir)
        warmup = _read(NOISE_PDF)
        runs = {tier: {name: _PdfRun() for name, _content in pdfs} for tier in options.tiers}
        code = await _batches(options, pdfs, warmup, runs, report, run_dir)
        for tier in options.tiers:
            tier_report, failed = _tier_body(runs[tier], options.device == "gpu")
            report["tiers"][tier] = tier_report
            code = max(code, failed)
        if options.leak_run:
            report["leak_run"] = await _leak(options, pdfs)
    except (RunError, MinerUError, OSError) as exc:
        report["error"] = str(exc)
        code = 1
        print(exc, file=sys.stderr)
    finally:
        _write_report(run_dir, report)
        _print_report(report, run_dir)
    return code


@dataclass(frozen=True)
class _Cell:
    tier: MinerUTier
    name: str
    content: bytes


async def _batches(
    options: Options,
    pdfs: Sequence[tuple[str, bytes]],
    warmup_bytes: bytes,
    runs: dict[MinerUTier, dict[str, _PdfRun]],
    report: dict[str, Any],
    run_dir: Path,
) -> int:
    """One container stays up for a batch of PDFs and tiers. The images alternate batches."""
    cells = [_Cell(tier, name, content) for tier in options.tiers for name, content in pdfs]
    counts = batch_cell_counts(options.repeats, len(cells))
    _say(
        f"{len(counts)} batch(es), "
        + ", ".join(str(count * options.repeats) for count in counts)
        + " parses"
    )
    start = 0
    for index, count in enumerate(counts):
        chunk = cells[start : start + count]
        start += count
        order = ("baseline", "patched") if index % 2 == 0 else ("patched", "baseline")
        report["batches"].append(
            {
                "parses": count * options.repeats,
                "first": order[0],
                "pdfs": sorted({cell.name for cell in chunk}),
                "tiers": [
                    tier for tier in options.tiers if any(cell.tier == tier for cell in chunk)
                ],
            }
        )
        for role in order:
            image = options.baseline_image if role == "baseline" else options.patched_image
            await _visit(options, image, role, chunk, warmup_bytes, runs, run_dir)
        for cell in chunk:
            run = runs[cell.tier][cell.name]
            for baseline, patched in zip(run.baseline_docs, run.patched_docs, strict=True):
                result = compare_documents(baseline, patched)
                run.compared.append(result)
    return 0


async def _visit(
    options: Options,
    image: str,
    role: str,
    chunk: Sequence[_Cell],
    warmup_bytes: bytes,
    runs: dict[MinerUTier, dict[str, _PdfRun]],
    run_dir: Path,
) -> None:
    tiers = tuple(dict.fromkeys(cell.tier for cell in chunk))
    async with _container(image, options.device, tiers):
        clients = {
            tier: MinerUClient(BASE_URL, options.timeout, _CONNECT_TIMEOUT_S, tier=tier)
            for tier in tiers
        }
        try:
            for tier in tiers:
                await _warmup(clients[tier], tier, warmup_bytes)
            for cell in chunk:
                run = runs[cell.tier][cell.name]
                slot = run.baseline if role == "baseline" else run.patched
                docs = run.baseline_docs if role == "baseline" else run.patched_docs
                for repeat in range(options.repeats):
                    _say(f"{role} {cell.tier} {cell.name} repeat {repeat + 1}/{options.repeats}")
                    document, measurement = await _parse(
                        clients[cell.tier], cell.name, cell.content, options.device == "gpu"
                    )
                    slot.append(measurement)
                    docs.append(document)
                    _write_middle(run_dir, role, cell.tier, cell.name, repeat + 1, document)
        finally:
            for client in clients.values():
                await client.aclose()


def _tier_body(runs: dict[str, _PdfRun], gpu: bool) -> tuple[dict[str, Any], int]:
    pdfs: dict[str, Any] = {}
    failed = 0
    worst_name: str | None = None
    worst_change: float | None = None
    for name, run in runs.items():
        baseline_jitter = repeat_jitter(run.baseline_docs)
        patched_jitter = repeat_jitter(run.patched_docs)
        diffs = stable_diffs(run.compared, baseline_jitter, patched_jitter)
        length_paths = length_jitter_paths(baseline_jitter, patched_jitter)
        grouped: dict[str, int] = {}
        for path in diffs:
            pattern = path_pattern(path)
            grouped[pattern] = grouped.get(pattern, 0) + 1
        leaks = list(dict.fromkeys(path for item in run.compared for path in item.leaks))
        errors = max((item.errors for item in run.compared), default=0)
        patch_log = any(sample.patch_log for sample in run.baseline + run.patched)
        real = [path for path in diffs if not under_length_jitter(path, length_paths)]
        hard = bool(leaks or errors or patch_log or real)
        inconclusive = bool(length_paths) and not hard
        ok = not hard and not inconclusive
        if not ok:
            failed = 1
        change = _changes(run, gpu)
        wall = change.get("wall_s")
        if isinstance(wall, float) and (worst_change is None or wall > worst_change):
            worst_name = name
            worst_change = wall
        pdfs[name] = {
            "ok": ok,
            "inconclusive": inconclusive,
            "length_jitter": list(length_paths),
            "patch_log": patch_log,
            "leaks": leaks,
            "diffs": list(diffs),
            "grouped": grouped,
            "table_html": [
                _table_html(item) for result in run.compared for item in result.table_html
            ],
            "errors": errors,
            "baseline_jitter": {
                "diffs": list(baseline_jitter.diffs),
                "table_html": list(baseline_jitter.table_html),
            },
            "patched_jitter": {
                "diffs": list(patched_jitter.diffs),
                "table_html": list(patched_jitter.table_html),
            },
            "baseline": _samples(run.baseline, gpu),
            "patched": _samples(run.patched, gpu),
            "change_percent": change,
        }
    return {
        "worst_pdf": {"name": worst_name, "wall_percent": worst_change},
        "pdfs": pdfs,
    }, failed


async def _leak(options: Options, pdfs: Sequence[tuple[str, bytes]]) -> dict[str, Any]:
    passes: list[dict[str, Any]] = []
    async with _container(options.patched_image, options.device, options.tiers):
        for tier in options.tiers:
            client = MinerUClient(BASE_URL, options.timeout, _CONNECT_TIMEOUT_S, tier=tier)
            try:
                for index in range(options.leak_run):
                    for name, content in pdfs:
                        _say(f"leak {index + 1}/{options.leak_run} {tier} {name}")
                        _document, measurement = await _parse(
                            client, name, content, options.device == "gpu"
                        )
                        row: dict[str, Any] = {
                            "pass": index + 1,
                            "tier": tier,
                            "pdf": name,
                            "wall_s": measurement.wall_s,
                            "memory_peak_bytes": measurement.memory_peak_bytes,
                        }
                        if options.device == "gpu":
                            row["gpu_rise_bytes"] = measurement.gpu_rise_bytes
                        passes.append(row)
            finally:
                await client.aclose()
    return {"passes": passes}


async def _warmup(client: MinerUClient, tier: str, warmup_bytes: bytes) -> None:
    _say(f"warm-up {tier} {NOISE_PDF.name}")
    await client.parse(filename=NOISE_PDF.name, content=warmup_bytes)


async def _parse(
    client: MinerUClient, name: str, content: bytes, gpu: bool
) -> tuple[Any, Measurement]:
    before_gpu = None
    if gpu:
        before_gpu = await _gpu_mib()
        if before_gpu is None:
            raise RunError("nvidia-smi did not report GPU memory")
    stop = asyncio.Event()
    followed = asyncio.create_task(_follow_logs(stop))
    sampled = asyncio.create_task(_sample(stop, gpu))
    started = time.perf_counter()
    try:
        document = await client.parse(filename=name, content=content)
    finally:
        wall_s = time.perf_counter() - started
        stop.set()
        memory_samples, gpu_samples = await sampled
        new_logs = await followed
    gpu_rise = _gpu_rise(before_gpu, gpu_samples) if gpu else None
    return document, Measurement(
        wall_s=wall_s,
        memory_peak_bytes=_peak(memory_samples),
        gpu_rise_bytes=gpu_rise,
        middle_bytes=json_size(document),
        stripped_bytes=json_size(stripped_document(document)),
        stage_lines=tuple(_stage_lines(new_logs)),
        patch_log=recorded_patch_failure(new_logs),
    )


@asynccontextmanager
async def _container(image: str, device: str, tiers: Sequence[MinerUTier]) -> AsyncIterator[None]:
    await _remove()
    args = ["docker", "run", "-d", "--name", CONTAINER, "-p", "127.0.0.1:8001:8000"]
    if device == "gpu":
        args.extend(["--gpus", "all", "--shm-size", "4g", "-e", "MINERU_DEVICE_MODE=cuda"])
    args.append(image)
    code, _out, err = await _command(*args)
    if code != 0:
        hint = ""
        if "already in use" in err.lower() or "already allocated" in err.lower():
            hint = " 127.0.0.1:8001 is in use. Stop the viewer container before this run."
        raise RunError(f"could not start {image}: {err.strip()}.{hint}")
    try:
        await _wait_health(image)
        served = await MinerUClient.served_tiers(BASE_URL)
        missing = [tier for tier in tiers if tier not in served]
        if missing:
            raise RunError(f"{image} does not serve {', '.join(missing)}")
        yield
    finally:
        await _remove()


async def _wait_health(image: str) -> None:
    deadline = time.monotonic() + _HEALTH_WAIT_S
    while time.monotonic() < deadline:
        if await MinerUClient.ping(BASE_URL):
            return
        await asyncio.sleep(2)
    raise RunError(f"{image} did not answer GET /v1/health within {_HEALTH_WAIT_S:g} s")


async def _sample(stop: asyncio.Event, gpu: bool) -> tuple[list[int], list[int]]:
    memory: list[int] = []
    used: list[int] = []
    while not stop.is_set():
        resident = _parse_memory(await _docker_stats())
        if resident is not None:
            memory.append(resident)
        if gpu:
            mib = await _gpu_mib()
            if mib is not None:
                used.append(mib)
        try:
            await asyncio.wait_for(stop.wait(), _SAMPLE_INTERVAL_S)
        except TimeoutError:
            continue
    return memory, used


async def _docker_stats() -> str:
    _code, out, _err = await _command(
        "docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", CONTAINER
    )
    return out


async def _gpu_mib() -> int | None:
    code, out, _err = await _command(
        "nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"
    )
    if code != 0:
        return None
    line = out.strip().splitlines()[0] if out.strip() else ""
    try:
        return int(line.split()[0])
    except (IndexError, ValueError):
        return None


async def _follow_logs(stop: asyncio.Event) -> str:
    """Lines written while ``stop`` is clear. ``--since 0s`` drops the log from earlier parses."""
    process = await asyncio.create_subprocess_exec(
        "docker",
        "logs",
        "-f",
        "--since",
        "0s",
        CONTAINER,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    chunks: list[bytes] = []

    async def _pump(stream: asyncio.StreamReader | None) -> None:
        if stream is None:
            return
        while True:
            block = await stream.read(65536)
            if not block:
                return
            chunks.append(block)

    pumps = (
        asyncio.create_task(_pump(process.stdout)),
        asyncio.create_task(_pump(process.stderr)),
    )
    await stop.wait()
    process.terminate()
    _done, pending = await asyncio.wait(pumps, timeout=5)
    for task in pending:
        task.cancel()
    if process.returncode is None:
        process.kill()
        await process.wait()
    return b"".join(chunks).decode(errors="replace")


async def _remove() -> None:
    await _command("docker", "rm", "-f", CONTAINER)


async def _command(*args: str) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await process.communicate()
    return process.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


def _pdfs(directory: Path) -> list[tuple[str, bytes]]:
    if not directory.is_dir():
        raise RunError(f"{directory} is not a directory")
    paths = sorted(path for path in directory.iterdir() if path.suffix.lower() == ".pdf")
    if not paths:
        raise RunError(f"{directory} has no PDF files")
    return [(path.name, _read(path)) for path in paths]


def _read(path: Path) -> bytes:
    if not path.is_file():
        raise RunError(f"missing {path}")
    return path.read_bytes()


def _parse_memory(text: str) -> int | None:
    match = _MEMORY.search(text)
    if match is None:
        return None
    scale = _MEMORY_SCALE.get(match.group(2))
    if scale is None:
        return None
    return int(float(match.group(1)) * scale)


def _peak(samples: Sequence[int]) -> int | None:
    return max(samples) if samples else None


def _gpu_rise(before: int | None, during: Sequence[int]) -> int | None:
    if before is None or not during:
        return None
    return max(0, max(during) - before) * 1024 * 1024


def _stage_lines(text: str) -> list[str]:
    return [
        line
        for line in text.splitlines()
        if _STAGE.search(line) and any(character.isdigit() for character in line)
    ]


def _samples(measurements: Sequence[Measurement], gpu: bool) -> dict[str, Any]:
    body: dict[str, Any] = {
        "wall_s": _numbers([item.wall_s for item in measurements]),
        "memory_peak_bytes": _numbers(
            [item.memory_peak_bytes for item in measurements if item.memory_peak_bytes is not None]
        ),
        "middle_bytes": _numbers([float(item.middle_bytes) for item in measurements]),
        "stripped_bytes": _numbers([float(item.stripped_bytes) for item in measurements]),
        "stage_lines": _unique(line for item in measurements for line in item.stage_lines),
    }
    if gpu:
        body["gpu_rise_bytes"] = _numbers(
            [item.gpu_rise_bytes for item in measurements if item.gpu_rise_bytes is not None]
        )
    return body


def _numbers(values: Sequence[int | float]) -> dict[str, Any]:
    return {
        "median": statistics.median(values) if values else None,
        "samples": list(values),
    }


def _changes(run: _PdfRun, gpu: bool) -> dict[str, float | None]:
    fields = ("wall_s", "memory_peak_bytes", "middle_bytes", "stripped_bytes")
    baseline = _samples(run.baseline, gpu)
    patched = _samples(run.patched, gpu)
    change: dict[str, float | None] = {}
    for name in fields:
        change[name] = _percent(baseline[name]["median"], patched[name]["median"])
    if gpu:
        change["gpu_rise_bytes"] = _percent(
            baseline["gpu_rise_bytes"]["median"], patched["gpu_rise_bytes"]["median"]
        )
    return change


def _percent(baseline: Any, patched: Any) -> float | None:
    if not isinstance(baseline, int | float) or not isinstance(patched, int | float):
        return None
    return percent_change(float(baseline), float(patched))


def _table_html(change: TableHtmlChange) -> dict[str, str]:
    return {"path": change.path, "baseline": change.baseline, "patched": change.patched}


def _unique(lines: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for line in lines:
        if line not in seen:
            seen.append(line)
    return seen


def _run_directory(out: Path) -> Path:
    """``out/<utc>/``. A second run in the same second gets a numeric suffix."""
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    directory = out / stamp
    suffix = 2
    while directory.exists():
        directory = out / f"{stamp}-{suffix}"
        suffix += 1
    directory.mkdir()
    return directory


def _write_middle(
    run_dir: Path, role: str, tier: str, name: str, repeat: int, document: Any
) -> None:
    """One middle.json, indented so a differing path can be opened and read."""
    directory = run_dir / role / tier / Path(name).stem
    directory.mkdir(parents=True, exist_ok=True)
    text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    (directory / f"{repeat}.json").write_text(text, encoding="utf-8")


def _write_report(run_dir: Path, report: dict[str, Any]) -> None:
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    (run_dir / "report.json").write_text(text, encoding="utf-8")


def _print_report(report: dict[str, Any], run_dir: Path) -> None:
    if report.get("error"):
        print(f"error: {report['error']}")
    if report.get("batches"):
        sizes = ", ".join(str(batch["parses"]) for batch in report["batches"])
        print(f"batches of {sizes} parses")
    print(f"{'tier':<10} {'pdf':<28} {'ok':<5} {'wall s':>14} {'wall %':>8} {'mem %':>8}")
    for tier, body in report["tiers"].items():
        for name, pdf in body["pdfs"].items():
            wall = pdf["change_percent"].get("wall_s")
            memory = pdf["change_percent"].get("memory_peak_bytes")
            base = pdf["baseline"]["wall_s"]["median"]
            patched = pdf["patched"]["wall_s"]["median"]
            mark = "inc" if pdf["inconclusive"] else str(pdf["ok"])
            print(
                f"{tier:<10} {name[:28]:<28} {mark:<5} "
                f"{_pair(base, patched):>14} {_pct(wall):>8} {_pct(memory):>8}"
            )
        worst = body["worst_pdf"]
        if worst["name"] is not None:
            print(f"  worst {worst['name']} wall {_pct(worst['wall_percent'])}")
        for name, pdf in body["pdfs"].items():
            if pdf["ok"]:
                continue
            if pdf["inconclusive"]:
                print(f"  {tier} {name} inconclusive")
                for path in pdf["length_jitter"]:
                    print(f"    {path}")
                for path in pdf["diffs"][:FIRST_PATHS]:
                    print(f"    {path}")
                continue
            print(f"  {tier} {name} failed")
            for path in pdf["diffs"][:FIRST_PATHS]:
                print(f"    {path}")
            for path in pdf["length_jitter"]:
                print(f"    length {path}")
            if pdf["leaks"]:
                print(f"    leaked {', '.join(pdf['leaks'])}")
            if pdf["errors"]:
                print(f"    errors {pdf['errors']}")
            if pdf["patch_log"]:
                print("    patch function failed in the container log")
            if pdf["table_html"]:
                print(f"    table html changes {len(pdf['table_html'])}")
        for name, pdf in body["pdfs"].items():
            for label in ("baseline_jitter", "patched_jitter"):
                found = pdf[label]
                if found["diffs"] or found["table_html"]:
                    print(
                        f"  {tier} {name} {label} {len(found['diffs'])} paths, "
                        f"{len(found['table_html'])} table html"
                    )
    print(f"wrote {run_dir / 'report.json'}")


def _pair(baseline: Any, patched: Any) -> str:
    if not isinstance(baseline, int | float) or not isinstance(patched, int | float):
        return "-"
    return f"{baseline:.1f}/{patched:.1f}"


def _pct(value: Any) -> str:
    if not isinstance(value, int | float):
        return "-"
    return f"{value:.1f}"


def _say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
