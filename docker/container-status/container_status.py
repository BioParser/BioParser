"""Log the state of every container in this Compose project as JSON lines.

The uptime panels in Grafana read these lines from Loki. Alloy collects the
output of this container like the output of every other container, so there
are no metrics.

- Every snapshot interval (default 60 s): one line per container with Docker's
  state, the health check result and a status for the dashboards.
- Every poll interval (default 5 s): one line per container event since the
  last poll: start, restart, kill (a signal), die (with the exit code), oom and
  a change of the health check result. An event also takes a snapshot at once.

The Docker API is reached through the docker-api proxy. The labels of this
service in docker-compose.logging.yml allow it only GET /containers/json and
GET /events. Python standard library only.

On OpenShift (CONTAINER_STATUS_SOURCE=kubernetes) the same lines come from the
pods of the namespace instead: see KubernetesAPI. Its Role allows only a list
of the pods (manifests/logging/container-status-rbac.yaml).

    python container_status.py                    # run
    python container_status.py --check-heartbeat  # health check: exit 0 or 1
"""

import http.client
import json
import math
import os
import re
import signal
import ssl
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from threading import Event, Thread
from types import FrameType
from typing import Final, Literal, Protocol, Self, TextIO
from urllib.parse import quote, urlencode, urlsplit

type Record = dict[str, object]
type Status = Literal["up", "starting", "stopped", "unhealthy", "restarting", "failed"]
# interval: the snapshot of each minute, at a steady rate; the uptime panel uses only
# these. event: an extra snapshot right after events, so the state panels change at once.
type Trigger = Literal["interval", "event"]
type Source = Literal["docker", "kubernetes"]

PROJECT_LABEL: Final = "com.docker.compose.project"
SERVICE_LABEL: Final = "com.docker.compose.service"
# "True" on the containers of `docker compose run`. They are not services.
ONEOFF_LABEL: Final = "com.docker.compose.oneoff"
# "true" on a service that exits when its work is done, such as migrate. Its exit with code 0
# is a stop.
ONE_SHOT_LABEL: Final = "bioparser.one-shot"

# The dashboards keep the highest code of a time step, so the worst status wins.
STATE_CODES: Final[Mapping[Status, int]] = {
    "up": 0,
    "starting": 1,
    "stopped": 2,
    "unhealthy": 3,
    "restarting": 4,
    "failed": 5,
}

# The exit codes of a stop: 0, 130 and 143 (128 + SIGINT and 128 + SIGTERM). The list does not
# show who sent the signal, and some crashes also exit with code 0: vLLM does that when its
# engine stops. The events show the stop signals of Docker. Only for an exit from before this
# service started, these codes decide.
STOP_EXIT_CODES: Final = frozenset({0, 130, 143})

# The filter "health_status" also matches "health_status: healthy" and the others.
EVENT_ACTIONS: Final = ("start", "restart", "kill", "die", "oom", "health_status")

# `docker stop`, `docker compose down` and `docker kill` send these. An exit soon
# after one of them is a stop, not a crash. Postgres stops on SIGINT.
STOP_SIGNALS: Final = frozenset({"2", "3", "9", "15", "SIGINT", "SIGQUIT", "SIGKILL", "SIGTERM"})
STOP_WINDOW_NS: Final = 120 * 1_000_000_000

EXIT_CODE_HINTS: Final[Mapping[int, str]] = {
    137: "killed by SIGKILL, for example at its memory limit",
    139: "segmentation fault",
}

DEFAULT_DOCKER_HOST: Final = "tcp://docker-api:2375"
DEFAULT_HEARTBEAT: Final = Path(tempfile.gettempdir()) / "container-status.heartbeat"
MAX_API_RESPONSE_BYTES: Final = 16 * 1024 * 1024

_HEALTH_IN_STATUS: Final = re.compile(r"\((healthy|unhealthy|health: starting)\)")
_EXIT_CODE_IN_STATUS: Final = re.compile(r"^(?:Exited|Restarting) \((-?\d+)\)")
_NS_PER_SECOND: Final = 1_000_000_000
# Docker stamps an event a moment before it adds the event to the list that /events
# reads. Each read ends 1 s in the past, so no late event falls between two reads.
_EVENT_LAG_NS: Final = _NS_PER_SECOND


class SourceError(Exception):
    """The Docker API or the Kubernetes API did not answer, or answered with an error."""


class DockerAPIError(SourceError):
    """docker-api did not answer, or answered with an error."""


class KubernetesAPIError(SourceError):
    """The Kubernetes API server did not answer, or answered with an error."""


@dataclass(frozen=True, slots=True)
class Container:
    """One entry of GET /containers/json."""

    name: str
    service: str
    state: str  # created, running, paused, restarting, removing, exited or dead
    health: str  # healthy, unhealthy, starting, or none without a health check
    exit_code: int | None  # of the last run, while not running
    container_id: str = ""  # the full id, as in the Docker events

    @classmethod
    def from_api(cls, data: Mapping[str, object]) -> Self:
        name = _container_name(data)
        status_text = _text(data, "Status")
        return cls(
            name=name,
            service=_text(_mapping(data, "Labels"), SERVICE_LABEL) or name,
            state=_text(data, "State"),
            health=_health(data, status_text),
            exit_code=_exit_code(status_text),
            container_id=_text(data, "Id"),
        )

    @property
    def status(self) -> Status:
        return status_of(self.state, self.health, self.exit_code)


@dataclass(frozen=True, slots=True)
class ContainerEvent:
    """One container event of GET /events."""

    container_id: str
    name: str
    service: str
    action: str  # one of EVENT_ACTIONS
    health: str  # health_status only: healthy, unhealthy or starting
    exit_code: int | None  # die only
    signal: str  # kill only
    time_ns: int
    one_shot: bool = False  # the container has ONE_SHOT_LABEL

    @classmethod
    def from_api(cls, data: Mapping[str, object]) -> Self:
        actor = _mapping(data, "Actor")
        attributes = _mapping(actor, "Attributes")
        action, _, detail = _text(data, "Action").partition(":")
        name = _text(attributes, "name")
        time_ns = data.get("timeNano")
        if not isinstance(time_ns, int):
            seconds = data.get("time")
            time_ns = seconds * _NS_PER_SECOND if isinstance(seconds, int) else 0
        return cls(
            container_id=_text(actor, "ID"),
            name=name,
            service=_text(attributes, SERVICE_LABEL) or name,
            action=action.strip(),
            # Docker writes "health_status: health: starting" for the start state.
            health="starting" if detail.endswith("starting") else detail.strip(),
            exit_code=_int(_text(attributes, "exitCode")),
            signal=_text(attributes, "signal"),
            time_ns=time_ns,
            one_shot=_text(attributes, ONE_SHOT_LABEL) == "true",
        )


def status_of(state: str, health: str, exit_code: int | None) -> Status:
    """The status the dashboards show for Docker's state and health check result."""
    match state, health:
        case "running", "starting":
            return "starting"
        case "running", "unhealthy":
            return "unhealthy"
        case "running", _:
            return "up"
        case "restarting", _:
            return "restarting"
        case "exited", _ if exit_code in STOP_EXIT_CODES:
            return "stopped"
        case (("exited" | "dead"), _):
            return "failed"
        case _:
            # created and never started, paused, or being removed
            return "stopped"


def snapshot_record(
    container: Container, time_ns: int, *, trigger: Trigger, exit_status: Status | None = None
) -> Record:
    # exit_status: the status of the last exit from its events. The list shows only the exit
    # code, for example 143 after SIGTERM, 137 after the stop timeout, or 0 after a crash.
    status = container.status
    if exit_status is not None and container.state == "exited":
        status = exit_status
    record: Record = {
        "time": iso_time(time_ns),
        "level": "info",
        "msg": "container state",
        "kind": "snapshot",
        "trigger": trigger,
        "service": container.service,
        "container_name": container.name,
        "state": container.state,
        "health": container.health,
        "status": status,
        "state_code": STATE_CODES[status],
        "up": int(status == "up"),
    }
    if container.exit_code is not None:
        record["exit_code"] = container.exit_code
    return record


def iso_time(time_ns: int) -> str:
    return datetime.fromtimestamp(time_ns / _NS_PER_SECOND, UTC).isoformat(timespec="milliseconds")


class DockerReader(Protocol):
    def containers(self, project: str) -> list[Container]: ...

    def events(self, project: str, *, since_ns: int, until_ns: int) -> list[ContainerEvent]: ...


class DockerAPI:
    """GET requests to the Docker API over plain TCP: the docker-api proxy."""

    def __init__(self, host: str, port: int, *, timeout: float = 10.0) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout

    @classmethod
    def from_url(cls, url: str) -> Self:
        """`tcp://host:port`, the form of DOCKER_HOST."""
        parts = urlsplit(url)
        if parts.scheme != "tcp" or not parts.hostname:
            raise ValueError(f"expected tcp://host:port, got {url!r}")
        return cls(parts.hostname, parts.port or 2375)

    def __str__(self) -> str:
        return f"{self._host}:{self._port}"

    def containers(self, project: str) -> list[Container]:
        """All service containers of the project, running or not."""
        body = self._get("/containers/json", {"all": "1", "filters": _filters(project)})
        data = _json(body, "/containers/json")
        if not isinstance(data, list):
            raise DockerAPIError("GET /containers/json did not return a list")
        return [Container.from_api(item) for item in data if isinstance(item, dict)]

    def events(self, project: str, *, since_ns: int, until_ns: int) -> list[ContainerEvent]:
        """The project's container events from since_ns to until_ns, both included.

        Docker answers at once when until_ns is not in the future. It keeps
        only its newest events in memory, so a long gap can lose some.
        """
        query = {
            "since": _docker_time(since_ns),
            "until": _docker_time(until_ns),
            "filters": _filters(project, type=["container"], event=list(EVENT_ACTIONS)),
        }
        body = self._get("/events", query)
        events = []
        # One JSON object per line.
        for line in body.splitlines():
            if line.strip():
                data = _json(line, "/events")
                if isinstance(data, dict):
                    events.append(ContainerEvent.from_api(data))
        return events

    def _get(self, path: str, query: Mapping[str, str]) -> bytes:
        connection = http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)
        return _http_get(connection, f"{path}?{urlencode(query)}", path, error=DockerAPIError)


def _http_get(
    connection: http.client.HTTPConnection,
    target: str,
    path: str,
    *,
    headers: Mapping[str, str] | None = None,
    error: type[SourceError] = DockerAPIError,
) -> bytes:
    try:
        connection.request("GET", target, headers=dict(headers or ()))
        response = connection.getresponse()
        body = response.read(MAX_API_RESPONSE_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise error(f"GET {path} failed: {type(exc).__name__}: {exc}") from exc
    finally:
        connection.close()
    if len(body) > MAX_API_RESPONSE_BYTES:
        raise error(f"GET {path} response exceeded {MAX_API_RESPONSE_BYTES} bytes")
    if response.status != HTTPStatus.OK:
        reason = body[:200].decode(errors="replace").strip()
        raise error(f"GET {path} returned HTTP {response.status}: {reason}")
    return body


SERVICE_ACCOUNT: Final = Path("/var/run/secrets/kubernetes.io/serviceaccount")
# Must match manifests/logging/config.alloy so overview and log panels share service names.
KUBERNETES_SERVICE_NAMES: Final[Mapping[str, str]] = {
    "bioparser-api": "bioparser",
    "mineru-cpu": "mineru",
}
_WAITING_STATES: Final[Mapping[str, str]] = {
    "ContainerCreating": "created",
    "PodInitializing": "created",
    "CrashLoopBackOff": "restarting",
}


@dataclass(frozen=True, slots=True)
class PodContainer:
    """One container of one ReplicaSet pod, named "<workload>/<container>"."""

    container: Container
    pod_uid: str
    started_ns: int
    terminating: bool
    created_ns: int = 0
    exit_id: str = ""
    exit_code: int | None = None
    exit_reason: str = ""
    exit_ns: int = 0


def pod_containers(
    pods: Sequence[object], now_ns: int, *, ready_runs: frozenset[str] = frozenset()
) -> list[PodContainer]:
    """Extract non-init containers from ReplicaSet-owned pods."""
    entries: list[PodContainer] = []
    for pod in pods:
        if not isinstance(pod, dict):
            continue
        meta = _mapping(pod, "metadata")
        rs = next(
            (
                _text(o, "name")
                for o in _items(meta, "ownerReferences")
                if o.get("controller") is True and _text(o, "kind") == "ReplicaSet"
            ),
            "",
        )
        if not rs:
            continue
        tpl_hash = _text(_mapping(meta, "labels"), "pod-template-hash")
        workload = rs.removesuffix(f"-{tpl_hash}") if tpl_hash else rs
        statuses = {
            _text(s, "name"): s for s in _items(_mapping(pod, "status"), "containerStatuses")
        }
        terminating = bool(_text(meta, "deletionTimestamp"))
        for spec in _items(_mapping(pod, "spec"), "containers"):
            entries.append(
                _pod_container(
                    workload,
                    spec,
                    statuses.get(_text(spec, "name"), {}),
                    meta,
                    terminating,
                    now_ns,
                    ready_runs,
                )
            )
    return entries


def workload_containers(entries: Sequence[PodContainer]) -> dict[str, PodContainer]:
    """Pick one representative pod per "<workload>/<container>" (ready running wins, else newest)."""
    chosen: dict[str, tuple[tuple[bool, bool, bool, int], PodContainer]] = {}
    for e in entries:
        running = e.container.state == "running"
        good = running and e.container.health in ("healthy", "none")
        rank = (not e.terminating, running, good, e.created_ns)
        if e.container.name not in chosen or rank > chosen[e.container.name][0]:
            chosen[e.container.name] = (rank, e)
    return {name: entry for name, (_, entry) in sorted(chosen.items())}


def pod_events(
    before: PodContainer | None, after: PodContainer, now_ns: int
) -> list[ContainerEvent]:
    """Diff two polls of a pod container into Docker-like events."""
    if after.terminating:
        return []
    c = after.container
    same = before if before is not None and before.pod_uid == after.pod_uid else None

    def ev(
        action: str,
        time_ns: int,
        *,
        container_id: str = c.container_id,
        health: str = "",
        code: int | None = None,
    ) -> ContainerEvent:
        return ContainerEvent(
            container_id, c.name, c.service, action, health, code, "", time_ns or now_ns
        )

    events: list[ContainerEvent] = []
    if after.exit_id and (same is None or after.exit_id != same.exit_id):
        exit_id = after.exit_id or c.container_id
        if after.exit_reason == "OOMKilled":
            events.append(ev("oom", after.exit_ns, container_id=exit_id))
        events.append(ev("die", after.exit_ns, container_id=exit_id, code=after.exit_code))
    new_run = bool(after.started_ns) and (same is None or after.started_ns != same.started_ns)
    if new_run:
        events.append(ev("start", after.started_ns))
    if c.health != "none" and (new_run or same is None or same.container.health != c.health):
        events.append(ev("health_status", now_ns, health=c.health))
    return events


class KubernetesAPI:
    """List namespace pods from the Kubernetes API as Docker-like containers and events."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        account: Path = SERVICE_ACCOUNT,
        timeout: float = 10.0,
        clock_ns: Callable[[], int] = time.time_ns,
    ) -> None:
        self._host = host
        self._port = port
        self._account = account
        self._timeout = timeout
        self._clock_ns = clock_ns
        self._context: ssl.SSLContext | None = None
        self._listed: list[PodContainer] = []
        self._fresh = False
        self._runs: dict[tuple[str, str], PodContainer] | None = None
        self._ready: frozenset[str] = frozenset()

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Self:
        host = env.get("KUBERNETES_SERVICE_HOST", "").strip()
        if not host:
            raise ValueError("KUBERNETES_SERVICE_HOST is not set: run container-status in a pod")
        port = _int(env.get("KUBERNETES_SERVICE_PORT", "").strip() or "443")
        if port is None or not 0 < port < 65536:
            raise ValueError("KUBERNETES_SERVICE_PORT must be a port number")
        return cls(host, port)

    def containers(self, project: str) -> list[Container]:
        if not self._fresh:
            self._listed = self._list(project)
        self._fresh = False
        return [entry.container for entry in workload_containers(self._listed).values()]

    def events(self, project: str, *, since_ns: int, until_ns: int) -> list[ContainerEvent]:
        self._fresh = False
        self._listed = self._list(project)
        self._fresh = True
        runs = {(e.pod_uid, e.container.name): e for e in self._listed if not e.terminating}
        before, self._runs = self._runs, runs
        if before is None:
            return []
        now_ns = self._clock_ns()
        return [ev for k, e in runs.items() for ev in pod_events(before.get(k), e, now_ns)]

    def _list(self, namespace: str) -> list[PodContainer]:
        path = f"/api/v1/namespaces/{quote(namespace, safe='')}/pods"
        data = _json(self._get(f"{path}?labelSelector=pod-template-hash"), path, KubernetesAPIError)
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise KubernetesAPIError(f"GET {path} returned no list of pods")
        entries = pod_containers(items, self._clock_ns(), ready_runs=self._ready)
        active = {e.container.container_id for e in entries if e.container.container_id}
        ready_now = {
            e.container.container_id
            for e in entries
            if e.container.container_id and e.container.health == "healthy"
        }
        self._ready = frozenset((self._ready & active) | ready_now)
        return entries

    def _get(self, path: str) -> bytes:
        try:
            # Projected ServiceAccount tokens rotate: re-read on every request.
            token = (self._account / "token").read_text(encoding="utf-8").strip()
            if self._context is None:
                self._context = ssl.create_default_context(cafile=str(self._account / "ca.crt"))
        except OSError as exc:
            raise KubernetesAPIError(f"cannot read the ServiceAccount files: {exc}") from exc
        conn = http.client.HTTPSConnection(
            self._host, self._port, timeout=self._timeout, context=self._context
        )
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        try:
            return _http_get(conn, path, path, headers=headers, error=KubernetesAPIError)
        except KubernetesAPIError as exc:
            if isinstance(exc.__cause__, ssl.SSLError):
                # Reload ca.crt on the next poll in case the cluster CA bundle rotated.
                self._context = None
            raise


def _pod_container(
    workload: str,
    spec: Mapping[str, object],
    status: Mapping[str, object],
    meta: Mapping[str, object],
    terminating: bool,
    now_ns: int,
    ready_runs: frozenset[str] = frozenset(),
) -> PodContainer:
    name = _text(spec, "name")
    state = _mapping(status, "state")
    ended = _mapping(state, "terminated") or _mapping(_mapping(status, "lastState"), "terminated")
    started_ns = _time_ns(_text(_mapping(state, "running"), "startedAt"))
    if terminating:
        docker_state = "removing"
    elif "running" in state:
        docker_state = "running"
    elif "terminated" in state:
        docker_state = "exited"
    elif "waiting" in state:
        docker_state = _WAITING_STATES.get(_text(_mapping(state, "waiting"), "reason"), "dead")
    else:
        docker_state = "created"
    raw_code = ended.get("exitCode")
    exit_code = raw_code if isinstance(raw_code, int) and not isinstance(raw_code, bool) else None
    running = docker_state == "running"
    container_id = _text(status, "containerID")
    container = Container(
        name=f"{workload}/{name}",
        service=KUBERNETES_SERVICE_NAMES.get(name, name),
        state=docker_state,
        health=(
            _probe_health(spec, status, started_ns, now_ns, was_ready=container_id in ready_runs)
            if running
            else "none"
        ),
        exit_code=None if running else exit_code,
        container_id=container_id,
    )
    return PodContainer(
        container=container,
        pod_uid=_text(meta, "uid"),
        started_ns=started_ns,
        terminating=terminating,
        created_ns=_time_ns(_text(meta, "creationTimestamp")),
        exit_id=_text(ended, "containerID"),
        exit_code=exit_code,
        exit_reason=_text(ended, "reason"),
        exit_ns=_time_ns(_text(ended, "finishedAt")),
    )


def _probe_health(
    spec: Mapping[str, object],
    status: Mapping[str, object],
    started_ns: int,
    now_ns: int,
    *,
    was_ready: bool = False,
) -> str:
    readiness = _mapping(spec, "readinessProbe")
    if not readiness:
        return "none"
    if status.get("ready") is True:
        return "healthy"
    if was_ready:
        return "unhealthy"
    if status.get("started") is not True:
        return "starting"

    def budget(probe: Mapping[str, object]) -> float:
        def num(key: str, default: float) -> float:
            val = probe.get(key)
            return (
                float(val)
                if isinstance(val, int | float) and not isinstance(val, bool)
                else default
            )

        return num("initialDelaySeconds", 0) + num("periodSeconds", 10) * num("failureThreshold", 3)

    startup = _mapping(spec, "startupProbe")
    grace = budget(readiness) + (budget(startup) if startup else 0.0)
    return "starting" if now_ns - started_ns < grace * _NS_PER_SECOND else "unhealthy"


class Monitor:
    """Turns the container list and the container events into log records."""

    def __init__(
        self,
        docker: DockerReader,
        project: str,
        emit: Callable[[Record], None],
        *,
        snapshot_seconds: float,
        clock_ns: Callable[[], int] = time.time_ns,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._docker = docker
        self._project = project
        self._is_k8s = isinstance(docker, KubernetesAPI)
        self._source = "the Kubernetes API" if self._is_k8s else "the Docker API"
        self._scope = f"namespace {project!r}" if self._is_k8s else f"Compose project {project!r}"
        self._no_stop_note = (
            "but its pod stays" if self._is_k8s else "without a stop signal from Docker"
        )
        self._emit = emit
        self._snapshot_seconds = snapshot_seconds
        self._clock_ns = clock_ns
        self._monotonic = monotonic
        self._since_ns = clock_ns() - _EVENT_LAG_NS
        self._snapshot_pending = True
        self._next_snapshot = 0.0
        self._failing = False
        self._stop_signals: dict[str, int] = {}  # container id -> time of the signal
        self._health: dict[str, str] = {}  # container id -> last logged health
        # The status of the last exit of each container, by name. Lost when this service
        # restarts: the exit code then decides, see STOP_EXIT_CODES.
        self._exits: dict[str, Status] = {}
        self._clock_behind = False

    def step(self) -> bool:
        """Log the new events, and the containers when due. False when the source failed."""
        until_ns = self._clock_ns() - _EVENT_LAG_NS
        try:
            events: list[ContainerEvent] = []
            if self._is_k8s or until_ns >= self._since_ns:
                events = self._docker.events(
                    self._project, since_ns=self._since_ns, until_ns=until_ns
                )
                if until_ns >= self._since_ns:
                    self._since_ns = until_ns + 1
                    self._clock_behind = False
            elif not self._clock_behind:
                # The clock went back. Docker refuses an until before the since, and an earlier
                # since reads the same events again. The snapshots go on in the meantime.
                self._clock_behind = True
                since = iso_time(self._since_ns)
                self.log("warn", f"the clock went back. Docker events start again at {since}")
            for event in events:
                if (record := self.event_record(event)) is not None:
                    self._emit(record)
            self._snapshot_pending |= bool(events)
            # An event snapshot does not move the interval: the uptime panel needs one
            # sample per minute, also while a container restarts again and again.
            due = self._monotonic() >= self._next_snapshot
            if due or self._snapshot_pending:
                time_ns = self._clock_ns()
                trigger: Trigger = "interval" if due else "event"
                containers = self._docker.containers(self._project)
                live_ids = {c.container_id for c in containers}
                live_names = {c.name for c in containers}
                for container in containers:
                    status = self._exit_status(container)
                    self._emit(
                        snapshot_record(container, time_ns, trigger=trigger, exit_status=status)
                    )
                self._prune_stale_state(live_ids, live_names)
                self._snapshot_pending = False
                if due:
                    self._next_snapshot = self._monotonic() + self._snapshot_seconds
        except SourceError as exc:
            if not self._failing:
                self._failing = True
                self.log("warn", f"cannot read {self._source}: {exc}. Trying again")
            return False
        if self._failing:
            self._failing = False
            self.log("info", f"{self._source} answers again")
        self._forget_old_signals(until_ns)
        return True

    def event_record(self, event: ContainerEvent) -> Record | None:
        """The line for one event, or None for a health result that did not change."""
        record: Record = {
            "time": iso_time(event.time_ns),
            "kind": "event",
            "action": event.action,
            "service": event.service,
            "container_name": event.name,
        }
        match event.action:
            case "start" | "restart":
                # Docker starts each run with the health check at "starting".
                if event.container_id:
                    self._health.pop(event.container_id, None)
                self._health.pop(event.name, None)
                self._exits.pop(event.name, None)
                return record | {"level": "info", "msg": f"container {event.action}ed"}
            case "kill":
                if event.signal in STOP_SIGNALS:
                    self._stop_signals[event.container_id] = event.time_ns
                return record | {
                    "level": "info",
                    "msg": f"Docker sent signal {event.signal}",
                    "signal": event.signal,
                }
            case "die":
                # The next run starts with a start event, and a removed container sends nothing.
                if event.container_id:
                    self._health.pop(event.container_id, None)
                self._health.pop(event.name, None)
                return record | self._exit(event)
            case "oom":
                return record | {
                    "level": "error",
                    "msg": "a process in the container ran out of memory and was killed",
                    "status": "failed",
                    "state_code": STATE_CODES["failed"],
                }
            case "health_status" if event.health:
                health_key = event.container_id or event.name
                if self._health.get(health_key) == event.health:
                    return None
                self._health[health_key] = event.health
                return record | {
                    "level": "warn" if event.health == "unhealthy" else "info",
                    "msg": f"health check is {event.health}",
                    "health": event.health,
                }
            case _:
                return None

    def log_start(self, poll_seconds: float) -> None:
        self.log(
            "info",
            f"logging the containers of {self._scope}: events every "
            f"{poll_seconds:g} s, all containers every {self._snapshot_seconds:g} s",
        )

    def _exit(self, event: ContainerEvent) -> Record:
        signalled_ns = self._stop_signals.pop(event.container_id, None)
        stopped = signalled_ns is not None and event.time_ns - signalled_ns <= STOP_WINDOW_NS
        code = event.exit_code
        # Only a stop signal from Docker makes an exit a stop: a crash can also exit with
        # code 0, 130 or 143. A one-shot service exits with code 0 when its work is done.
        done = event.one_shot and code == 0
        status: Status = "stopped" if stopped or done else "failed"
        self._exits[event.name] = status
        message = "container exited" if code is None else f"container exited with code {code}"
        if stopped:
            message += " after a stop signal"
        elif done:
            message += " (a one-shot service)"
        elif code is not None and (hint := EXIT_CODE_HINTS.get(code)):
            message += f" ({hint})"
        elif code in STOP_EXIT_CODES:
            message += f" {self._no_stop_note}"
        record: Record = {
            "level": "info" if status == "stopped" else "error",
            "msg": message,
            "status": status,
            "state_code": STATE_CODES[status],
        }
        if code is not None:
            record["exit_code"] = code
        return record

    def _exit_status(self, container: Container) -> Status | None:
        if container.container_id in self._stop_signals:
            return "stopped"  # a stop signal that came before an exit not read yet
        return self._exits.get(container.name)

    def _prune_stale_state(self, live_ids: set[str], live_names: set[str]) -> None:
        """Drop tracking entries for removed containers so maps stay bounded."""
        for health_key in list(self._health):
            if health_key not in live_ids and health_key not in live_names:
                del self._health[health_key]
        for container_name in list(self._exits):
            if container_name not in live_names:
                del self._exits[container_name]

    def _forget_old_signals(self, now_ns: int) -> None:
        for container_id, signalled_ns in list(self._stop_signals.items()):
            if now_ns - signalled_ns > STOP_WINDOW_NS:
                del self._stop_signals[container_id]

    def log(self, level: str, message: str) -> None:
        self._emit({"time": iso_time(self._clock_ns()), "level": level, "msg": message})


@dataclass(frozen=True, slots=True)
class Settings:
    project: str  # the Compose project, or the namespace with the source kubernetes
    source: Source = "docker"
    docker_host: str = DEFAULT_DOCKER_HOST
    poll_seconds: float = 5.0
    snapshot_seconds: float = 60.0
    heartbeat: Path = DEFAULT_HEARTBEAT

    @property
    def heartbeat_max_age(self) -> float:
        """A heartbeat older than this means the container API did not answer for a while."""
        return max(60.0, 6 * self.poll_seconds)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Self:
        text = env.get("CONTAINER_STATUS_SOURCE", "").strip() or "docker"
        if text not in ("docker", "kubernetes"):
            raise ValueError(f"CONTAINER_STATUS_SOURCE must be docker or kubernetes, got {text!r}")
        source: Source = "kubernetes" if text == "kubernetes" else "docker"
        # The manifest gives the namespace with the downward API (metadata.namespace).
        name = "POD_NAMESPACE" if source == "kubernetes" else "COMPOSE_PROJECT_NAME"
        project = env.get(name, "").strip()
        if not project:
            raise ValueError(f"{name} is not set")
        poll = _positive(env, "CONTAINER_STATUS_POLL_SECONDS", 5.0)
        snapshot = _positive(env, "CONTAINER_STATUS_SNAPSHOT_SECONDS", 60.0)
        if snapshot < poll:
            raise ValueError(
                "CONTAINER_STATUS_SNAPSHOT_SECONDS must not be below CONTAINER_STATUS_POLL_SECONDS"
            )
        return cls(
            project=project,
            source=source,
            docker_host=env.get("DOCKER_HOST") or DEFAULT_DOCKER_HOST,
            poll_seconds=poll,
            snapshot_seconds=snapshot,
            heartbeat=Path(env.get("CONTAINER_STATUS_HEARTBEAT") or DEFAULT_HEARTBEAT),
        )


def json_lines(stream: TextIO) -> Callable[[Record], None]:
    def emit(record: Record) -> None:
        stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        stream.flush()

    return emit


def run(monitor: Monitor, stop: Event, *, poll_seconds: float, heartbeat: Path) -> None:
    """Step until stop is set. The heartbeat file records each step that reached the API."""
    heartbeat_failed = False
    while not stop.is_set():
        if monitor.step():
            try:
                heartbeat.touch()
            except OSError as exc:
                if not heartbeat_failed:
                    heartbeat_failed = True
                    monitor.log("warn", f"cannot write the heartbeat file {heartbeat}: {exc}")
            else:
                if heartbeat_failed:
                    heartbeat_failed = False
                    monitor.log("info", f"heartbeat file {heartbeat} writable again")
        stop.wait(poll_seconds)


def heartbeat_is_fresh(heartbeat: Path, max_age: float, *, now: float | None = None) -> bool:
    try:
        modified = heartbeat.stat().st_mtime
    except OSError:
        return False
    # A file from the future means that the clock went back: it shows nothing about now.
    return 0 <= (time.time() if now is None else now) - modified <= max_age


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    environment = os.environ if env is None else env
    try:
        settings = Settings.from_env(environment)
        kubernetes = settings.source == "kubernetes"
        reader: DockerReader = (
            KubernetesAPI.from_env(environment)
            if kubernetes
            else DockerAPI.from_url(settings.docker_host)
        )
    except ValueError as exc:
        print(f"container-status: {exc}", file=sys.stderr)
        return 2
    if args == ["--check-heartbeat"]:
        return 0 if heartbeat_is_fresh(settings.heartbeat, settings.heartbeat_max_age) else 1
    if args:
        print("usage: container_status.py [--check-heartbeat]", file=sys.stderr)
        return 2

    stop = Event()

    def request_stop(_signum: int, _frame: FrameType | None) -> None:
        # Event.set takes a lock that Event.wait in this thread can hold when the signal
        # comes. Another thread sets it, so the handler never waits for its own thread.
        Thread(target=stop.set, daemon=True).start()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    monitor = Monitor(
        reader,
        settings.project,
        json_lines(sys.stdout),
        snapshot_seconds=settings.snapshot_seconds,
    )
    monitor.log_start(settings.poll_seconds)
    run(monitor, stop, poll_seconds=settings.poll_seconds, heartbeat=settings.heartbeat)
    return 0


def _filters(project: str, **extra: list[str]) -> str:
    labels = [f"{PROJECT_LABEL}={project}", f"{ONEOFF_LABEL}=False"]
    return json.dumps({"label": labels, **extra}, separators=(",", ":"))


def _docker_time(time_ns: int) -> str:
    """Docker's `seconds.nanoseconds` form of since and until."""
    seconds, nanoseconds = divmod(time_ns, _NS_PER_SECOND)
    return f"{seconds}.{nanoseconds:09d}"


def _json(body: bytes, path: str, error: type[SourceError] = DockerAPIError) -> object:
    try:
        return json.loads(body)
    except ValueError as exc:
        raise error(f"GET {path} returned no valid JSON") from exc


def _container_name(data: Mapping[str, object]) -> str:
    names = data.get("Names")
    if isinstance(names, list) and names and isinstance(names[0], str):
        return names[0].removeprefix("/")
    return _text(data, "Id")[:12]


def _health(data: Mapping[str, object], status_text: str) -> str:
    # Docker 29 (API 1.52) adds Health to the list. Older versions only write it
    # into Status, for example "Up 2 hours (healthy)".
    reported = _text(_mapping(data, "Health"), "Status")
    if reported:
        return reported
    match = _HEALTH_IN_STATUS.search(status_text)
    if match is None:
        return "none"
    return "starting" if match[1] == "health: starting" else match[1]


def _exit_code(status_text: str) -> int | None:
    """From "Exited (137) 2 minutes ago" or "Restarting (1) 5 seconds ago"."""
    match = _EXIT_CODE_IN_STATUS.match(status_text)
    return int(match[1]) if match else None


def _positive(env: Mapping[str, str], name: str, default: float) -> float:
    text = env.get(name, "").strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{name} must be a number of seconds, got {text!r}") from None
    if not (math.isfinite(value) and value > 0):
        raise ValueError(f"{name} must be above 0 and finite, got {text!r}")
    return value


def _text(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    return value if isinstance(value, str) else ""


def _mapping(data: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def _items(data: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    value = data.get(key)
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _time_ns(text: str) -> int:
    if not text:
        return 0
    try:
        return int(datetime.fromisoformat(text).timestamp() * _NS_PER_SECOND)
    except ValueError:
        return 0


def _int(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None


if __name__ == "__main__":
    raise SystemExit(main())
