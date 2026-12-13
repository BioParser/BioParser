"""The OKD manifests give each container only its own secrets, as files."""

import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml
from pydantic_settings import BaseSettings

from bioparser import docker_secrets
from bioparser.api.config import ApiSettings
from bioparser.db.bootstrap import APP_ROLE
from bioparser.db.migrate import _Passwords
from bioparser.worker.extract.config import ExtractWorkerSettings
from bioparser.worker.parse.config import WorkerSettings

MANIFESTS = Path(__file__).resolve().parents[1] / "manifests"
# Local secret copy only. Git ignores bioparser-secret.yaml. The cluster ConfigMap is
# manifests/bioparser-configmap.yaml and is included in these tests.
LOCAL_COPIES = {"bioparser-secret.yaml"}
SECRET = "bioparser-secret"
# Our images read the files in /run/secrets (bioparser.docker_secrets). The images of Redis,
# Postgres and vLLM read a path, in this directory.
RUN_SECRETS = "/run/secrets"
SECRETS_DIR = "/etc/bioparser/secrets"
# CRI-O on OKD mounts the subscription files of the node at /run/secrets, and it drops a pod
# volume at that path. In a Debian image, /var/run is /run.
NOT_A_MOUNT = {"/run/secrets", "/var/run/secrets"}
# The files of each container, and their keys in the Secret. A container that is not here
# mounts no secret.
SECRETS_OF = {
    ("bioparser-api-dep", "migrate"): {
        "bioparser_database_password": "POSTGRES_PASSWORD",
        "postgres_app_password": "POSTGRES_APP_PASSWORD",
    },
    ("bioparser-api-dep", "bioparser-api"): {
        "bioparser_redis_password": "REDIS_PASSWORD",
        "bioparser_database_password": "POSTGRES_APP_PASSWORD",
        "bioparser_api_key": "BIOPARSER_API_KEY",
    },
    ("parser-worker", "parser-worker"): {
        "bioparser_redis_password": "REDIS_PASSWORD",
        "bioparser_database_password": "POSTGRES_APP_PASSWORD",
    },
    ("extractor-worker", "extractor-worker"): {
        "bioparser_redis_password": "REDIS_PASSWORD",
        "bioparser_database_password": "POSTGRES_APP_PASSWORD",
    },
    ("redis", "redis"): {"redis_password": "REDIS_PASSWORD"},
    ("postgres", "postgres"): {"postgres_password": "POSTGRES_PASSWORD"},
    ("vllm-server", "vllm"): {"hf_token": "HF_TOKEN"},
    ("grafana", "grafana"): {"grafana_admin_password": "GRAFANA_ADMIN_PASSWORD"},
}
# The settings that read the files of each of our containers, in /run/secrets.
SETTINGS_OF: dict[tuple[str, str], type[BaseSettings]] = {
    ("bioparser-api-dep", "migrate"): _Passwords,
    ("bioparser-api-dep", "bioparser-api"): ApiSettings,
    ("parser-worker", "parser-worker"): WorkerSettings,
    ("extractor-worker", "extractor-worker"): ExtractWorkerSettings,
}
# The other images read their file through a variable with its path, or the start script reads it.
FILE_SETTINGS = {
    ("redis", "redis"): (None, "redis_password"),
    ("postgres", "postgres"): ("POSTGRES_PASSWORD_FILE", "postgres_password"),
    ("vllm-server", "vllm"): ("HF_TOKEN_PATH", "hf_token"),
    ("grafana", "grafana"): ("GF_SECURITY_ADMIN_PASSWORD__FILE", "grafana_admin_password"),
}
# The pods that use the Kubernetes API (manifests/logging/): Alloy reads the logs of the pods,
# and container-status lists the pods.
API_READERS = {"alloy", "container-status"}
# The rules of the Role of each one: (apiGroups, resources, verbs). container-status only lists
# the pods for the overview dashboard.
API_RULES = {
    "alloy": {(("",), ("pods",), ("get", "list", "watch")), (("",), ("pods/log",), ("get",))},
    "container-status": {(("",), ("pods",), ("list",))},
}
_URL = re.compile(r"[a-z][a-z0-9+.-]*://[^\s\"'`]+")
_VARIABLE = re.compile(r"\$\(([A-Z_][A-Z0-9_]*)\)")


def _manifest_paths() -> Iterator[Path]:
    for path in sorted(MANIFESTS.rglob("*.yaml")):
        if path.name not in LOCAL_COPIES:
            yield path


def _load_manifest(path: Path) -> list[dict[str, Any]]:
    return [item for item in yaml.safe_load_all(path.read_text(encoding="utf-8")) if item]


def _objects(kind: str) -> list[dict[str, Any]]:
    objects: list[Any] = []
    for path in _manifest_paths():
        objects += _load_manifest(path)
    return [item for item in objects if item["kind"] == kind]


def _pods() -> dict[str, dict[str, Any]]:
    return {d["metadata"]["name"]: d["spec"]["template"]["spec"] for d in _objects("Deployment")}


def _containers() -> Iterator[tuple[tuple[str, str], dict[str, Any], dict[str, Any]]]:
    """Each container, also each init container: (Deployment, container), the pod, the container."""
    for name, pod in _pods().items():
        for container in [*pod.get("initContainers", []), *pod["containers"]]:
            yield (name, container["name"]), pod, container


def _bioparser_configmap() -> dict[str, Any]:
    matches = [
        item for item in _objects("ConfigMap") if item["metadata"]["name"] == "bioparser-config"
    ]
    assert matches, "manifests/bioparser-configmap.yaml must define ConfigMap bioparser-config"
    [config] = matches
    return config


def _config() -> dict[str, str]:
    data: dict[str, str] = _bioparser_configmap()["data"]
    return data


def _strings(value: Any) -> Iterator[str]:
    """Each string in a parsed YAML value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _url_passwords(text: str) -> list[str]:
    """The URLs in text that hold a password."""
    return [url for url in _URL.findall(text) if urlsplit(url).password is not None]


def _is_secret_name(name: str) -> bool:
    """A name that ends in _FILE or _PATH holds a path, for example HF_TOKEN_PATH."""
    words = ("PASSWORD", "SECRET", "TOKEN", "API_KEY")
    return any(word in name for word in words) and not name.endswith(("_FILE", "_PATH"))


def _secret_mounts(pod: dict[str, Any], container: dict[str, Any]) -> list[dict[str, Any]]:
    """The mounts of the container that show data of a Secret or a token."""
    volumes = {volume["name"]: volume for volume in pod.get("volumes", [])}
    mounts = []
    for mount in container.get("volumeMounts", []):
        volume = volumes[mount["name"]]
        sources = volume.get("projected", {}).get("sources", [])
        if "secret" in volume or any("secret" in s or "serviceAccountToken" in s for s in sources):
            mounts.append(mount)
    return mounts


def _environment(container: dict[str, Any], config: dict[str, str]) -> dict[str, str]:
    """The variables of the container, with the values from the ConfigMap and $(NAME)."""
    values: dict[str, str] = {}
    for source in container.get("envFrom", []):
        if source.get("configMapRef", {}).get("name") == "bioparser-config":
            values.update(config)
    for var in container.get("env", []):
        if "value" in var:
            values[var["name"]] = _VARIABLE.sub(lambda m: values.get(m[1], m[0]), var["value"])
        elif "configMapKeyRef" in var.get("valueFrom", {}):
            values[var["name"]] = config[var["valueFrom"]["configMapKeyRef"]["key"]]
    return values


def test_no_manifest_disables_the_api_key() -> None:
    # Traefik on OKD has no login: the API key is the only login of the API.
    assert _config()["BIOPARSER_AUTH_DISABLED"] == "false"
    for key, _, container in _containers():
        names = {var["name"] for var in container.get("env", [])}
        assert "BIOPARSER_AUTH_DISABLED" not in names, key
    for configmap in _objects("ConfigMap"):
        if configmap["metadata"]["name"] != "bioparser-config":
            assert "BIOPARSER_AUTH_DISABLED" not in configmap.get("data", {}), configmap["metadata"]


def test_only_the_api_readers_mount_the_kubernetes_api_token() -> None:
    for name, pod in _pods().items():
        if name in API_READERS:
            assert pod.get("automountServiceAccountToken") is True, name
            assert pod.get("serviceAccountName") == name, name
        else:
            assert pod.get("automountServiceAccountToken") is False, name


def test_each_api_reader_can_only_read_the_pods_of_its_namespace() -> None:
    assert _objects("ClusterRole") == []
    assert _objects("ClusterRoleBinding") == []
    roles = {role["metadata"]["name"]: role for role in _objects("Role")}
    bindings = _objects("RoleBinding")
    assert len(bindings) == len(roles) == len(API_READERS)
    readers = set()
    for binding in bindings:
        [subject] = binding["subjects"]
        assert subject.keys() == {"kind", "name"}, subject
        assert subject["kind"] == "ServiceAccount", subject
        readers.add(subject["name"])
        role_ref = binding["roleRef"]
        assert role_ref["apiGroup"] == "rbac.authorization.k8s.io", role_ref
        assert role_ref["kind"] == "Role", role_ref
        rules = {
            (tuple(rule["apiGroups"]), tuple(rule["resources"]), tuple(sorted(rule["verbs"])))
            for rule in roles[role_ref["name"]]["rules"]
        }
        assert rules == API_RULES[subject["name"]], subject["name"]
    assert readers == API_READERS


def test_no_volume_is_mounted_at_run_secrets() -> None:
    """CRI-O on OKD mounts the subscription files of the node at /run/secrets.

    CRI-O then drops a pod volume with the same mountPath, and the container has no secret
    file. Compose does not show this, because Docker has no such mount.
    """
    for key, _, container in _containers():
        paths = {mount["mountPath"].rstrip("/") for mount in container.get("volumeMounts", [])}
        assert paths.isdisjoint(NOT_A_MOUNT), key


def test_each_container_mounts_only_its_own_secret_files() -> None:
    users: dict[tuple[str, str], set[str]] = {}
    for key, pod, container in _containers():
        mounts = _secret_mounts(pod, container)
        if key not in SECRETS_OF:
            assert mounts == [], key
            continue
        # One volume of secrets for each container.
        [name] = {mount["name"] for mount in mounts}
        [volume] = [v for v in pod["volumes"] if v["name"] == name]
        assert volume.keys() == {"name", "secret"}, key
        secret = volume["secret"]
        # Not optional: then a key that is not in the Secret stops the pod. With optional, the
        # pod starts without the file, and the error comes later.
        assert secret.keys() <= {"secretName", "defaultMode", "items"}, key
        assert secret["secretName"] == SECRET, key
        assert secret["defaultMode"] == 0o440, key
        assert all(item.keys() == {"key", "path"} for item in secret["items"]), key
        assert {item["path"]: item["key"] for item in secret["items"]} == SECRETS_OF[key], key
        if key in SETTINGS_OF:
            # Our images read /run/secrets: one read-only mount for each file.
            files = sorted(SECRETS_OF[key])
            expected = [
                {"mountPath": f"{RUN_SECRETS}/{f}", "subPath": f, "name": name, "readOnly": True}
                for f in files
            ]
            assert sorted(mounts, key=lambda mount: str(mount["mountPath"])) == expected, key
        else:
            # One read-only directory, without subPath: Kubernetes changes the files in it
            # after a change of the Secret.
            assert mounts == [{"mountPath": SECRETS_DIR, "name": name, "readOnly": True}], key
        users.setdefault((key[0], name), set()).add(key[1])
    seen = {(deployment, user) for (deployment, _), names in users.items() for user in names}
    assert seen == SECRETS_OF.keys()
    # A volume of secrets belongs to one container. For example, the API container cannot
    # read the files of the migrate init container in the same pod.
    assert all(len(names) == 1 for names in users.values()), users


def test_the_file_names_are_the_names_of_the_settings() -> None:
    # as_posix: on Windows, str() of the path has backslashes.
    assert docker_secrets._RUN_SECRETS.as_posix() == RUN_SECRETS
    for key, settings in SETTINGS_OF.items():
        prefix = str(settings.model_config.get("env_prefix", "")).lower()
        fields = {prefix + field for field in settings.model_fields}
        assert SECRETS_OF[key].keys() <= fields, key
    for key, (variable, file) in FILE_SETTINGS.items():
        assert file in SECRETS_OF[key], key
        [container] = [c for k, _, c in _containers() if k == key]
        if variable is None:
            assert f"{SECRETS_DIR}/{file}" in " ".join(container["args"]), key
        else:
            env = {var["name"]: var.get("value") for var in container.get("env", [])}
            assert env[variable] == f"{SECRETS_DIR}/{file}", key


def test_no_secret_is_in_an_environment_variable_or_a_command() -> None:
    for key, _, container in _containers():
        env = container.get("env", [])
        assert [var["name"] for var in env if _is_secret_name(var["name"])] == [], key
        assert [var["name"] for var in env if "secretKeyRef" in var.get("valueFrom", {})] == [], key
        sources = container.get("envFrom", [])
        assert [source for source in sources if "secretRef" in source] == [], key
        for text in _strings(container):
            assert "--requirepass" not in text, key
            assert "redis-cli -a" not in text, key
            assert _url_passwords(text) == [], key


def test_no_secret_kind_in_git() -> None:
    assert _objects("Secret") == []  # the Secret comes from files, not from Git


def test_every_configmap_in_git_holds_no_secret() -> None:
    for configmap in _objects("ConfigMap"):
        name = configmap["metadata"]["name"]
        data = configmap.get("data") or {}
        assert [key for key in data if _is_secret_name(key)] == [], name
        bad_values = [key for key, value in data.items() if _url_passwords(value)]
        assert bad_values == [], (name, bad_values)


def test_no_committed_manifest_string_holds_a_url_password() -> None:
    for path in _manifest_paths():
        for document in _load_manifest(path):
            for text in _strings(document):
                assert _url_passwords(text) == [], path.as_posix()


def test_only_migrate_connects_to_postgres_as_the_superuser() -> None:
    """#286: the API and the workers connect as bioparser_app. They parse files from users."""
    config = _config()
    users = {}
    for key, _, container in _containers():
        url = _environment(container, config).get("BIOPARSER_DATABASE_URL")
        if url is not None:
            assert urlsplit(url).password is None, key
            users[key] = urlsplit(url).username
    superuser = config["POSTGRES_USER"]
    assert superuser != APP_ROLE
    assert users == {
        ("bioparser-api-dep", "migrate"): superuser,
        ("bioparser-api-dep", "bioparser-api"): APP_ROLE,
        ("parser-worker", "parser-worker"): APP_ROLE,
        ("extractor-worker", "extractor-worker"): APP_ROLE,
    }
    # The password of the superuser goes only to migrate and to Postgres.
    readers = {key for key, files in SECRETS_OF.items() if "POSTGRES_PASSWORD" in files.values()}
    assert readers == {("bioparser-api-dep", "migrate"), ("postgres", "postgres")}


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None, reason="needs a POSIX shell"
)
def test_redis_gets_its_password_only_on_stdin(tmp_path: Path) -> None:
    """The start script of Redis, with a stand-in redis-server that writes its input."""
    [container] = _pods()["redis"]["containers"]
    script = container["args"][0].replace(f"{SECRETS_DIR}/", f"{tmp_path}/")
    stand_in = tmp_path / "redis-server"
    stand_in.write_text('#!/bin/sh\necho "args: $*"\ncat\n', encoding="utf-8")
    stand_in.chmod(0o700)
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "LC_ALL": "C", "REDIS_MAX_MEMORY": "512mb"}

    def start(password: str) -> subprocess.CompletedProcess[str]:
        (tmp_path / "redis_password").write_text(password, encoding="utf-8")
        command = [*container["command"], script]
        return subprocess.run(command, env=env, capture_output=True, text=True, check=False)

    started = start("0a1b2c3d\n")
    assert started.returncode == 0, started.stderr
    args, config = started.stdout.splitlines()
    # "-" first: redis-server reads its config on stdin.
    assert args.startswith("args: - --appendonly yes ")
    assert "0a1b2c3d" not in args
    assert config == 'requirepass "0a1b2c3d"'
    for bad in ("", "canary value", 'canary"value', "canary\\value", "canary\nvalue", "canaryé"):
        stopped = start(bad)
        # redis-server did not start, and the message does not show the value.
        assert (stopped.returncode, stopped.stdout) == (1, ""), repr(bad)
        assert "canary" not in stopped.stderr
