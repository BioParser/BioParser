"""No vLLM deployment sends usage reports to stats.vllm.ai.

vLLM 0.34 reports at start and then every 10 minutes unless VLLM_NO_USAGE_STATS is "1"
(any other value leaves the reports on). The GPU worker sends them; the CPU worker does not.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _load(relative: str) -> dict[str, Any]:
    data = yaml.safe_load((ROOT / relative).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_okd_vllm_turns_off_usage_stats() -> None:
    deployment = _load("manifests/vllm/vllm-deployment.yaml")
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    env = {item["name"]: item.get("value") for item in container["env"]}
    assert env["VLLM_NO_USAGE_STATS"] == "1"


def test_compose_vllm_turns_off_usage_stats() -> None:
    environment = _load("docker-compose.yml")["services"]["vllm"]["environment"]
    assert environment["VLLM_NO_USAGE_STATS"] == "1"


@pytest.mark.parametrize("overlay", ["docker-compose.cpu.yml", "docker-compose.gpu.yml"])
def test_compose_overlays_keep_vllm_usage_stats_off(overlay: str) -> None:
    # An overlay value replaces the base value for the same key.
    environment = _load(overlay)["services"]["vllm"].get("environment") or {}
    assert environment.get("VLLM_NO_USAGE_STATS", "1") == "1"
