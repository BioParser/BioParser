"""container-status: the container states it logs for the uptime panels."""

import io
import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "docker" / "container-status"))

from container_status import (
    STATE_CODES,
    Container,
    DockerAPI,
    DockerAPIError,
    Monitor,
    Record,
    Settings,
    heartbeat_is_fresh,
    json_lines,
    main,
    run,
    snapshot_record,
    status_of,
)

PROJECT = "bioparser"
SECOND = 1_000_000_000
START = 1_765_000_000 * SECOND
CONTAINER_ID = "c0ffee" * 10 + "abcd"


def _summary(
    status: str, state: str, *, service: str = "parser-worker", **extra: object
) -> dict[str, object]:
    return {
        "Id": CONTAINER_ID,
        "Names": [f"/bioparser-{service}-1"],
        "Labels": {"com.docker.compose.service": service, "com.docker.compose.project": PROJECT},
        "State": state,
        "Status": status,
        **extra,
    }


@pytest.mark.parametrize(
    ("status", "state", "health", "exit_code", "expected"),
    [
        ("Up 2 hours (healthy)", "running", "healthy", None, "up"),
        ("Up 3 minutes", "running", "none", None, "up"),
        ("Up 5 seconds (health: starting)", "running", "starting", None, "starting"),
        ("Up 1 minute (unhealthy)", "running", "unhealthy", None, "unhealthy"),
        ("Restarting (1) 4 seconds ago", "restarting", "none", 1, "restarting"),
        ("Exited (0) 2 minutes ago", "exited", "none", 0, "stopped"),
        ("Exited (143) 2 minutes ago", "exited", "none", 143, "stopped"),  # SIGTERM
        ("Exited (130) 2 minutes ago", "exited", "none", 130, "stopped"),  # SIGINT
        ("Exited (137) 2 minutes ago", "exited", "none", 137, "failed"),
        ("Up 2 hours (Paused)", "paused", "none", None, "stopped"),
        ("Created", "created", "none", None, "stopped"),
        ("Dead", "dead", "none", None, "failed"),
    ],
)
def test_a_container_gets_its_health_exit_code_and_status_from_the_list(
    status: str, state: str, health: str, exit_code: int | None, expected: str
) -> None:
    container = Container.from_api(_summary(status, state))

    assert container.name == "bioparser-parser-worker-1"
    assert container.service == "parser-worker"
    assert (container.state, container.health, container.exit_code) == (state, health, exit_code)
    assert container.status == expected


def test_the_health_field_of_newer_docker_wins_over_the_status_text() -> None:
    summary = _summary("Up 2 hours", "running", Health={"Status": "unhealthy", "FailingStreak": 3})

    assert Container.from_api(summary).status == "unhealthy"


def test_a_container_without_compose_labels_is_named_by_its_container_name() -> None:
    container = Container.from_api({"Names": ["/other"], "State": "running", "Status": "Up 1 s"})

    assert container.service == "other"


def test_status_codes_rank_worse_states_higher() -> None:
    order = ["up", "starting", "stopped", "unhealthy", "restarting", "failed"]

    assert sorted(STATE_CODES, key=STATE_CODES.__getitem__) == order
    assert status_of("exited", "none", None) == "failed"


def test_a_snapshot_record_has_the_fields_the_dashboards_read() -> None:
    up = Container.from_api(_summary("Up 2 hours (healthy)", "running"))
    record = snapshot_record(up, START, trigger="interval")

    assert record == {
        "time": "2025-12-06T05:46:40.000+00:00",
        "level": "info",
        "msg": "container state",
        "kind": "snapshot",
        "trigger": "interval",
        "service": "parser-worker",
        "container_name": "bioparser-parser-worker-1",
        "state": "running",
        "health": "healthy",
        "status": "up",
        "state_code": 0,
        "up": 1,
    }
    exited = Container.from_api(_summary("Exited (1) 1 s ago", "exited"))
    failed = snapshot_record(exited, START, trigger="interval")
    assert (failed["status"], failed["state_code"], failed["up"]) == ("failed", 5, 0)
    assert failed["exit_code"] == 1


class FakeDocker:
    def __init__(self) -> None:
        self.listed: list[dict[str, object]] = []
        self.fail = False

    def containers(self, project: str) -> list[Container]:
        assert project == PROJECT
        if self.fail:
            raise DockerAPIError("GET /containers/json failed: ConnectionRefusedError")
        return [Container.from_api(item) for item in self.listed]


class Clock:
    def __init__(self) -> None:
        self.ns = START
        self.seconds = 0.0

    def advance(self, seconds: float) -> None:
        self.ns += int(seconds * SECOND)
        self.seconds += seconds


@pytest.fixture
def docker() -> FakeDocker:
    fake = FakeDocker()
    fake.listed = [_summary("Up 2 hours (healthy)", "running")]
    return fake


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def records() -> list[Record]:
    return []


@pytest.fixture
def monitor(docker: FakeDocker, clock: Clock, records: list[Record]) -> Monitor:
    return Monitor(
        docker,
        PROJECT,
        records.append,
        snapshot_seconds=60,
        clock_ns=lambda: clock.ns,
        monotonic=lambda: clock.seconds,
    )


def test_containers_are_logged_at_the_start_and_then_once_per_interval(
    monitor: Monitor, clock: Clock, records: list[Record]
) -> None:
    assert monitor.step()
    clock.advance(5)
    assert monitor.step()
    clock.advance(55)
    assert monitor.step()

    assert [(record["kind"], record["trigger"]) for record in records] == [
        ("snapshot", "interval"),
        ("snapshot", "interval"),
    ]


def test_a_docker_failure_is_logged_once_and_the_list_is_read_again_later(
    monitor: Monitor, docker: FakeDocker, clock: Clock, records: list[Record]
) -> None:
    monitor.step()
    records.clear()
    docker.fail = True
    clock.advance(5)
    assert not monitor.step()
    clock.advance(5)
    assert not monitor.step()

    error = "GET /containers/json failed: ConnectionRefusedError"
    assert [(record["level"], record["msg"]) for record in records] == [
        ("warn", f"cannot read the Docker API: {error}. Trying again"),
    ]

    docker.fail = False
    clock.advance(5)
    assert monitor.step()
    assert records[-1]["msg"] == "the Docker API answers again"


def test_json_lines_writes_one_json_object_per_line() -> None:
    stream = io.StringIO()
    emit = json_lines(stream)
    emit({"level": "info", "msg": "a"})
    emit({"level": "info", "msg": "b"})

    assert [json.loads(line)["msg"] for line in stream.getvalue().splitlines()] == ["a", "b"]


class _StopAfterOneStep(threading.Event):
    def wait(self, timeout: float | None = None) -> bool:
        self.set()
        return True


def test_run_writes_the_heartbeat_after_a_good_step(monitor: Monitor, tmp_path: Path) -> None:
    heartbeat = tmp_path / "heartbeat"

    run(monitor, _StopAfterOneStep(), poll_seconds=5, heartbeat=heartbeat)

    assert heartbeat_is_fresh(heartbeat, 60)


def test_run_writes_no_heartbeat_while_docker_fails(
    monitor: Monitor, docker: FakeDocker, tmp_path: Path
) -> None:
    heartbeat = tmp_path / "heartbeat"
    docker.fail = True

    run(monitor, _StopAfterOneStep(), poll_seconds=5, heartbeat=heartbeat)

    assert not heartbeat.exists()


def test_the_heartbeat_check_fails_when_the_file_is_old_or_missing(tmp_path: Path) -> None:
    heartbeat = tmp_path / "heartbeat"
    assert not heartbeat_is_fresh(heartbeat, 60)

    heartbeat.touch()
    modified = heartbeat.stat().st_mtime
    assert heartbeat_is_fresh(heartbeat, 60, now=modified + 59)
    assert not heartbeat_is_fresh(heartbeat, 60, now=modified + 61)
    assert not heartbeat_is_fresh(heartbeat, 60, now=modified - 10)  # the clock went back


def test_main_checks_the_heartbeat(tmp_path: Path) -> None:
    heartbeat = tmp_path / "heartbeat"
    env = {"COMPOSE_PROJECT_NAME": PROJECT, "CONTAINER_STATUS_HEARTBEAT": str(heartbeat)}

    assert main(["--check-heartbeat"], env) == 1
    heartbeat.touch()
    assert main(["--check-heartbeat"], env) == 0


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"COMPOSE_PROJECT_NAME": PROJECT, "CONTAINER_STATUS_POLL_SECONDS": "0"},
        {"COMPOSE_PROJECT_NAME": PROJECT, "CONTAINER_STATUS_POLL_SECONDS": "soon"},
        {"COMPOSE_PROJECT_NAME": PROJECT, "CONTAINER_STATUS_POLL_SECONDS": "inf"},
        {"COMPOSE_PROJECT_NAME": PROJECT, "CONTAINER_STATUS_SNAPSHOT_SECONDS": "1"},
        {"COMPOSE_PROJECT_NAME": PROJECT, "DOCKER_HOST": "unix:///var/run/docker.sock"},
    ],
)
def test_main_refuses_a_wrong_setting(env: dict[str, str]) -> None:
    assert main([], env) == 2


def test_settings_have_safe_defaults() -> None:
    settings = Settings.from_env({"COMPOSE_PROJECT_NAME": PROJECT})

    assert (settings.poll_seconds, settings.snapshot_seconds) == (5, 60)
    assert settings.docker_host == "tcp://docker-api:2375"
    assert settings.heartbeat_max_age == 60


class _DockerHandler(BaseHTTPRequestHandler):
    requests: ClassVar[list[tuple[str, dict[str, list[str]]]]] = []
    forbidden: ClassVar[bool] = False

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        self.requests.append((url.path, parse_qs(url.query)))
        if self.forbidden:
            self._send(403, b"Forbidden\n")
        elif url.path == "/containers/json":
            self._send(200, json.dumps([_summary("Up 1 hour (healthy)", "running")]).encode())
        else:
            self._send(404, b"not found")

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def docker_api() -> Iterator[DockerAPI]:
    _DockerHandler.requests = []
    _DockerHandler.forbidden = False
    server = ThreadingHTTPServer(("127.0.0.1", 0), _DockerHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield DockerAPI.from_url(f"tcp://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
        server.server_close()


def test_the_api_lists_the_project_service_containers(docker_api: DockerAPI) -> None:
    containers = docker_api.containers(PROJECT)

    assert [container.status for container in containers] == ["up"]
    path, query = _DockerHandler.requests[0]
    assert path == "/containers/json"
    assert query["all"] == ["1"]
    assert json.loads(query["filters"][0]) == {
        "label": ["com.docker.compose.project=bioparser", "com.docker.compose.oneoff=False"]
    }


def test_a_refused_request_is_a_docker_api_error(docker_api: DockerAPI) -> None:
    _DockerHandler.forbidden = True

    with pytest.raises(DockerAPIError, match="HTTP 403: Forbidden"):
        docker_api.containers(PROJECT)


def test_an_unreachable_proxy_is_a_docker_api_error() -> None:
    with pytest.raises(DockerAPIError, match="failed"):
        DockerAPI("127.0.0.1", 9, timeout=1).containers(PROJECT)
