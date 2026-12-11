"""manifests/okd-apply.sh phase lists and local validate."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="okd-apply.sh is a POSIX OKD helper",
)

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "manifests" / "okd-apply.sh"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    if shutil.which("bash") is None:
        pytest.skip("bash not available")
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )


def test_validate_passes() -> None:
    proc = _run("validate")
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_default_list_includes_route() -> None:
    proc = _run("list")
    assert proc.returncode == 0, proc.stderr + proc.stdout
    lines = [line for line in proc.stdout.splitlines() if line]
    assert lines
    assert any("api-route.yaml" in line for line in lines)


def test_all_phase_is_not_valid() -> None:
    proc = _run("list", "--only", "all")
    assert proc.returncode != 0
    assert "error:" in proc.stderr


def test_vllm_list_orders_patch_configmap_before_deployment() -> None:
    proc = _run("list", "--only", "vllm")
    assert proc.returncode == 0, proc.stderr + proc.stdout
    lines = [line for line in proc.stdout.splitlines() if line]
    patch_index = next(i for i, line in enumerate(lines) if "vllm-cpu-patch-configmap.yaml" in line)
    deploy_index = next(i for i, line in enumerate(lines) if "vllm-deployment.yaml" in line)
    assert patch_index < deploy_index


def test_only_requires_an_argument() -> None:
    proc = _run("apply", "--only")
    assert proc.returncode != 0
    assert "error:" in proc.stderr


def test_default_namespace_in_help() -> None:
    proc = _run("--help")
    assert proc.returncode == 0
    assert "biogpt-ohtu-s2026" in proc.stdout


def test_vllm_restart_compares_pod_template_not_deployment_configured_line() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "VLLM_TEMPLATE_BEFORE" in text
    assert "vllm_template_hash" in text
    assert "deployment/vllm-server also changed in this apply" not in text
    assert "pod template changed in this apply" in text


def test_the_alloy_rbac_is_only_in_its_own_phase() -> None:
    # A user with the role edit can neither make nor read a Role: the default apply leaves it out.
    default = _run("list")
    assert default.returncode == 0, default.stderr + default.stdout
    assert not any(line.endswith("alloy-rbac.yaml") for line in default.stdout.splitlines())
    rbac = _run("list", "--only", "rbac")
    assert rbac.returncode == 0, rbac.stderr + rbac.stdout
    assert [line.rsplit("/", 1)[-1] for line in rbac.stdout.splitlines()] == ["alloy-rbac.yaml"]
