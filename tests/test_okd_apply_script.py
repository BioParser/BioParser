"""manifests/okd-apply.sh phase lists and local validate."""

import os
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
# A fake oc for apply: it logs each call and answers the reads of okd-apply.sh.
OC_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$OC_LOG"
# Read a piped manifest to the end, as oc does: else its writer stops with SIGPIPE.
if [[ " $* " == *" -f - "* ]]; then cat >/dev/null; fi
case "$*" in
  "whoami --show-server") echo "https://api.example.test:6443" ;;
  *"get secret bioparser-secret"*go-template*) echo yes ;;
  *"get deployment vllm-server"*) [[ -n "${VLLM_EXISTS-}" ]] || exit 1; echo "{}" ;;
  "apply -n"*)
    [[ -z "${APPLY_FAILS-}" ]] || exit 1
    [[ "$*" != *vllm-cpu-patch-configmap.yaml* ]] || echo "configmap/vllm-cpu-patch configured" ;;
  *"rollout status"*deployment/vllm-server*) [[ -z "${VLLM_ROLLOUT_FAILS-}" ]] || exit 1 ;;
  *"get deployment traefik"*) echo "${TRAEFIK_READY-1}" ;;
  *"get route bioparser-route"*) [[ -z "${ROUTE_ERROR-}" ]] || exit 1; echo "${ROUTE_TARGET-traefik}" ;;
  *"get networkpolicy"*) echo "${OTHER_POLICIES-}" ;;
  "create configmap"*) printf 'apiVersion: v1\\nkind: ConfigMap\\n' ;;
esac
"""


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


def test_the_rbac_files_are_only_in_their_own_phase() -> None:
    # A user with the role edit can neither make nor read a Role: the default apply leaves it out.
    rbac_files = ["alloy-rbac.yaml", "container-status-rbac.yaml"]
    default = _run("list")
    assert default.returncode == 0, default.stderr + default.stdout
    assert not any(line.endswith("-rbac.yaml") for line in default.stdout.splitlines())
    rbac = _run("list", "--only", "rbac")
    assert rbac.returncode == 0, rbac.stderr + rbac.stdout
    assert [line.rsplit("/", 1)[-1] for line in rbac.stdout.splitlines()] == rbac_files


def _apply_with_fake_oc(
    tmp_path: Path, *args: str, **env: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run apply with the fake oc first in PATH. Return the result and the oc calls."""
    if shutil.which("bash") is None:
        pytest.skip("bash not available")
    stub = tmp_path / "oc"
    stub.write_text(OC_STUB, encoding="utf-8")
    stub.chmod(0o755)
    log = tmp_path / "oc.log"
    log.write_text("", encoding="utf-8")
    path = f"{tmp_path}{os.pathsep}{os.environ['PATH']}"
    proc = subprocess.run(
        ["bash", str(SCRIPT), "apply", "-n", "test", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": path, "OC_LOG": str(log), **env},
    )
    return proc, log.read_text(encoding="utf-8").splitlines()


def _index(calls: list[str], *words: str) -> int:
    return next(i for i, call in enumerate(calls) if all(word in call for word in words))


def test_the_route_changes_after_traefik_is_ready(tmp_path: Path) -> None:
    proc, calls = _apply_with_fake_oc(tmp_path)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    traefik = _index(calls, "apply -n test", "traefik-deployment.yaml")
    wait = _index(calls, "rollout status -n test deployment/traefik")
    route = _index(calls, "apply -n test", "api-route.yaml")
    assert traefik < wait < route
    assert "traefik-deployment.yaml" not in calls[route]


def test_the_route_alone_needs_a_ready_traefik(tmp_path: Path) -> None:
    proc, calls = _apply_with_fake_oc(tmp_path, "--only", "route", TRAEFIK_READY="")
    assert proc.returncode != 0
    assert "deployment/traefik has no ready pod" in proc.stderr
    assert not [call for call in calls if call.startswith("apply") and "api-route.yaml" in call]
    proc, calls = _apply_with_fake_oc(tmp_path, "--only", "route")
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert [call for call in calls if call.startswith("apply") and "api-route.yaml" in call]


def test_a_slow_vllm_restart_does_not_stop_the_route(tmp_path: Path) -> None:
    # The patch ConfigMap of vLLM changed, and the restart of vLLM times out.
    proc, calls = _apply_with_fake_oc(tmp_path, "--wait", VLLM_EXISTS="1", VLLM_ROLLOUT_FAILS="1")
    assert proc.returncode != 0
    route = _index(calls, "apply -n test", "api-route.yaml")
    restart = _index(calls, "rollout restart -n test deployment/vllm-server")
    assert route < restart


def test_a_failed_manifest_stops_the_route_with_a_message(tmp_path: Path) -> None:
    proc, calls = _apply_with_fake_oc(tmp_path, APPLY_FAILS="1")
    assert proc.returncode != 0
    assert "the Route was not applied, because an earlier manifest failed" in proc.stderr
    assert not [call for call in calls if call.startswith("apply -n") and "api-route.yaml" in call]


@pytest.mark.parametrize("phase", [[], ["--only", "netpol"]])
def test_the_deny_policy_comes_after_the_allow_policies(phase: list[str]) -> None:
    # In the other order, the pods accept/initiate no connection until the allow policies are there.
    proc = _run("list", *phase)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    policies = [line for line in proc.stdout.splitlines() if "/networkpolicies/" in line]
    assert policies[-2].endswith("/deny-all-ingress.yaml")
    assert policies[-1].endswith("/deny-all-egress.yaml")
    assert all("/allow-" in line for line in policies[:-2])
    assert len(policies) > 2


def test_the_policies_come_after_the_route(tmp_path: Path) -> None:
    proc, calls = _apply_with_fake_oc(tmp_path)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    route = _index(calls, "apply -n test", "api-route.yaml")
    policies = _index(calls, "apply -n test", "deny-all-ingress.yaml")
    assert route < policies
    assert "api-route.yaml" not in calls[policies]


def test_the_policies_alone_need_the_route_to_traefik(tmp_path: Path) -> None:
    proc, calls = _apply_with_fake_oc(tmp_path, "--only", "netpol", ROUTE_TARGET="bioparser")
    assert proc.returncode != 0
    assert "Route bioparser-route goes to Service bioparser, not traefik" in proc.stderr
    assert not [call for call in calls if call.startswith("apply") and "networkpolicies" in call]
    proc, calls = _apply_with_fake_oc(tmp_path, "--only", "netpol", TRAEFIK_READY="0")
    assert proc.returncode != 0
    assert "deployment/traefik has no ready pod" in proc.stderr
    proc, calls = _apply_with_fake_oc(tmp_path, "--only", "netpol")
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert [call for call in calls if call.startswith("apply") and "deny-all-ingress" in call]


def test_the_policy_phase_names_the_policies_of_other_sources(tmp_path: Path) -> None:
    # A policy of a project template adds its connections, for example allow-same-namespace.
    other = "allow-same-namespace allow-from-openshift-ingress"
    proc, calls = _apply_with_fake_oc(tmp_path, "--only", "netpol", OTHER_POLICIES=other)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert f"NetworkPolicies that okd-apply.sh did not apply: {other}" in proc.stdout
    [query] = [call for call in calls if call.startswith("get networkpolicy")]
    assert "-l app.kubernetes.io/part-of!=bioparser" in query
    # After the policies: then the note names only the policies of other sources.
    assert calls.index(query) > _index(calls, "apply -n test", "deny-all-ingress.yaml")
    proc, _ = _apply_with_fake_oc(tmp_path, "--only", "netpol")
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "did not apply" not in proc.stdout


def test_a_slow_vllm_restart_does_not_stop_the_policies(tmp_path: Path) -> None:
    proc, calls = _apply_with_fake_oc(tmp_path, "--wait", VLLM_EXISTS="1", VLLM_ROLLOUT_FAILS="1")
    assert proc.returncode != 0
    policies = _index(calls, "apply -n test", "deny-all-ingress.yaml")
    restart = _index(calls, "rollout restart -n test deployment/vllm-server")
    assert policies < restart


def test_a_failed_manifest_stops_the_policies_with_a_message(tmp_path: Path) -> None:
    proc, calls = _apply_with_fake_oc(tmp_path, APPLY_FAILS="1")
    assert proc.returncode != 0
    assert "the NetworkPolicies were not applied, because an earlier manifest failed" in proc.stderr
    assert not [call for call in calls if call.startswith("apply -n") and "networkpolicies" in call]


def test_the_policies_alone_without_a_route_or_with_an_oc_error(tmp_path: Path) -> None:
    # No Route: the policies cut no connection of the router.
    proc, calls = _apply_with_fake_oc(tmp_path, "--only", "netpol", ROUTE_TARGET="")
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert [call for call in calls if call.startswith("apply") and "deny-all-ingress" in call]
    # Another error of oc stops the script: the check does not fail open.
    proc, calls = _apply_with_fake_oc(tmp_path, "--only", "netpol", ROUTE_ERROR="1")
    assert proc.returncode != 0
    assert "cannot read Route bioparser-route" in proc.stderr
    assert not [call for call in calls if call.startswith("apply") and "networkpolicies" in call]
