"""The provisioned Grafana dashboards, for the tests that check them."""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DASHBOARDS = ROOT / "docker" / "grafana" / "provisioning" / "dashboards"

type Json = dict[str, Any]

# The values Grafana puts in before it sends a query to Loki: the time range, the
# step of the panel, and the defaults of the dashboard variables.
EXAMPLE_VALUES = {"$__range": "1h", "$__auto": "1m", "$service": ".+", "$search": ""}


@dataclass(frozen=True, slots=True)
class Query:
    dashboard: str  # file name
    panel: str  # panel title
    expr: str
    instant: bool

    def __str__(self) -> str:
        return f"{self.dashboard}, panel {self.panel!r}"

    def filled(self) -> str:
        """The query as Grafana sends it, with example values for the variables."""
        expr = self.expr
        for variable, value in EXAMPLE_VALUES.items():
            expr = expr.replace(variable, value)
        return expr


def dashboards() -> dict[str, Json]:
    """Each dashboard, by file name."""
    return {
        path.name: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(DASHBOARDS.glob("*.json"))
    }


def panels(dashboard: Json) -> Iterator[Json]:
    """Each panel, also the panels in a collapsed row."""
    for panel in dashboard.get("panels", []):
        yield panel
        yield from panel.get("panels", [])


def queries() -> list[Query]:
    return [
        Query(name, panel.get("title", ""), target["expr"], target.get("queryType") == "instant")
        for name, dashboard in dashboards().items()
        for panel in panels(dashboard)
        for target in panel.get("targets", [])
    ]


def query(dashboard: str, panel: str) -> Query:
    """The first query of one panel."""
    return next(q for q in queries() if (q.dashboard, q.panel) == (dashboard, panel))
