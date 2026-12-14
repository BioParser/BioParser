"""The OKD logging service (manifests/logging/) stays the same as the Compose logging stack."""

import re
import sys
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "docker" / "container-status"))

from container_status import KUBERNETES_SERVICE_NAMES

ROOT = Path(__file__).resolve().parents[1]
LOGGING = ROOT / "manifests" / "logging"
ALLOY_CONFIG = LOGGING / "config.alloy"
COMPOSE_LOGGING = ROOT / "docker-compose.logging.yml"
# The Grafana settings that differ on OKD: the Secret is not in /run/secrets, and the root file
# system is read-only, so Grafana logs to stdout only.
GRAFANA_OKD_ONLY = {"GF_SECURITY_ADMIN_PASSWORD__FILE", "GF_LOG_MODE"}

_RULE = re.compile(r"\brule\s*\{(?P<body>[^{}]*)\}")
_FIELD = re.compile(r'\b(?P<key>\w+)\s*=\s*"(?P<value>[^"]*)"')
_SOURCE_LABELS = re.compile(r"\bsource_labels\s*=\s*\[(?P<labels>[^\]]*)\]")
CONTAINER_NAME = "__meta_kubernetes_pod_container_name"


def _yaml_documents(path: Path) -> list[dict[str, Any]]:
    return [item for item in yaml.safe_load_all(path.read_text(encoding="utf-8")) if item]


def _deployments() -> dict[str, dict[str, Any]]:
    deployments = {}
    for path in sorted((ROOT / "manifests").rglob("*.yaml")):
        for item in _yaml_documents(path):
            if item["kind"] == "Deployment":
                deployments[item["metadata"]["name"]] = item
    return deployments


def _container(deployment: str) -> dict[str, Any]:
    containers: list[dict[str, Any]] = _deployments()[deployment]["spec"]["template"]["spec"][
        "containers"
    ]
    [container] = containers
    return container


class _ComposeSafeLoader(yaml.SafeLoader):
    pass


def _compose_tag(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)  # type: ignore[arg-type]


_ComposeSafeLoader.add_constructor("!reset", _compose_tag)
_ComposeSafeLoader.add_constructor("!override", _compose_tag)


def _compose_services() -> dict[str, dict[str, Any]]:
    services: dict[str, dict[str, Any]] = {}
    for path in sorted(ROOT.glob("docker-compose*.yml")):
        loaded = yaml.load(path.read_text(encoding="utf-8"), Loader=_ComposeSafeLoader)  # noqa: S506
        services |= (loaded or {}).get("services", {})
    return services


def _alloy_rules() -> list[dict[str, str]]:
    """The fields of each rule. source_labels is one string, with commas between the labels."""
    rules = []
    for rule in _RULE.finditer(ALLOY_CONFIG.read_text(encoding="utf-8")):
        fields = {field["key"]: field["value"] for field in _FIELD.finditer(rule["body"])}
        if labels := _SOURCE_LABELS.search(rule["body"]):
            fields["source_labels"] = ",".join(re.findall(r'"([^"]*)"', labels["labels"]))
        rules.append(fields)
    return rules


def _renames() -> dict[str, str]:
    """Container name -> service_name, for the containers whose names differ from Compose."""
    return {
        rule["regex"]: rule["replacement"]
        for rule in _alloy_rules()
        if rule.get("target_label") == "service_name" and "replacement" in rule
    }


def test_the_images_are_the_compose_images() -> None:
    compose = yaml.safe_load(COMPOSE_LOGGING.read_text(encoding="utf-8"))["services"]
    for name in ("loki", "alloy", "grafana"):
        assert _container(name)["image"] == compose[name]["image"], name


def test_grafana_has_the_compose_settings() -> None:
    compose = yaml.safe_load(COMPOSE_LOGGING.read_text(encoding="utf-8"))["services"]["grafana"]
    okd = {var["name"]: var["value"] for var in _container("grafana")["env"]}
    expected = {name: str(value) for name, value in compose["environment"].items()}
    assert {k: v for k, v in okd.items() if k not in GRAFANA_OKD_ONLY} == {
        k: v for k, v in expected.items() if k not in GRAFANA_OKD_ONLY
    }
    assert okd["GF_LOG_MODE"] == "console"


def test_grafana_keeps_its_database_off_the_pvc() -> None:
    """SQLite on NFS (cs-nfs) stops Grafana with "disk I/O error". Only the plugin is on a PVC."""
    pod = _deployments()["grafana"]["spec"]["template"]["spec"]
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    container = _container("grafana")
    mounts = {mount["mountPath"]: volumes[mount["name"]] for mount in container["volumeMounts"]}
    assert "emptyDir" in mounts["/var/lib/grafana"]
    on_a_pvc = {path for path, volume in mounts.items() if "persistentVolumeClaim" in volume}
    assert on_a_pvc == {"/var/lib/grafana/plugins"}
    # These settings move the database to another path or to a database server.
    env = {var["name"] for var in container["env"]}
    assert not env & {"GF_PATHS_DATA", "GF_DATABASE_PATH", "GF_DATABASE_TYPE", "GF_DATABASE_URL"}


def test_each_container_logs_as_its_compose_service() -> None:
    """The dashboards select by service_name: on OKD it must have the Compose values."""
    services = _compose_services()
    renames = _renames()
    for name, deployment in _deployments().items():
        for container in deployment["spec"]["template"]["spec"]["containers"]:
            service_name = renames.get(container["name"], container["name"])
            assert service_name in services, (name, container["name"])


def test_service_name_comes_from_the_container_name() -> None:
    rules = [rule for rule in _alloy_rules() if rule.get("target_label") == "service_name"]
    assert all(rule["source_labels"] == CONTAINER_NAME for rule in rules), rules
    # One rule copies each container name. The other rules rename some names, so they come
    # after it: a copy after a rename undoes the rename.
    copies = [
        i for i, rule in enumerate(rules) if "regex" not in rule and "replacement" not in rule
    ]
    renames = [i for i, rule in enumerate(rules) if "replacement" in rule]
    assert copies
    assert renames
    assert max(copies) < min(renames)


def test_each_rename_is_for_a_container_of_the_manifests() -> None:
    containers = {
        container["name"]
        for deployment in _deployments().values()
        for container in deployment["spec"]["template"]["spec"]["containers"]
    }
    renames = _renames()
    assert renames
    assert renames.keys() <= containers


def test_alloy_drops_the_labels_that_compose_does_not_have() -> None:
    [drop] = [rule for rule in _alloy_rules() if rule.get("action") == "labeldrop"]
    for label in ("job", "instance"):
        assert re.fullmatch(drop["regex"], label), label
    for label in ("service_name", "container"):
        assert not re.fullmatch(drop["regex"], label), label


def test_container_status_runs_the_compose_script_on_the_compose_base_image() -> None:
    dockerfile = (ROOT / "docker" / "container-status.Dockerfile").read_text(encoding="utf-8")
    [base] = re.findall(r"^FROM\s+(\S+)", dockerfile, flags=re.MULTILINE)
    container = _container("container-status")
    assert container["image"] == base
    assert container["command"] == ["python", "-I", "/app/container_status.py"]
    assert container["readinessProbe"]["exec"]["command"] == [
        *container["command"],
        "--check-heartbeat",
    ]
    assert container["livenessProbe"]["exec"]["command"] == [
        *container["command"],
        "--check-heartbeat",
    ]
    env = {var["name"]: var for var in container["env"]}
    assert env["CONTAINER_STATUS_SOURCE"]["value"] == "kubernetes"
    assert env["POD_NAMESPACE"]["valueFrom"] == {"fieldRef": {"fieldPath": "metadata.namespace"}}
    pod = _deployments()["container-status"]["spec"]["template"]["spec"]
    [script] = [volume for volume in pod["volumes"] if volume["name"] == "script"]
    assert script["configMap"]["name"] == "container-status-script"
    [mount] = [mount for mount in container["volumeMounts"] if mount["name"] == "script"]
    assert mount["mountPath"] == "/app"
    # okd-apply.sh makes the ConfigMap from the Compose script: both run the same file.
    apply = (ROOT / "manifests" / "okd-apply.sh").read_text(encoding="utf-8")
    assert 'container-status-script "$ROOT/docker/container-status/container_status.py"' in apply


def test_container_status_uses_the_service_names_of_alloy() -> None:
    # The overview panels put the container-status lines next to the lines of each service.
    assert dict(KUBERNETES_SERVICE_NAMES) == _renames()
