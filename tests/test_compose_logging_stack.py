"""The logging overlay in real containers: docker-api, container-status, Alloy, Loki, Grafana.

The test builds the docker-api and container-status images and starts them with Loki,
Alloy, Grafana and Redis. It checks that docker-api gives container-status only the calls
in its label, that a Redis restart gets to Loki as container-status lines, that the
Overview panels show it, that Grafana loads every dashboard and the Logs Drilldown
settings, and that Loki runs every dashboard query.

The test needs the Docker daemon and some minutes. It uses its own project, image names,
port and secrets, and removes them at the end. Opt in:

    BIOPARSER_TEST_COMPOSE_STACK=1 uv run pytest tests/test_compose_logging_stack.py
"""

import json
import os
import socket
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from grafana_dashboards import ROOT, dashboards, queries, query
from scripts.generate_secrets import make_secrets

pytestmark = [
    pytest.mark.compose,
    pytest.mark.skipif(
        os.environ.get("BIOPARSER_TEST_COMPOSE_STACK") != "1",
        reason="set BIOPARSER_TEST_COMPOSE_STACK=1 to start containers",
    ),
    pytest.mark.timeout(1800),  # the socket proxy build takes minutes
]

FILES = ("docker-compose.yml", "docker-compose.cpu.yml", "docker-compose.logging.yml")
BUILT = ("docker-api", "container-status")
STARTED = ("redis", "loki", "docker-api", "container-status", "alloy", "grafana")
# container-status reads the events every 5 s and all containers every 60 s.
LOG_WAIT_S = 150.0
DRILLDOWN = ROOT / "docker" / "grafana" / "provisioning" / "plugins" / "logs-drilldown.yaml"

# The HTTP status docker-api gives container-status for each call. Its label allows the
# container list and the events. /version and inspect are in the default list, for Alloy.
PROBE = """
import http.client, json
for path in ("/containers/json", "/events?since=0&until=1", "/version",
             "/containers/" + "0" * 64 + "/json"):
    connection = http.client.HTTPConnection("docker-api", 2375, timeout=10)
    connection.request("GET", path)
    response = connection.getresponse()
    response.read()
    print(json.dumps([path, response.status]))
"""


class LoggingStack:
    """One Compose project of this test, with its own secrets directory."""

    def __init__(self, directory: Path) -> None:
        self.project = f"bioparser-logs-test-{uuid.uuid4().hex[:8]}"
        self.secrets = directory / "secrets"
        # Own image names: the build does not replace the images of your own stack.
        self.images = [f"{self.project}-{service}" for service in BUILT]
        self.override = directory / "override.yml"
        service_lines = [
            f"  {service}: {{image: {image}}}\n"
            for service, image in zip(BUILT, self.images, strict=True)
        ]
        self.override.write_text("services:\n" + "".join(service_lines), encoding="utf-8")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            grafana_port = probe.getsockname()[1]
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
        self.env |= {"BIOPARSER_SECRETS_DIR": str(self.secrets), "GRAFANA_PORT": str(grafana_port)}

    def compose(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        command = ["docker", "compose", "--project-name", self.project]
        command += ["--project-directory", str(ROOT), "--env-file", str(ROOT / ".env.example")]
        for file in (*(ROOT / name for name in FILES), self.override):
            command += ["--file", str(file)]
        result = subprocess.run(
            [*command, *args],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=1200,
        )
        if check and result.returncode != 0:
            # The end holds the error. The start is mostly image pull progress.
            raise AssertionError("\n".join(result.stderr.splitlines()[-40:]))
        return result

    def loki(self, path: str, **params: str) -> tuple[int, str]:
        """GET a Loki API path. Loki has no published port: curl runs in Grafana."""
        args = ["exec", "-T", "grafana", "curl", "-sS", "-G", "-w", "\n%{http_code}"]
        args.append(f"http://loki:3100{path}")
        for key, value in params.items():
            args += ["--data-urlencode", f"{key}={value}"]
        body, _, status = self.compose(*args).stdout.rpartition("\n")
        return int(status), body

    def loki_data(self, path: str, **params: str) -> Any:
        status, body = self.loki(path, **params)
        assert status == 200, body
        return json.loads(body)["data"]

    def services_now(self) -> dict[str, str]:
        """The Services now panel of the Overview: service -> state code."""
        now = query("bioparser-overview.json", "Services now")
        data = self.loki_data("/loki/api/v1/query", query=now.filled())
        return {item["metric"]["service"]: item["value"][1] for item in data["result"]}


def wait_for(what: str, ready: Callable[[], bool], seconds: float = LOG_WAIT_S) -> None:
    deadline = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > deadline:
            raise AssertionError(f"waited {seconds:g} s for {what}")
        time.sleep(5)


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LoggingStack]:
    stack = LoggingStack(tmp_path_factory.mktemp("logging"))
    make_secrets(stack.secrets)
    try:
        stack.compose("build", *BUILT)
        # up waits until the services with a health check are healthy.
        stack.compose("up", "--detach", "--wait", *STARTED)
        yield stack
    finally:
        stack.compose("down", "--volumes", "--remove-orphans", check=False)
        subprocess.run(["docker", "image", "rm", *stack.images], capture_output=True, check=False)


def test_docker_api_gives_container_status_only_the_calls_in_its_label(
    stack: LoggingStack,
) -> None:
    probe = stack.compose("exec", "-T", "container-status", "python", "-I", "-c", PROBE)

    statuses = dict(json.loads(line) for line in probe.stdout.splitlines())
    assert statuses == {
        "/containers/json": 200,
        "/events?since=0&until=1": 200,
        "/version": 403,
        f"/containers/{'0' * 64}/json": 403,
    }


def test_a_restart_shows_in_loki_and_on_the_overview(stack: LoggingStack) -> None:
    stack.compose("restart", "redis")

    def redis_events() -> list[tuple[str, str | None]]:
        data = stack.loki_data(
            "/loki/api/v1/query_range",
            query='{service_name="container-status"} |= `"kind":"event"` |= `"service":"redis"`',
            since="15m",
            limit="200",
        )
        lines = [json.loads(value[1]) for stream in data["result"] for value in stream["values"]]
        return [(line["action"], line.get("status")) for line in lines]

    # Docker stops redis with SIGTERM: an exit after a stop signal is "stopped".
    wait_for(
        "the restart in Loki",
        lambda: {("die", "stopped"), ("start", None)} <= set(redis_events()),
    )
    # The snapshot after the start can say "starting": the next one says "up".
    wait_for("every service up", lambda: set(STARTED) <= _up(stack.services_now()))

    timeline = query("bioparser-overview.json", "Service state over time")
    data = stack.loki_data(
        "/loki/api/v1/query_range", query=timeline.filled(), since="15m", step="60"
    )
    redis = next(item for item in data["result"] if item["metric"]["service"] == "redis")
    assert "2" in {value for _time, value in redis["values"]}  # stopped during the restart


def _up(states: dict[str, str]) -> set[str]:
    return {service for service, code in states.items() if code == "0"}


def test_grafana_loads_every_dashboard(stack: LoggingStack) -> None:
    search = (
        'curl -fsS -u "admin:$(cat /run/secrets/grafana_admin_password)" '
        '"http://localhost:3000/api/search?type=dash-db"'
    )
    expected = {dashboard["uid"] for dashboard in dashboards().values()}

    def loaded() -> set[str]:
        result = stack.compose("exec", "-T", "grafana", "sh", "-c", search, check=False)
        if result.returncode != 0:
            return set()
        return {item["uid"] for item in json.loads(result.stdout)}

    wait_for("the dashboards in Grafana", lambda: expected <= loaded(), seconds=60)


def test_grafana_installs_and_provisions_logs_drilldown(stack: LoggingStack) -> None:
    """On a new grafana-data volume: Grafana starts only if the plugin is installed first."""
    settings = (
        'curl -fsS -u "admin:$(cat /run/secrets/grafana_admin_password)" '
        '"http://localhost:3000/api/plugins/grafana-lokiexplore-app/settings"'
    )
    provisioned = yaml.safe_load(DRILLDOWN.read_text(encoding="utf-8"))["apps"][0]["jsonData"]

    result = stack.compose("exec", "-T", "grafana", "sh", "-c", settings)

    assert json.loads(result.stdout)["jsonData"] == provisioned


def test_loki_runs_every_dashboard_query(stack: LoggingStack) -> None:
    failed = []
    for dashboard_query in queries():
        expr = dashboard_query.filled()
        if dashboard_query.instant:
            status, body = stack.loki("/loki/api/v1/query", query=expr)
        else:
            status, body = stack.loki("/loki/api/v1/query_range", query=expr, since="1h", step="60")
        if status != 200:
            failed.append(f"{dashboard_query}: {body.strip()}")
    assert failed == []
