"""The provisioned Grafana dashboards: valid, linked, and about services that exist.

Also the Logs Drilldown settings. test_compose_logging_stack.py runs each query in a
real Loki, and reads the settings from a real Grafana.
"""

import io
import re
import sys
from pathlib import Path
from typing import cast

import pytest
import yaml
from grafana_dashboards import DASHBOARDS, ROOT, Json, dashboards, panels, queries

sys.path.insert(0, str(ROOT / "docker" / "container-status"))

from container_status import (
    STATE_CODES,
    Container,
    ContainerEvent,
    DockerReader,
    Monitor,
    json_lines,
    snapshot_record,
)

# Grafana sets these from the time range and the panel width.
BUILT_IN = {"__auto", "__interval", "__interval_ms", "__range", "__range_ms", "__range_s"}
# [5m] or [$__auto]: the end of the log pipeline of a metric query
RANGE = re.compile(r"\[(?:\$\w+|\d+[smhdw])\]")
# A parser or an unwrap can fail on a line. Loki then refuses the whole metric query,
# unless a later | __error__="" drops these lines.
CAN_FAIL = re.compile(r"\| (?:json|logfmt|unwrap)\b")
SERVICE_MATCHER = re.compile(r'service_name(=~?)"([^"]*)"')
# A query that gives one row per label value, not one value
GROUPED = re.compile(r"\b(?:by|without) \(|\b(?:topk|bottomk)\(")
GROUP_LABELS = re.compile(r"\bby \(([^)]*)\)")
PLUGINS = ROOT / "docker" / "grafana" / "provisioning" / "plugins"


class _ComposeSafeLoader(yaml.SafeLoader):
    pass


def _compose_tag(loader: yaml.SafeLoader, node: yaml.Node) -> object:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)  # type: ignore[arg-type]


_ComposeSafeLoader.add_constructor("!reset", _compose_tag)
_ComposeSafeLoader.add_constructor("!override", _compose_tag)


def _yaml(path: Path) -> Json:
    return cast(
        Json,
        yaml.load(path.read_text(encoding="utf-8"), Loader=_ComposeSafeLoader) or {},  # noqa: S506
    )


def _compose_services() -> set[str]:
    return {
        service
        for path in ROOT.glob("docker-compose*.yml")
        for service in _yaml(path).get("services", {})
    }


def test_each_dashboard_has_its_own_uid_and_title() -> None:
    loaded = dashboards()
    assert {
        "bioparser-overview.json",
        "bioparser-logs.json",
        "bioparser-jobs.json",
        "bioparser-traefik.json",
    } <= set(loaded)
    uids = [dashboard["uid"] for dashboard in loaded.values()]
    titles = [dashboard["title"] for dashboard in loaded.values()]
    assert len(set(uids)) == len(uids)
    assert len(set(titles)) == len(titles)


@pytest.mark.parametrize("name", sorted(dashboards()))
def test_panels_have_their_own_id_and_do_not_overlap(name: str) -> None:
    ids: set[int] = set()
    cells: dict[tuple[int, int], str] = {}
    for panel in panels(dashboards()[name]):
        title = panel["title"]
        assert panel["id"] not in ids, title
        ids.add(panel["id"])
        grid = panel["gridPos"]
        assert grid["x"] >= 0 and grid["x"] + grid["w"] <= 24, title
        for x in range(grid["x"], grid["x"] + grid["w"]):
            for y in range(grid["y"], grid["y"] + grid["h"]):
                assert (x, y) not in cells, f"{title} covers {cells[(x, y)]}"
                cells[(x, y)] = title


def test_every_panel_reads_the_provisioned_loki() -> None:
    provisioned = _yaml(ROOT / "docker/grafana/provisioning/datasources/loki.yaml")
    loki = {"type": "loki", "uid": provisioned["datasources"][0]["uid"]}
    for name, dashboard in dashboards().items():
        for panel in panels(dashboard):
            if panel["type"] == "row":
                continue
            assert panel["datasource"] == loki, f"{name}: {panel['title']}"
            for target in panel["targets"]:
                assert target["datasource"] == loki, f"{name}: {panel['title']}"


def test_queries_use_only_variables_that_exist() -> None:
    loaded = dashboards()
    for query in queries():
        variables = loaded[query.dashboard].get("templating", {}).get("list", [])
        known = BUILT_IN | {variable["name"] for variable in variables}
        used = set(re.findall(r"\$\{?(\w+)", query.expr))
        assert used <= known, f"{query}: unknown {used - known}"


def test_queries_name_only_compose_services() -> None:
    services = _compose_services()
    for query in queries():
        for operator, value in SERVICE_MATCHER.findall(query.expr):
            names = value.split("|") if operator == "=~" else [value]
            for name in names:
                if name in {".+", ".*"} or name.startswith("$"):
                    continue
                assert name in services, f"{query}: no Compose service {name!r}"


def test_metric_queries_drop_the_lines_a_parser_cannot_read() -> None:
    for query in queries():
        for parser in CAN_FAIL.finditer(query.expr):
            end = RANGE.search(query.expr, parser.end())
            if end is None:
                continue  # a log query shows such a line with its error
            pipeline = query.expr[parser.end() : end.start()]
            assert '| __error__=""' in pipeline, f"{query}: {parser.group()} without __error__"


def test_panels_of_grouped_instant_queries_show_each_row() -> None:
    """Grafana's Loki data source gives an instant query as one table with a column per label.

    A stat or a bar gauge shows one value per row only with reduceOptions.values. Without
    it, the panel shows one value for the whole table, named "Value #A".
    """
    checked = 0
    for name, dashboard in dashboards().items():
        for panel in panels(dashboard):
            if panel["type"] not in {"stat", "bargauge"}:
                continue
            grouped = any(
                target.get("queryType") == "instant" and GROUPED.search(target["expr"])
                for target in panel["targets"]
            )
            each_row = panel["options"]["reduceOptions"]["values"]
            assert each_row == grouped, f"{name}: {panel['title']}"
            checked += grouped
    assert checked >= 5


def test_rows_are_sorted_by_a_column_of_the_table() -> None:
    for name, dashboard in dashboards().items():
        for panel in panels(dashboard):
            columns = {f"Value #{target['refId']}" for target in panel.get("targets", [])}
            for target in panel.get("targets", []):
                for labels in GROUP_LABELS.findall(target["expr"]):
                    columns |= {label.strip() for label in labels.split(",")}
            for transformation in panel.get("transformations", []):
                if transformation["id"] == "sortBy":
                    for sort in transformation["options"]["sort"]:
                        assert sort["field"] in columns, f"{name}: {panel['title']}"


def test_state_timelines_color_by_their_value_mappings() -> None:
    """With mergeValues and the thresholds color mode, Grafana colors by threshold only."""
    checked = 0
    for name, dashboard in dashboards().items():
        for panel in panels(dashboard):
            if panel["type"] != "state-timeline":
                continue
            defaults = panel["fieldConfig"]["defaults"]
            if defaults.get("mappings") and panel["options"].get("mergeValues", True):
                assert defaults["color"]["mode"] != "thresholds", f"{name}: {panel['title']}"
                checked += 1
    assert checked >= 1


def test_the_state_colors_name_the_container_status_codes() -> None:
    expected = {str(code): status for status, code in STATE_CODES.items()}
    mapped = 0
    for panel in panels(dashboards()["bioparser-overview.json"]):
        for mapping in panel.get("fieldConfig", {}).get("defaults", {}).get("mappings", []):
            texts = {value: option["text"] for value, option in mapping["options"].items()}
            assert texts == expected, panel["title"]
            mapped += 1
    assert mapped == 2  # Services now, Service state over time


def test_the_line_filters_match_container_status_lines() -> None:
    """A |= filter that matches no line makes a panel empty without an error."""
    stream = io.StringIO()
    emit = json_lines(stream)
    running = Container("bioparser-redis-1", "redis", "running", "healthy", None)
    emit(snapshot_record(running, 0, trigger="interval"))
    monitor = Monitor(cast(DockerReader, None), "bioparser", emit, snapshot_seconds=60)
    die = {"Action": "die", "Actor": {"ID": "c1", "Attributes": {"exitCode": "1"}}, "time": 1}
    if (record := monitor.event_record(ContainerEvent.from_api(die))) is not None:
        emit(record)
    lines = stream.getvalue().splitlines()

    checked = 0
    for query in queries():
        if '{service_name="container-status"}' not in query.expr:
            continue
        for literal in re.findall(r"\|= `([^`]*)`", query.expr):
            assert any(literal in line for line in lines), f"{query}: {literal}"
            checked += 1
    assert checked >= 5


def test_grafana_opens_a_provisioned_dashboard_first() -> None:
    grafana = _yaml(ROOT / "docker-compose.logging.yml")["services"]["grafana"]
    home = Path(grafana["environment"]["GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH"])
    assert home.parent == Path("/etc/grafana/provisioning/dashboards")
    assert (DASHBOARDS / home.name).is_file()


def test_grafana_installs_each_provisioned_app_before_it_starts() -> None:
    """Grafana does not start when the plugin of a provisioned app is missing.

    GF_PLUGINS_PREINSTALL installs in the background, after the start: on a new
    grafana-data volume the plugin is not there yet. _SYNC installs before the start.
    """
    grafana = _yaml(ROOT / "docker-compose.logging.yml")["services"]["grafana"]
    mount = f"./{PLUGINS.relative_to(ROOT).as_posix()}:/etc/grafana/provisioning/plugins:ro"
    assert mount in grafana["volumes"]
    preinstall_sync = grafana["environment"]["GF_PLUGINS_PREINSTALL_SYNC"].split(",")
    installed = {plugin.split("@")[0] for plugin in preinstall_sync}
    apps = [app for path in sorted(PLUGINS.glob("*.yaml")) for app in _yaml(path)["apps"]]
    assert apps
    for app in apps:
        assert app["type"] in installed


def test_logs_drilldown_opens_on_the_loki_retention_period() -> None:
    """Logs Drilldown lists only the services that wrote lines in its time range.

    Some services write lines almost only when they start. With the retention period,
    the list shows each service that has lines in Loki, not only the services of the
    last 15 minutes (the default of the app).
    """
    apps = _yaml(PLUGINS / "logs-drilldown.yaml")["apps"]
    drilldown = next(app for app in apps if app["type"] == "grafana-lokiexplore-app")
    time_range = drilldown["jsonData"]["defaultTimeRange"]
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    retention = next(line for line in lines if line.startswith("LOKI_RETENTION_PERIOD="))

    assert time_range["to"] == "now"
    assert time_range["from"].startswith("now-")
    assert _hours(time_range["from"].removeprefix("now-")) == _hours(retention.split("=")[1])


def _hours(duration: str) -> int:
    """168h, 7d or 1w as hours: the units of Loki and of the Grafana time picker."""
    match = re.fullmatch(r"(\d+)([hdw])", duration)
    assert match is not None, duration
    return int(match[1]) * {"h": 1, "d": 24, "w": 168}[match[2]]


def test_each_dashboard_links_to_the_others() -> None:
    for name, dashboard in dashboards().items():
        assert "bioparser" in dashboard["tags"], name
        assert any(
            link["type"] == "dashboards" and link["tags"] == ["bioparser"]
            for link in dashboard["links"]
        ), name
