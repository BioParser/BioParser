"""container-status: the container states and events it logs for the uptime panels."""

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
    ContainerEvent,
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


def _event(
    action: str,
    *,
    container: str = "c1",
    at: int = START,
    labels: dict[str, str] | None = None,
    **attributes: str,
) -> dict[str, object]:
    return {
        "Type": "container",
        "Action": action,
        "Actor": {
            "ID": container,
            "Attributes": {
                "name": "bioparser-vllm-1",
                "com.docker.compose.service": "vllm",
                **(labels or {}),
                **attributes,
            },
        },
        "time": at // SECOND,
        "timeNano": at,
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
    failed = snapshot_record(exited, START, trigger="event")
    assert (failed["status"], failed["state_code"], failed["up"]) == ("failed", 5, 0)
    assert failed["exit_code"] == 1


@pytest.mark.parametrize(
    ("action", "health"),
    [
        ("health_status: healthy", "healthy"),
        ("health_status: unhealthy", "unhealthy"),
        ("health_status: health: starting", "starting"),
    ],
)
def test_an_event_reads_the_health_result_from_the_action(action: str, health: str) -> None:
    event = ContainerEvent.from_api(_event(action))

    assert (event.action, event.health) == ("health_status", health)
    assert (event.name, event.service, event.time_ns) == ("bioparser-vllm-1", "vllm", START)


def test_an_event_reads_the_exit_code_and_the_signal() -> None:
    assert ContainerEvent.from_api(_event("die", exitCode="137")).exit_code == 137
    assert ContainerEvent.from_api(_event("kill", signal="15")).signal == "15"
    assert ContainerEvent.from_api(_event("die")).exit_code is None


class FakeDocker:
    def __init__(self) -> None:
        self.listed: list[dict[str, object]] = []
        self.pending: list[dict[str, object]] = []
        self.windows: list[tuple[int, int]] = []
        self.fail = False

    def containers(self, project: str) -> list[Container]:
        assert project == PROJECT
        if self.fail:
            raise DockerAPIError("GET /containers/json failed: ConnectionRefusedError")
        return [Container.from_api(item) for item in self.listed]

    def events(self, project: str, *, since_ns: int, until_ns: int) -> list[ContainerEvent]:
        assert project == PROJECT
        if self.fail:
            raise DockerAPIError("GET /events failed: ConnectionRefusedError")
        self.windows.append((since_ns, until_ns))
        events, self.pending = self.pending, []
        return [ContainerEvent.from_api(item) for item in events]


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


def test_event_windows_follow_each_other_without_a_gap_or_an_overlap(
    monitor: Monitor, docker: FakeDocker, clock: Clock
) -> None:
    monitor.step()
    clock.advance(5)
    monitor.step()

    (first_since, first_until), (second_since, second_until) = docker.windows
    assert first_since <= first_until
    assert second_since == first_until + 1
    assert second_until == first_until + 5 * SECOND
    # Each read ends 1 s in the past: Docker adds an event to its list a moment late.
    assert second_until == clock.ns - SECOND


def test_an_event_is_logged_and_takes_a_new_snapshot_at_once(
    monitor: Monitor, docker: FakeDocker, clock: Clock, records: list[Record]
) -> None:
    monitor.step()
    records.clear()
    docker.pending = [_event("start")]
    clock.advance(5)
    monitor.step()

    assert [record["kind"] for record in records] == ["event", "snapshot"]
    assert records[0]["msg"] == "container started"
    assert records[0]["level"] == "info"
    assert records[1]["trigger"] == "event"


def test_event_snapshots_do_not_move_the_interval_snapshots(
    monitor: Monitor, docker: FakeDocker, clock: Clock, records: list[Record]
) -> None:
    monitor.step()
    for _ in range(11):  # a container that restarts every 5 s for 55 s
        clock.advance(5)
        docker.pending = [_event("restart")]
        monitor.step()
    clock.advance(5)
    monitor.step()

    triggers = [record["trigger"] for record in records if record["kind"] == "snapshot"]
    assert triggers == ["interval", *["event"] * 11, "interval"]


def test_an_exit_after_a_stop_signal_is_a_stop(
    monitor: Monitor, docker: FakeDocker, records: list[Record]
) -> None:
    docker.pending = [
        _event("kill", signal="15"),
        _event("die", exitCode="143", at=START + 3 * SECOND),
    ]
    monitor.step()

    die = records[1]
    assert (die["status"], die["state_code"], die["level"]) == ("stopped", 2, "info")
    assert die["msg"] == "container exited with code 143 after a stop signal"


def test_an_exit_with_an_error_code_and_no_stop_signal_is_a_failure(
    monitor: Monitor, docker: FakeDocker, records: list[Record]
) -> None:
    docker.pending = [
        _event("kill", signal="1"),  # SIGHUP asks for a reload, not a stop
        _event("die", exitCode="137", at=START + 3 * SECOND),
    ]
    monitor.step()

    die = records[1]
    assert (die["status"], die["state_code"], die["level"]) == ("failed", 5, "error")
    assert die["exit_code"] == 137
    assert "memory limit" in str(die["msg"])


def test_a_stopped_container_stays_stopped_in_the_snapshots_until_it_starts(
    monitor: Monitor, docker: FakeDocker, clock: Clock, records: list[Record]
) -> None:
    # docker compose stop past the stop timeout: SIGTERM, then SIGKILL, exit code 137. The
    # list shows only 137, the code of an out of memory kill.
    docker.listed = [_summary("Exited (137) 1 second ago", "exited", service="vllm")]
    docker.pending = [
        _event("kill", signal="15"),
        _event("kill", signal="9", at=START + 10 * SECOND),
        _event("die", exitCode="137", at=START + 10 * SECOND),
    ]
    monitor.step()
    clock.advance(60)
    monitor.step()
    docker.pending = [_event("start"), _event("die", exitCode="137")]
    clock.advance(5)
    monitor.step()

    snapshots = [record for record in records if record["kind"] == "snapshot"]
    assert [(record["status"], record["state_code"]) for record in snapshots] == [
        ("stopped", 2),
        ("stopped", 2),
        ("failed", 5),  # this exit came without a stop signal
    ]


def test_a_stop_signal_long_before_the_exit_does_not_count(
    monitor: Monitor, docker: FakeDocker, records: list[Record]
) -> None:
    docker.pending = [
        _event("kill", signal="SIGTERM"),
        _event("die", exitCode="1", at=START + 600 * SECOND),
    ]
    monitor.step()

    assert records[1]["status"] == "failed"


@pytest.mark.parametrize("code", ["0", "130", "143"])
def test_an_exit_without_a_stop_signal_is_a_failure_also_with_a_stop_exit_code(
    monitor: Monitor, docker: FakeDocker, records: list[Record], code: str
) -> None:
    # vLLM exits with code 0 when its engine stops.
    docker.pending = [_event("die", exitCode=code)]
    monitor.step()

    assert (records[0]["status"], records[0]["level"]) == ("failed", "error")
    assert (
        records[0]["msg"] == f"container exited with code {code} without a stop signal from Docker"
    )


@pytest.mark.parametrize(("code", "status"), [("0", "stopped"), ("1", "failed"), ("143", "failed")])
def test_a_one_shot_service_stops_only_with_exit_code_0(
    monitor: Monitor, docker: FakeDocker, records: list[Record], code: str, status: str
) -> None:
    docker.pending = [_event("die", exitCode=code, labels={"bioparser.one-shot": "true"})]
    monitor.step()

    assert records[0]["status"] == status


def test_the_snapshots_show_the_status_of_the_last_exit_event(
    monitor: Monitor, docker: FakeDocker, clock: Clock, records: list[Record]
) -> None:
    # Without events, the exit code decides: "Exited (0)" is a stop.
    docker.listed = [_summary("Exited (0) 1 second ago", "exited", service="vllm")]
    monitor.step()
    docker.pending = [_event("start"), _event("die", exitCode="0")]  # a crash with code 0
    clock.advance(5)
    monitor.step()

    snapshots = [record["status"] for record in records if record["kind"] == "snapshot"]
    assert snapshots == ["stopped", "failed"]


def test_an_out_of_memory_kill_is_a_failure(
    monitor: Monitor, docker: FakeDocker, records: list[Record]
) -> None:
    docker.pending = [_event("oom")]
    monitor.step()

    assert (records[0]["action"], records[0]["level"], records[0]["state_code"]) == (
        "oom",
        "error",
        5,
    )


def test_a_health_result_is_logged_only_when_it_changes(
    monitor: Monitor, docker: FakeDocker, records: list[Record]
) -> None:
    docker.pending = [
        _event("health_status: healthy"),
        _event("health_status: healthy"),
        _event("health_status: unhealthy"),
        _event("start"),
        _event("health_status: unhealthy"),
    ]
    monitor.step()

    events = [record for record in records if record["kind"] == "event"]
    assert [(record["action"], record.get("health")) for record in events] == [
        ("health_status", "healthy"),
        ("health_status", "unhealthy"),
        ("start", None),
        ("health_status", "unhealthy"),
    ]
    assert events[1]["level"] == "warn"


def test_an_exit_clears_the_logged_health_result(
    monitor: Monitor, docker: FakeDocker, records: list[Record]
) -> None:
    docker.pending = [
        _event("health_status: healthy"),
        _event("die", exitCode="0"),
        _event("health_status: healthy"),
    ]
    monitor.step()

    health = [record for record in records if record.get("action") == "health_status"]
    assert len(health) == 2


def test_a_snapshot_counts_a_stop_signal_whose_exit_is_not_read_yet(
    monitor: Monitor, docker: FakeDocker, records: list[Record]
) -> None:
    # The die event is after the end of this read window. The list already shows the exit.
    docker.listed = [_summary("Exited (137) 1 second ago", "exited", service="vllm")]
    docker.pending = [_event("kill", container=CONTAINER_ID, signal="15")]
    monitor.step()

    snapshot = next(record for record in records if record["kind"] == "snapshot")
    assert (snapshot["status"], snapshot["state_code"]) == ("stopped", 2)


def test_a_clock_that_goes_back_pauses_the_events_but_not_the_snapshots(
    monitor: Monitor, docker: FakeDocker, clock: Clock, records: list[Record]
) -> None:
    monitor.step()
    clock.ns -= 120 * SECOND  # an NTP step back, while the monotonic clock goes on
    clock.seconds += 60
    assert monitor.step()
    clock.ns += 60 * SECOND
    clock.seconds += 60
    assert monitor.step()

    warnings = [record["msg"] for record in records if record["level"] == "warn"]
    assert len(warnings) == 1
    assert str(warnings[0]).startswith("the clock went back.")
    assert len(docker.windows) == 1  # Docker refuses an until before the since
    assert [record["trigger"] for record in records if record.get("kind") == "snapshot"] == [
        "interval",
        "interval",
        "interval",
    ]
    clock.ns += 120 * SECOND
    assert monitor.step()
    assert docker.windows[-1][0] == docker.windows[0][1] + 1


def test_a_docker_failure_is_logged_once_and_the_events_are_read_again_later(
    monitor: Monitor, docker: FakeDocker, clock: Clock, records: list[Record]
) -> None:
    monitor.step()
    records.clear()
    docker.fail = True
    clock.advance(5)
    assert not monitor.step()
    clock.advance(5)
    assert not monitor.step()

    assert [(record["level"], record["msg"]) for record in records] == [
        (
            "warn",
            "cannot read the Docker API: GET /events failed: ConnectionRefusedError. Trying again",
        ),
    ]

    docker.fail = False
    clock.advance(5)
    assert monitor.step()
    assert records[-1]["msg"] == "the Docker API answers again"
    # The window starts where the last good one ended: no event is skipped.
    assert docker.windows[-1][0] == docker.windows[0][1] + 1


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
        elif url.path == "/events":
            lines = [json.dumps(_event("start")), json.dumps(_event("die", exitCode="0"))]
            self._send(200, ("\n".join(lines) + "\n").encode())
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


def test_the_api_reads_the_events_of_one_window(docker_api: DockerAPI) -> None:
    events = docker_api.events(PROJECT, since_ns=START, until_ns=START + 5 * SECOND + 7)

    assert [event.action for event in events] == ["start", "die"]
    _path, query = _DockerHandler.requests[0]
    assert (query["since"], query["until"]) == (["1765000000.000000000"], ["1765000005.000000007"])
    filters = json.loads(query["filters"][0])
    assert filters["type"] == ["container"]
    assert set(filters["event"]) == {"start", "restart", "kill", "die", "oom", "health_status"}


def test_a_refused_request_is_a_docker_api_error(docker_api: DockerAPI) -> None:
    _DockerHandler.forbidden = True

    with pytest.raises(DockerAPIError, match="HTTP 403: Forbidden"):
        docker_api.containers(PROJECT)


def test_an_unreachable_proxy_is_a_docker_api_error() -> None:
    with pytest.raises(DockerAPIError, match="failed"):
        DockerAPI("127.0.0.1", 9, timeout=1).containers(PROJECT)
