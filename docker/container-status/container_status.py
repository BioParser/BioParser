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

    python container_status.py                    # run
    python container_status.py --check-heartbeat  # health check: exit 0 or 1
"""

import http.client
import json
import math
import os
import re
import signal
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
from urllib.parse import urlencode, urlsplit

type Record = dict[str, object]
type Status = Literal["up", "starting", "stopped", "unhealthy", "restarting", "failed"]
# interval: the snapshot of each minute, at a steady rate; the uptime panel uses only
# these. event: an extra snapshot right after events, so the state panels change at once.
type Trigger = Literal["interval", "event"]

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
MAX_DOCKER_API_RESPONSE_BYTES: Final = 16 * 1024 * 1024

_HEALTH_IN_STATUS: Final = re.compile(r"\((healthy|unhealthy|health: starting)\)")
_EXIT_CODE_IN_STATUS: Final = re.compile(r"^(?:Exited|Restarting) \((-?\d+)\)")
_NS_PER_SECOND: Final = 1_000_000_000
# Docker stamps an event a moment before it adds the event to the list that /events
# reads. Each read ends 1 s in the past, so no late event falls between two reads.
_EVENT_LAG_NS: Final = _NS_PER_SECOND


class DockerAPIError(Exception):
    """docker-api did not answer, or answered with an error."""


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
        try:
            connection.request("GET", f"{path}?{urlencode(query)}")
            response = connection.getresponse()
            body = response.read(MAX_DOCKER_API_RESPONSE_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise DockerAPIError(f"GET {path} failed: {type(exc).__name__}: {exc}") from exc
        finally:
            connection.close()
        if len(body) > MAX_DOCKER_API_RESPONSE_BYTES:
            raise DockerAPIError(
                f"GET {path} response exceeded {MAX_DOCKER_API_RESPONSE_BYTES} bytes"
            )
        if response.status != HTTPStatus.OK:
            reason = body[:200].decode(errors="replace").strip()
            raise DockerAPIError(f"GET {path} returned HTTP {response.status}: {reason}")
        return body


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
        """Log the new events, and the containers when due. False when Docker failed."""
        until_ns = self._clock_ns() - _EVENT_LAG_NS
        try:
            events: list[ContainerEvent] = []
            if until_ns >= self._since_ns:
                events = self._docker.events(
                    self._project, since_ns=self._since_ns, until_ns=until_ns
                )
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
        except DockerAPIError as exc:
            if not self._failing:
                self._failing = True
                self.log("warn", f"cannot read the Docker API: {exc}. Trying again")
            return False
        if self._failing:
            self._failing = False
            self.log("info", "the Docker API answers again")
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
                self._health.pop(event.container_id, None)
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
                self._health.pop(event.container_id, None)
                return record | self._exit(event)
            case "oom":
                return record | {
                    "level": "error",
                    "msg": "a process in the container ran out of memory and was killed",
                    "status": "failed",
                    "state_code": STATE_CODES["failed"],
                }
            case "health_status" if event.health:
                if self._health.get(event.container_id) == event.health:
                    return None
                self._health[event.container_id] = event.health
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
            f"logging the containers of Compose project {self._project!r}: events every "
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
            message += " without a stop signal from Docker"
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
        for container_id in list(self._health):
            if container_id not in live_ids:
                del self._health[container_id]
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
    project: str
    docker_host: str = DEFAULT_DOCKER_HOST
    poll_seconds: float = 5.0
    snapshot_seconds: float = 60.0
    heartbeat: Path = DEFAULT_HEARTBEAT

    @property
    def heartbeat_max_age(self) -> float:
        """A heartbeat older than this means Docker did not answer for a while."""
        return max(60.0, 6 * self.poll_seconds)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Self:
        project = env.get("COMPOSE_PROJECT_NAME", "").strip()
        if not project:
            raise ValueError("COMPOSE_PROJECT_NAME is not set")
        poll = _positive(env, "CONTAINER_STATUS_POLL_SECONDS", 5.0)
        snapshot = _positive(env, "CONTAINER_STATUS_SNAPSHOT_SECONDS", 60.0)
        if snapshot < poll:
            raise ValueError(
                "CONTAINER_STATUS_SNAPSHOT_SECONDS must not be below CONTAINER_STATUS_POLL_SECONDS"
            )
        return cls(
            project=project,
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
    """Step until stop is set. The heartbeat file records each step that reached Docker."""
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
    try:
        settings = Settings.from_env(os.environ if env is None else env)
        docker = DockerAPI.from_url(settings.docker_host)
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
        docker,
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


def _json(body: bytes, path: str) -> object:
    try:
        return json.loads(body)
    except ValueError as exc:
        raise DockerAPIError(f"GET {path} returned no valid JSON") from exc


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


def _int(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None


if __name__ == "__main__":
    raise SystemExit(main())
