"""Regression tests for PR 2 production quality and correctness fixes."""

from __future__ import annotations

import asyncio
import http.client
import importlib.util
import math
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import yaml
from fastapi.testclient import TestClient
from stubs import StubArtifactStorage, StubJobs, StubParseQueue

from bioparser.db import job_ets_edits as job_ets_edit_queries
from bioparser.db.documents import Document
from bioparser.db.engine import DatabaseError
from bioparser.db.jobs import Job
from bioparser.ets.dates import parse_date
from bioparser.ets.edits import CellEdit, StoredEdit, apply_job_edits, validate_new_cell_values
from bioparser.ets.models import EtsRow
from bioparser.ets.numbers import parse_integer
from bioparser.ets.vocab import match_sex
from bioparser.extract.backend.default.blocks import DOC_CONTEXT_CHARS, enrich_head
from bioparser.extract.backend.default.grounding import _canon_decimal
from bioparser.extract.backend.default.postprocess import (
    STAGE_PATTERNS,
    _effective_captions,
    _found_context,
    _taxa_pattern,
    article_context_fields,
    article_trait_names,
)
from bioparser.extract.backend.default.table_grid import (
    GridCell,
    LinkedItem,
    TableGrid,
    is_value_cell,
    name_pattern,
)
from bioparser.extract.backend.default.voting import norm_value, numbers_in, vote_context
from bioparser.jobs.queue.dramatiq import DramatiqJobConsumer, DramatiqJobSubmitter
from bioparser.jobs.queue.dramatiq import redis_queue as rq_module
from bioparser.jobs.state import JobState
from bioparser.parser.backend.mineru import glyph_wire
from bioparser.parser.backend.mineru.tables import _HTMLTableParser
from bioparser.worker.health import LivenessServer

ROOT = Path(__file__).resolve().parents[1]
MINIMAL_PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def test_db_models_declare_created_at_list_indexes() -> None:
    job_indexes = {idx.name for idx in Job.metadata.tables["jobs"].indexes}
    doc_indexes = {idx.name for idx in Document.metadata.tables["documents"].indexes}
    assert "jobs_active_created_at_idx" in job_indexes
    assert "documents_created_at_idx" in doc_indexes


def test_list_jobs_and_documents_support_limit_and_offset(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    _storage, jobs, _queue, _events = stub_api_adapters
    for idx in range(5):
        checksum = f"{idx:064x}"
        client.post(
            "/api/documents",
            files={
                "file": (f"paper-{idx}.pdf", MINIMAL_PDF + f"%{idx}".encode(), "application/pdf")
            },
        )
        jid = uuid4()
        jobs.states[str(jid)] = JobState(
            job_id=jid,
            status="queued",
            parser="mineru",
            extractor="default",
            document_checksum=next(iter(jobs.documents)),
            created_at=datetime(2026, 12, 1, 0, idx, tzinfo=UTC),
        )
        del checksum

    page1 = client.get("/api/documents?limit=2&offset=0")
    page2 = client.get("/api/documents?limit=2&offset=2")
    assert page1.status_code == 200 and len(page1.json()) == 2
    assert page1.headers["X-Total-Count"] == "5"
    assert page2.status_code == 200 and len(page2.json()) == 2
    assert page1.json()[0]["checksum"] != page2.json()[0]["checksum"]
    assert client.get("/api/documents?limit=0").status_code == 422
    assert client.get("/api/documents?limit=501").status_code == 422

    jpage1 = client.get("/api/jobs?limit=2&offset=0")
    jpage2 = client.get("/api/jobs?limit=2&offset=2")
    assert jpage1.status_code == 200 and len(jpage1.json()) == 2
    assert jpage1.headers["X-Total-Count"] == "5"
    assert jpage2.status_code == 200 and len(jpage2.json()) == 2
    assert jpage1.json()[0]["job_id"] != jpage2.json()[0]["job_id"]
    assert client.get("/api/jobs?limit=501").status_code == 422

    doc_checksum = next(iter(jobs.documents))
    dj1 = client.get(f"/api/documents/{doc_checksum}/jobs?limit=2&offset=0")
    dj_past = client.get(f"/api/documents/{doc_checksum}/jobs?limit=2&offset=10")
    assert dj1.status_code == 200 and len(dj1.json()) == 2
    assert dj_past.status_code == 200 and dj_past.json() == []
    assert client.get(f"/api/documents/{doc_checksum}/jobs?limit=501").status_code == 422


def test_create_app_factory_builds_isolated_app_with_all_routes() -> None:
    from bioparser.api.app import create_app

    app1 = create_app()
    app2 = create_app()
    assert app1 is not app2
    paths = {getattr(r, "path", "") for r in app1.routes}
    for expected in (
        "/health",
        "/ready",
        "/api/documents",
        "/api/extractions",
        "/api/jobs",
        "/api/jobs/{job_id}",
        "/api/jobs/{job_id}/ets",
        "/api/jobs/{job_id}/ets/edits",
        "/api/upload-limits",
    ):
        assert expected in paths


def test_apply_edits_batches_deletes_and_upserts_into_at_most_two_queries() -> None:
    executed: list[object] = []

    class RecordingConn:
        async def execute(self, stmt: object) -> None:
            executed.append(stmt)

    edits = [
        CellEdit(0, "verbatimTraitValue", "10"),
        CellEdit(0, "verbatimTraitValue", "12"),  # coalesced with above
        CellEdit(1, "age", "4"),
        CellEdit(2, "sex", None),
        CellEdit(3, "country", None),
    ]
    asyncio.run(job_ets_edit_queries.apply_edits(RecordingConn(), uuid4(), edits))  # type: ignore[arg-type]
    # Exactly 1 batched DELETE + 1 batched INSERT ... ON CONFLICT
    assert len(executed) == 2


def test_curator_ets_edits_revalidate_columns_and_support_mixed_sex() -> None:
    assert match_sex("Mixed") == "mixed"
    validate_new_cell_values([CellEdit(0, "sex", "Mixed")])

    row = EtsRow.model_validate(
        {
            "verbatimTraitName": "body mass",
            "measurementID": "1",
            "warnings": "not_numeric:individualCount",
            "verbatimTraitValue": "10",
            "individualCount": "bad",
        }
    )

    # Invalid numeric/coordinate/bounds/date/country edits retain warnings rather than stripping them.
    edited = apply_job_edits(
        [row],
        [
            StoredEdit(0, "individualCount", "abc"),
            StoredEdit(0, "decimalLatitude", "999"),
            StoredEdit(0, "measurementValue_min", "20"),
            StoredEdit(0, "measurementValue_max", "5"),
            StoredEdit(0, "year", "2023"),
            StoredEdit(0, "month", "2"),
            StoredEdit(0, "day", "30"),
            StoredEdit(0, "eventDate", "not-a-date"),
            StoredEdit(0, "countryCode", "INVALID"),
            StoredEdit(0, "sex", "Mixed"),
        ],
    )[0]
    assert edited.sex == "mixed"
    assert "not_numeric:individualCount" in edited.warnings
    assert "out_of_range:decimalLatitude" in edited.warnings
    assert "bounds_reversed:measurementValue_min,measurementValue_max" in edited.warnings
    assert "not_a_date:year,month,day" in edited.warnings
    assert "not_a_date:eventDate" in edited.warnings
    assert "not_in_vocabulary:countryCode" in edited.warnings

    # Valid edits clear the warnings.
    fixed = apply_job_edits(
        [row],
        [
            StoredEdit(0, "individualCount", "5"),
            StoredEdit(0, "decimalLatitude", "60.17"),
            StoredEdit(0, "measurementValue_min", "5"),
            StoredEdit(0, "measurementValue_max", "20"),
            StoredEdit(0, "year", "2023"),
            StoredEdit(0, "month", "2"),
            StoredEdit(0, "day", "28"),
            StoredEdit(0, "eventDate", "2023-02-28"),
            StoredEdit(0, "countryCode", "FI"),
        ],
    )[0]
    assert "not_numeric:individualCount" not in fixed.warnings
    assert "out_of_range:decimalLatitude" not in fixed.warnings
    assert "bounds_reversed" not in fixed.warnings
    assert "not_a_date" not in fixed.warnings
    assert "not_in_vocabulary:countryCode" not in fixed.warnings
    assert "hand_edited:individualCount" in fixed.warnings


def test_orphan_pdf_cleaned_up_on_db_error_only_when_newly_created(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    storage, jobs, _queue, _events = stub_api_adapters
    # 1) When DB insert fails but DB confirms no document row exists -> orphan PDF deleted.
    jobs.doc_create_error = DatabaseError("constraint or transient error")
    resp = client.post(
        "/api/documents",
        files={"file": ("orphan.pdf", MINIMAL_PDF, "application/pdf")},
    )
    assert resp.status_code == 503
    assert storage.artifacts == {}

    # 2) When DB is completely unreachable (both create and verification get fail) -> keep blob
    # so we never race-delete a blob that another worker may have committed.
    jobs.doc_create_error = DatabaseError("db down")
    jobs.doc_get_error = DatabaseError("db still down")
    resp_down = client.post(
        "/api/documents",
        files={"file": ("keep-on-outage.pdf", MINIMAL_PDF, "application/pdf")},
    )
    assert resp_down.status_code == 503
    assert len(storage.artifacts) == 1

    # 3) Also accepts empty MIME type or application/x-pdf when %PDF- magic is valid.
    storage.artifacts.clear()
    jobs.doc_create_error = None
    jobs.doc_get_error = None
    resp_empty = client.post(
        "/api/documents",
        files={"file": ("no-mime.pdf", MINIMAL_PDF, "")},
    )
    assert resp_empty.status_code == 201


def test_liveness_server_reflects_health_check_callback() -> None:
    healthy = True
    server = LivenessServer(0, check=lambda: healthy)
    server.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        conn.request("GET", "/health")
        assert conn.getresponse().status == 200
        conn.close()

        healthy = False
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        assert resp.status == 503
        assert resp.read() == b'{"status":"unhealthy"}'
        conn.close()
    finally:
        server.close()


def test_queue_close_and_bounded_blocking_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    from dramatiq.brokers.redis import RedisBroker
    from dramatiq.brokers.stub import StubBroker
    from pydantic import BaseModel

    # Verify _close_broker actually closes RedisBroker.client and disconnects its pool.
    redis_client = MagicMock()
    redis_pool = MagicMock()
    redis_client.connection_pool = redis_pool
    redis_broker = MagicMock(spec=RedisBroker)
    redis_broker.actors = {}
    redis_broker.middleware = []
    redis_broker.client = redis_client
    sub = DramatiqJobSubmitter(name="test_q", broker=redis_broker)
    sub.close()
    redis_broker.close.assert_called_once()
    redis_client.close.assert_called_once()
    redis_pool.disconnect.assert_called_once()

    consumer_broker = StubBroker()
    closed = False
    orig_close = consumer_broker.close

    def _spy_close() -> None:
        nonlocal closed
        closed = True
        orig_close()

    monkeypatch.setattr(consumer_broker, "close", _spy_close)

    class _Msg(BaseModel):
        x: int

    consumer = DramatiqJobConsumer(name="test_c", model=_Msg, broker=consumer_broker)
    assert consumer.is_healthy() is True

    # Verify is_healthy() detects a stopped EventLoopThread directly.
    import logging

    from dramatiq.asyncio import EventLoopThread

    loop_thread: Any = EventLoopThread(logging.getLogger(__name__))
    loop_thread.start()
    try:
        fake_worker = MagicMock()
        fake_worker.workers = [threading.current_thread()]
        fake_worker.consumers = {"default": threading.current_thread()}
        consumer._worker = fake_worker
        consumer._loop_thread = loop_thread
        assert consumer.is_healthy() is True
    finally:
        loop_thread.stop()
    assert consumer.is_healthy() is False
    consumer._worker = None
    consumer._loop_thread = None

    release = threading.Event()
    import concurrent.futures

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    pool.submit(release.wait, 5.0)
    consumer._blocking = pool
    monkeypatch.setattr(rq_module, "_SHUTDOWN_CLEANUP_S", 0.05)

    t0 = time.monotonic()
    consumer._close_blocking()
    elapsed = time.monotonic() - t0
    release.set()
    assert elapsed < 1.0
    consumer.close()
    assert closed is True


def test_container_status_recovers_after_transient_heartbeat_error_and_prunes_state(
    tmp_path: Path,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "container_status_pr2", ROOT / "docker" / "container-status" / "container_status.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    class _StepMonitor:
        def __init__(self) -> None:
            self.logs: list[tuple[str, str]] = []

        def step(self) -> bool:
            return True

        def log(self, level: str, message: str) -> None:
            self.logs.append((level, message))

    class _TwoStepStop(threading.Event):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def wait(self, timeout: float | None = None) -> bool:
            self.calls += 1
            if self.calls >= 2:
                self.set()
            return True

    heartbeat = tmp_path / "hb"
    original_touch = Path.touch
    attempts = 0

    def flaky_touch(self: Path, *args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("transient disk full")
        original_touch(self, *args, **kwargs)

    mon = _StepMonitor()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Path, "touch", flaky_touch)
        mod.run(mon, _TwoStepStop(), poll_seconds=0.01, heartbeat=heartbeat)
    assert attempts == 2
    assert heartbeat.exists()
    assert any(level == "warn" for level, _ in mon.logs)
    assert any(level == "info" and "writable again" in msg for level, msg in mon.logs)

    # Monitor prunes removed containers from _health and _exits.
    class _FakeDocker:
        def events(self, project: str, *, since_ns: int, until_ns: int) -> list[Any]:
            return []

        def containers(self, project: str) -> list[Any]:
            return [
                mod.Container(
                    container_id="alive-1",
                    service="api",
                    name="proj-api-1",
                    state="running",
                    health="healthy",
                    exit_code=None,
                )
            ]

    real_mon = mod.Monitor(_FakeDocker(), "proj", lambda _r: None, snapshot_seconds=60.0)
    real_mon._health["dead-id"] = "unhealthy"
    real_mon._exits["proj-old-1"] = "failed"
    assert real_mon.step() is True
    assert "dead-id" not in real_mon._health
    assert "proj-old-1" not in real_mon._exits


def test_extraction_domain_correctness_fixes() -> None:
    # 1. Multi-hop _effective_captions (p3 -> p2 -> p1) + cycle safety.
    t1 = TableGrid("t1", 1, [], caption="Table 1. Body mass (g)", footnotes=[("f1", "SD shown")])
    t2 = TableGrid("t2", 2, [], caption="Table 1 (continued)", continues="t1")
    t3 = TableGrid("t3", 3, [], caption="Table 1 (continued)", continues="t2")
    caps = _effective_captions(t3, {"t1": t1, "t2": t2, "t3": t3})
    assert any("Body mass (g)" in c for c in caps)
    assert "SD shown" in caps

    # Cycle guard does not infinite-loop.
    cyc1 = TableGrid("c1", 1, [], caption="Table 2", continues="c2")
    cyc2 = TableGrid("c2", 2, [], caption="Table 2 cont.", continues="c1")
    assert len(_effective_captions(cyc1, {"c1": cyc1, "c2": cyc2})) == 2

    # 2. _found_context returns all lifeStage matches ("adult and juvenile").
    assert set(
        _found_context(["adult and juvenile"], STAGE_PATTERNS, "lifeStage", labels=False)
    ) == {
        "Juvenile",
        "Adult",
    }

    # 3. _STATISTIC does not pick compass "SE" in "SE Brazil (mean ± standard deviation)",
    # and cell-level "SD" takes precedence over caption-level "standard error".
    item = LinkedItem(
        record={
            "verbatimTraitName": "body mass",
            "verbatimTraitValue": "12.5",
            "dispersion": "1.2",
        },
        block_id="b1",
        sentence="Specimens from SE Brazil (mean ± standard deviation).",
    )
    article_context_fields([item], {})
    assert item.record.get("statisticalMethod", "").lower() == "standard deviation"

    prec_grid = TableGrid(
        "tb_prec",
        1,
        [
            [GridCell(0, 0, "Trait"), GridCell(0, 1, "Mean ± SD")],
            [GridCell(1, 0, "Mass"), GridCell(1, 1, "12 ± 1")],
        ],
        caption="Table 1. Values are standard error unless noted.",
    )
    prec_item = LinkedItem(
        record={"verbatimTraitName": "Mass", "verbatimTraitValue": "12", "dispersion": "1"},
        block_id="tb_prec",
        table_id="tb_prec",
        cells=((1, 1),),
    )
    article_context_fields([prec_item], {"tb_prec": prec_grid})
    assert prec_item.record.get("statisticalMethod") == "SD"

    # 4. 2-word trait abbreviation does not falsely rename "tail length" to "BL",
    # and punctuation-only expansions never vacantly match.
    c_hdr = GridCell(0, 0, "Trait")
    c_val_hdr = GridCell(0, 1, "Mean")
    c_bl = GridCell(1, 0, "BL")
    c_val = GridCell(1, 1, "45.2")
    grid = TableGrid("tb", 1, [[c_hdr, c_val_hdr], [c_bl, c_val]])
    t_item = LinkedItem(
        record={"verbatimTraitName": "tail length", "verbatimTraitValue": "45.2"},
        block_id="tb",
        table_id="tb",
        cells=((1, 1),),
    )
    article_trait_names(
        [t_item], {"tb": grid}, full_text="Abbreviations: body length (BL), --- (ZZ)."
    )
    assert t_item.record["verbatimTraitName"] == "tail length"

    # 5. Genus prefix matching rejects "Mi. ater" for "Myotis ater".
    pat = name_pattern("Myotis ater")
    assert pat is not None
    assert pat.search("M. ater") and pat.search("My. ater") and pat.search("Myo. ater")
    assert not pat.search("Mi. ater")
    taxa_pat = _taxa_pattern(frozenset({"Myotis"}))
    assert taxa_pat is not None
    assert taxa_pat.search("Myo. ater")
    assert not taxa_pat.search("Mi. ater")

    # 6. Ordinals like "2^nd" are not value cells; real footnotes like "12.5^a" still are.
    assert not is_value_cell("2^nd")
    assert not is_value_cell("1^st")
    assert is_value_cell("12.5^a")

    # 7. _canon_decimal treats "1,234" as thousands separator and rejects "_".
    assert _canon_decimal("1,234") == "1234"
    assert _canon_decimal("15,5") == "15.5"
    assert _canon_decimal("1_2") is None

    # 8. numbers_in("5.0") / ("5,0") keeps "5"; norm_value("1_2") does not become "12".
    assert numbers_in("5.0") == {"5"}
    assert numbers_in("5,0") == {"5"}
    assert norm_value("1_2") == "1_2"

    # 9. vote_context separates distinct observations sharing a mean when SD/n differ.
    male = {
        "verbatimScientificName": "Mus musculus",
        "verbatimTraitName": "body mass",
        "verbatimTraitValue": "15.0",
        "dispersion": "1.1",
        "individualCount": "10",
        "sex": "Male",
        "_taxon_key": "mus musculus",
    }
    female = {
        "verbatimScientificName": "Mus musculus",
        "verbatimTraitName": "body mass",
        "verbatimTraitValue": "15.0",
        "dispersion": "2.4",
        "individualCount": "12",
        "sex": "Female",
        "_taxon_key": "mus musculus",
    }
    voted = vote_context([male, female], [[male, female], [male, female]])
    assert [r["sex"] for r in voted] == ["Male", "Female"]

    # 10. enrich_head respects DOC_CONTEXT_CHARS budget for continued table captions.
    prev = "\n\n".join(f"Table {i}. " + ("measurement details " * 30) for i in range(1, 6))
    cur = "\n\n".join(f"Table {i} (continued)" for i in range(1, 6))
    enriched = enrich_head([prev, cur], 1, "Title")
    ctx = enriched.split("<context>\n", 1)[1].rsplit("\n</context>", 1)[0]
    assert len(ctx) <= DOC_CONTEXT_CHARS


def test_parser_and_ets_edge_cases() -> None:
    # Unclosed <td>/<th> implicitly closed on new <td>/<th>/<tr>/</table> and EOF close().
    parser = _HTMLTableParser()
    parser.feed("<table><tr><th>Trait<th>Value<tr><td>Mass<td>12.5")
    parser.close()
    assert [(c.row, c.column, c.text) for c in parser.cells] == [
        (0, 0, "Trait"),
        (0, 1, "Value"),
        (1, 0, "Mass"),
        (1, 1, "12.5"),
    ]

    # glyph_wire rejects NaN, Inf, and overflowing integers.
    assert glyph_wire._number(float("nan")) is None
    assert glyph_wire._number(float("inf")) is None
    assert glyph_wire._number(float("-inf")) is None
    assert glyph_wire._number(10**400) is None
    assert math.isfinite(glyph_wire._clamp(float("nan")))

    # Locale-independent English dates.
    assert parse_date("15 March 2023") == "2023-03-15"
    assert parse_date("Sept. 2021") == "2021-09"
    assert parse_date("2020-Feb-09") == "2020-02-09"

    # ETS integer parsing strips whitespace, normalizes Unicode minus, rejects non-ASCII digits.
    assert parse_integer(" −42 ") == -42
    assert parse_integer("٣") is None


def test_infra_config_scripts_and_patchkit_reliability(tmp_path: Path) -> None:
    cm = yaml.safe_load(
        (ROOT / "manifests" / "bioparser-configmap.yaml").read_text(encoding="utf-8")
    )
    assert "BIOPARSER_MINERU_TIMEOUT_SECONDS" not in cm["data"]
    assert cm["data"]["BIOPARSER_EXTRACT_DECISION_THRESHOLD"] == "0.75"

    cpu = yaml.safe_load((ROOT / "docker-compose.cpu.yml").read_text(encoding="utf-8"))
    gpu = yaml.safe_load((ROOT / "docker-compose.gpu.yml").read_text(encoding="utf-8"))
    assert cpu["services"]["vllm"]["memswap_limit"] == cpu["services"]["vllm"]["mem_limit"]
    assert gpu["services"]["vllm"]["memswap_limit"] == gpu["services"]["vllm"]["mem_limit"]

    compose_text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    ci_text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "./manifests/okd-apply.sh validate" in ci_text
    assert "redis:8.12.0@" in compose_text and "redis:8.12.0@" in ci_text
    assert "postgres:19.0@" in compose_text and "postgres:19.0@" in ci_text

    # patchkit hooks rejects ambiguous multiple matches; guard rate-limits logs.
    sys.path.insert(0, str(ROOT / "docker" / "patches"))
    from patchkit import guard, hooks

    site = tmp_path / "site"
    (site / "pkg").mkdir(parents=True)
    (site / "pkg" / "dup.py").write_text("x = 1\nx = 1\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="expected exactly 1"):
        hooks.apply_hook(site, hooks.Hook(path="pkg/dup.py", old="x = 1", new="x = 2"))

    guard._reported.clear()
    with pytest.MonkeyPatch.context() as mp:
        now = [100.0]
        mp.setattr("patchkit.guard.time.monotonic", lambda: now[0])
        logged: list[str] = []
        mp.setattr(guard._LOG, "exception", lambda _fmt, name: logged.append(name))
        guard._log_once("fn_a")
        guard._log_once("fn_a")
        assert len(logged) == 1
        now[0] += guard._LOG_INTERVAL_SECONDS + 1.0
        guard._log_once("fn_a")
        assert len(logged) == 2


@pytest.mark.skipif(os.name != "posix", reason="bioparser-compose is a POSIX shell wrapper")
def test_bioparser_compose_preserves_newline_arguments(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    capture = tmp_path / "captured.txt"
    docker_stub = fake_bin / "docker"
    docker_stub.write_text(
        f'#!/bin/sh\nshift\nprintf "%s\\0" "$@" > "{capture}"\n',
        encoding="utf-8",
    )
    docker_stub.chmod(0o755)
    env = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "COMPOSE_FILE": "docker-compose.yml",
    }
    res = subprocess.run(
        ["sh", str(ROOT / "bioparser-compose"), "run", "api", "line1\nline2"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert res.returncode == 0
    captured = capture.read_bytes().split(b"\x00")[:-1]
    assert captured == [b"run", b"api", b"line1\nline2"]
