"""container-status: the container states and events it logs for the uptime panels."""

import http.client
import io
import json
import ssl
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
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
    KubernetesAPI,
    KubernetesAPIError,
    Monitor,
    PodContainer,
    Record,
    Settings,
    heartbeat_is_fresh,
    json_lines,
    main,
    pod_containers,
    pod_events,
    run,
    snapshot_record,
    status_of,
    workload_containers,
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


# Kubernetes: namespace pods from the API server, as Docker-like containers and events.

NOW = START + 600 * SECOND
READINESS: dict[str, object] = {
    "readinessProbe": {"httpGet": {"path": "/ready", "port": 8080}, "periodSeconds": 10}
}
STARTUP: dict[str, object] = {
    "startupProbe": {"httpGet": {"path": "/ready", "port": 8080}, "failureThreshold": 75}
}


def _iso(time_ns: int) -> str:
    return datetime.fromtimestamp(time_ns / SECOND, UTC).isoformat().replace("+00:00", "Z")


def _ended(run: str, code: int, reason: str, at: int) -> dict[str, object]:
    return {"containerID": run, "exitCode": code, "reason": reason, "finishedAt": _iso(at)}


def _pod(
    workload: str = "parser-worker",
    container: str = "parser-worker",
    *,
    uid: str = "pod-1",
    created: int = START,
    state: dict[str, object] | None = None,
    ready: bool = True,
    started: bool = True,
    run: str = "cri-o://run-1",
    last: dict[str, object] | None = None,
    probes: dict[str, object] | None = None,
    owner: str = "ReplicaSet",
    deleting: bool = False,
) -> dict[str, object]:
    tpl = "5d8f7c9b4"
    meta: dict[str, object] = {
        "name": f"{workload}-{tpl}-{uid}",
        "uid": uid,
        "creationTimestamp": _iso(created),
        "labels": {"pod-template-hash": tpl},
        "ownerReferences": [{"kind": owner, "name": f"{workload}-{tpl}", "controller": True}],
    }
    if deleting:
        meta["deletionTimestamp"] = _iso(NOW + 30 * SECOND)
    status = {
        "name": container,
        "containerID": run,
        "ready": ready,
        "started": started,
        "state": {"running": {"startedAt": _iso(START)}} if state is None else state,
        "lastState": {"terminated": last} if last else {},
    }
    return {
        "metadata": meta,
        "spec": {
            "initContainers": [{"name": "wait-for-api"}],
            "containers": [{"name": container, **(probes or {})}],
        },
        "status": {"containerStatuses": [status]},
    }


def _only(pods: list[dict[str, object]]) -> Container:
    [entry] = workload_containers(pod_containers(pods, NOW)).values()
    return entry.container


def _entry(pod: dict[str, object]) -> PodContainer:
    [entry] = pod_containers([pod], NOW)
    return entry


class FakeKubernetes(KubernetesAPI):
    def __init__(self, *lists: list[dict[str, object]]) -> None:
        super().__init__("kubernetes.default.svc", 443, clock_ns=lambda: NOW)
        self.lists = list(lists)

    def _get(self, path: str) -> bytes:
        assert path == f"/api/v1/namespaces/{PROJECT}/pods?labelSelector=pod-template-hash"
        return json.dumps({"items": self.lists.pop(0)}).encode()


def test_pod_naming_filtering_and_rolling_update_selection() -> None:
    api_c = _only([_pod("bioparser-api-dep", "bioparser-api", probes=READINESS)])
    assert (api_c.name, api_c.service, api_c.state, api_c.health, api_c.status) == (
        "bioparser-api-dep/bioparser-api",
        "bioparser",
        "running",
        "healthy",
        "up",
    )

    bare = {**_pod("debug", "debug"), "metadata": {"name": "curlimage", "uid": "bare"}}
    kept = workload_containers(
        pod_containers([_pod(), _pod("build", "docker-build", owner="Build"), bare], NOW)
    )
    assert list(kept) == ["parser-worker/parser-worker"]

    old = _pod(uid="old", probes=READINESS)
    starting = _pod(
        uid="new",
        created=NOW - 5 * SECOND,
        probes=READINESS,
        ready=False,
        state={"running": {"startedAt": _iso(NOW - 5 * SECOND)}},
    )
    ready = _pod(uid="new", created=NOW - 5 * SECOND, probes=READINESS)

    def pick(*pods: dict[str, object]) -> str:
        [entry] = workload_containers(pod_containers(list(pods), NOW)).values()
        return entry.pod_uid

    assert pick(old, starting) == "old"
    assert pick(old, ready) == "new"
    assert pick(_pod(uid="old", probes=READINESS, deleting=True), starting) == "new"


@pytest.mark.parametrize(
    ("pod", "state", "status", "exit_code"),
    [
        (
            _pod(
                state={"waiting": {"reason": "CrashLoopBackOff"}},
                last=_ended("r0", 1, "Error", START),
            ),
            "restarting",
            "restarting",
            1,
        ),
        (_pod(state={"waiting": {"reason": "ImagePullBackOff"}}), "dead", "failed", None),
        (_pod(state={"waiting": {"reason": "ContainerCreating"}}), "created", "stopped", None),
        (_pod(state={"terminated": _ended("r1", 2, "Error", START)}), "exited", "failed", 2),
        (_pod(deleting=True), "removing", "stopped", None),
        (_pod(state={}), "created", "stopped", None),
    ],
)
def test_kubernetes_states_map_to_docker_states(
    pod: dict[str, object], state: str, status: str, exit_code: int | None
) -> None:
    c = _only([pod])
    assert (c.state, c.status, c.exit_code) == (state, status, exit_code)


@pytest.mark.parametrize(
    ("probes", "ready", "started", "started_ns", "health"),
    [
        (None, True, True, START, "none"),
        (READINESS, True, True, START, "healthy"),
        (READINESS | STARTUP, False, False, START, "starting"),
        (READINESS, False, True, NOW - 10 * SECOND, "starting"),
        (READINESS, False, True, NOW - 60 * SECOND, "unhealthy"),
    ],
)
def test_probe_health_mapping(
    probes: dict[str, object] | None, ready: bool, started: bool, started_ns: int, health: str
) -> None:
    pod = _pod(
        probes=probes,
        ready=ready,
        started=started,
        state={"running": {"startedAt": _iso(started_ns)}},
    )
    assert _only([pod]).health == health


def test_pod_events_cover_oom_restart_new_pod_crash_readiness_and_termination() -> None:
    before = _entry(_pod())
    oom_after = _entry(
        _pod(
            run="cri-o://run-2",
            state={"running": {"startedAt": _iso(NOW - 2 * SECOND)}},
            last=_ended("cri-o://run-1", 137, "OOMKilled", NOW - 3 * SECOND),
        )
    )
    events = pod_events(before, oom_after, NOW)
    assert [e.action for e in events] == ["oom", "die", "start"]
    assert [e.container_id for e in events] == ["cri-o://run-1", "cri-o://run-1", "cri-o://run-2"]
    assert (events[1].exit_code, events[1].time_ns) == (137, NOW - 3 * SECOND)

    # Clean new pod: start only. Fast-crashing new pod (before first poll sees it): oom + die.
    clean_new = _entry(
        _pod(uid="new", run="cri-o://run-9", state={"running": {"startedAt": _iso(NOW - SECOND)}})
    )
    assert [e.action for e in pod_events(None, clean_new, NOW)] == ["start"]
    fast_crash = _entry(
        _pod(
            uid="crash",
            state={"waiting": {"reason": "CrashLoopBackOff"}},
            last=_ended("r1", 137, "OOMKilled", NOW),
        )
    )
    assert [e.action for e in pod_events(None, fast_crash, NOW)] == ["oom", "die"]

    # Readiness change emits health_status; terminating pod emits nothing.
    ready_before = _entry(_pod(probes=READINESS))
    [h_ev] = pod_events(ready_before, _entry(_pod(probes=READINESS, ready=False)), NOW)
    assert (h_ev.action, h_ev.health) == ("health_status", "unhealthy")
    assert pod_events(ready_before, _entry(_pod(probes=READINESS, deleting=True)), NOW) == []


def test_kubernetes_monitor_skips_old_exit_and_deduplicates_crash_loops_and_rollouts(
    clock: Clock, records: list[Record]
) -> None:
    old = _pod(last=_ended("cri-o://run-0", 137, "OOMKilled", START - 3600 * SECOND))
    crashed = _pod(
        run="cri-o://run-2",
        state={"running": {"startedAt": _iso(NOW - SECOND)}},
        last=_ended("cri-o://run-1", 1, "Error", NOW - 2 * SECOND),
    )
    monitor = Monitor(
        FakeKubernetes([old], [crashed]),
        PROJECT,
        records.append,
        snapshot_seconds=60,
        clock_ns=lambda: clock.ns,
        monotonic=lambda: clock.seconds,
    )
    assert monitor.step()
    assert [r["kind"] for r in records] == ["snapshot"]
    records.clear()
    clock.advance(5)
    assert monitor.step()
    evs = [r for r in records if r["kind"] == "event"]
    assert [(e["action"], e.get("status"), e.get("exit_code")) for e in evs] == [
        ("die", "failed", 1),
        ("start", None, None),
    ]

    # Crash loop in one pod + crashing new pod during rollout log each die/start once.
    r1, exited = "cri-o://run-1", _ended("cri-o://run-1", 1, "Error", NOW - 9 * SECOND)
    waiting: dict[str, object] = {"waiting": {"reason": "CrashLoopBackOff"}}
    old_ok = _pod(uid="old", run="cri-o://old")
    api = FakeKubernetes(
        [old_ok, _pod(run=r1)],
        [old_ok, _pod(run=r1, state={"terminated": exited})],
        [old_ok, _pod(run=r1, state=waiting, last=exited)],
        [
            old_ok,
            _pod(run="cri-o://run-2", state={"running": {"startedAt": _iso(NOW)}}, last=exited),
        ],
    )
    api.events(PROJECT, since_ns=START, until_ns=START)
    loop_evs = [
        (e.action, e.container_id, e.exit_code)
        for _ in range(3)
        for e in api.events(PROJECT, since_ns=START, until_ns=START)
    ]
    assert loop_evs == [("die", r1, 1), ("start", "cri-o://run-2", None)]

    # Once a container has become ready, a readiness drop reports unhealthy immediately
    # instead of staying masked as starting for the remaining startupProbe budget.
    fast_boot = _pod(
        probes=READINESS | STARTUP,
        ready=True,
        started=True,
        state={"running": {"startedAt": _iso(NOW - 60 * SECOND)}},
    )
    later_bad = _pod(
        probes=READINESS | STARTUP,
        ready=False,
        started=True,
        state={"running": {"startedAt": _iso(NOW - 60 * SECOND)}},
    )
    probe_api = FakeKubernetes([fast_boot], [later_bad])
    probe_api.events(PROJECT, since_ns=START, until_ns=START)
    [unhealthy_ev] = probe_api.events(PROJECT, since_ns=START, until_ns=START)
    assert (unhealthy_ev.action, unhealthy_ev.health) == ("health_status", "unhealthy")
    assert probe_api.containers(PROJECT)[0].health == "unhealthy"


def test_kubernetes_service_account_token_reload_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, records: list[Record]
) -> None:
    missing = KubernetesAPI("127.0.0.1", 6443, account=tmp_path / "missing")
    with pytest.raises(KubernetesAPIError, match="cannot read the ServiceAccount files"):
        missing.events(PROJECT, since_ns=START, until_ns=START)
    monitor = Monitor(
        missing,
        PROJECT,
        records.append,
        snapshot_seconds=60,
        clock_ns=lambda: clock.ns,
        monotonic=lambda: clock.seconds,
    )
    assert not monitor.step()
    assert str(records[-1]["msg"]).startswith("cannot read the Kubernetes API:")

    headers_seen: list[dict[str, str]] = []
    status_box = [200]
    ssl_calls = [0]

    class FakeHTTPS:
        def __init__(self, host: str, port: int, *, timeout: float, context: object) -> None:
            self.status = status_box[0]

        def request(self, method: str, path: str, *, headers: dict[str, str]) -> None:
            headers_seen.append(headers)
            if self.status == -1:
                raise ssl.SSLError("cert expired")

        def getresponse(self) -> "FakeHTTPS":
            return self

        def read(self, amt: int | None = None) -> bytes:
            if self.status == 200:
                payload = b'{"items": []}'
            elif self.status == 209:
                payload = b"x" * (amt if amt is not None else 17 * 1024 * 1024)
            else:
                payload = b"forbidden"
            return payload if amt is None else payload[:amt]

        def close(self) -> None:
            pass

    def make_ctx(**_: object) -> object:
        ssl_calls[0] += 1
        return object()

    monkeypatch.setattr(http.client, "HTTPSConnection", FakeHTTPS)
    monkeypatch.setattr(ssl, "create_default_context", make_ctx)
    (tmp_path / "token").write_text("first\n")
    api = KubernetesAPI("10.217.4.1", 443, account=tmp_path)
    api.events(PROJECT, since_ns=START, until_ns=START)
    (tmp_path / "token").write_text("second\n")
    api.events(PROJECT, since_ns=START, until_ns=START)
    status_box[0] = -1
    with pytest.raises(KubernetesAPIError, match="SSLError"):
        api.events(PROJECT, since_ns=START, until_ns=START)
    status_box[0] = 403
    with pytest.raises(KubernetesAPIError, match="returned HTTP 403: forbidden"):
        api.events(PROJECT, since_ns=START, until_ns=START)
    status_box[0] = 209
    with pytest.raises(KubernetesAPIError, match="response exceeded"):
        api.events(PROJECT, since_ns=START, until_ns=START)
    assert ssl_calls[0] == 2  # CA context reloaded after SSLError
    assert [h["Authorization"] for h in headers_seen] == [
        "Bearer first",
        "Bearer second",
        "Bearer second",
        "Bearer second",
        "Bearer second",
    ]


def test_kubernetes_settings_heartbeat_and_invalid_env(tmp_path: Path) -> None:
    hb = tmp_path / "heartbeat"
    env = {
        "CONTAINER_STATUS_SOURCE": "kubernetes",
        "POD_NAMESPACE": PROJECT,
        "KUBERNETES_SERVICE_HOST": "10.217.4.1",
        "KUBERNETES_SERVICE_PORT": "443",
        "CONTAINER_STATUS_HEARTBEAT": str(hb),
    }
    assert Settings.from_env(env).project == PROJECT
    assert main(["--check-heartbeat"], env) == 1
    hb.touch()
    assert main(["--check-heartbeat"], env) == 0
    for bad in (
        {"CONTAINER_STATUS_SOURCE": "podman", "COMPOSE_PROJECT_NAME": PROJECT},
        {"CONTAINER_STATUS_SOURCE": "kubernetes", "KUBERNETES_SERVICE_HOST": "10.217.4.1"},
        {"CONTAINER_STATUS_SOURCE": "kubernetes", "POD_NAMESPACE": PROJECT},
        {
            "CONTAINER_STATUS_SOURCE": "kubernetes",
            "POD_NAMESPACE": PROJECT,
            "KUBERNETES_SERVICE_HOST": "10.217.4.1",
            "KUBERNETES_SERVICE_PORT": "https",
        },
    ):
        assert main([], bad) == 2


def test_empty_container_id_health_state_clears_on_die_and_start(
    monitor: Monitor, docker: FakeDocker, records: list[Record]
) -> None:
    docker.pending = [
        _event("health_status: unhealthy", container=""),
        _event("die", container="", exitCode="1"),
        _event("start", container=""),
        _event("health_status: unhealthy", container=""),
    ]
    monitor.step()

    health_events = [r for r in records if r.get("action") == "health_status"]
    assert [r["health"] for r in health_events] == ["unhealthy", "unhealthy"]


def test_kubernetes_backward_clock_step_still_polls_fresh_pods(
    clock: Clock, records: list[Record]
) -> None:
    first = _pod(probes=READINESS, ready=True)
    second = _pod(probes=READINESS, ready=False)
    api = FakeKubernetes([first], [first], [second])
    monitor = Monitor(
        api,
        PROJECT,
        records.append,
        snapshot_seconds=60,
        clock_ns=lambda: clock.ns,
        monotonic=lambda: clock.seconds,
    )
    assert monitor.step()
    clock.advance(5)
    assert monitor.step()  # non-snapshot poll: leaves _fresh=True after events()
    records.clear()
    clock.ns -= 120 * SECOND  # wall clock steps backward while monotonic advances
    clock.seconds += 60
    assert monitor.step()

    assert not any("Docker events" in str(r.get("msg")) for r in records)
    snapshots = [r for r in records if r.get("kind") == "snapshot"]
    assert len(snapshots) == 1
    assert snapshots[0]["health"] == "unhealthy"
    assert api.lists == []
