"""The OKD manifests give each container only its own secrets, as files in /run/secrets."""

import re
import shutil
import subprocess
import sys
from collections import Counter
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
# The local copies that manifests/README.md tells you to make. Git ignores them.
LOCAL_COPIES = {"bioparser-configmap.yaml", "bioparser-secret.yaml"}
SECRET = "bioparser-secret"
SECRETS_DIR = "/run/secrets"
# The files in /run/secrets of each container, and their keys in the Secret. A container
# that is not here mounts no secret.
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
}
# The settings that read the files of each of our containers.
SETTINGS_OF: dict[tuple[str, str], type[BaseSettings]] = {
    ("bioparser-api-dep", "migrate"): _Passwords,
    ("bioparser-api-dep", "bioparser-api"): ApiSettings,
    ("parser-worker", "parser-worker"): WorkerSettings,
    ("extractor-worker", "extractor-worker"): ExtractWorkerSettings,
}
# The image of Redis, Postgres and vLLM reads the file through a setting with its path.
FILE_SETTINGS = {
    ("redis", "redis"): None,  # the start script reads the file
    ("postgres", "postgres"): ("POSTGRES_PASSWORD_FILE", "postgres_password"),
    ("vllm-server", "vllm"): ("HF_TOKEN_PATH", "hf_token"),
}
_URL = re.compile(r"[a-z][a-z0-9+.-]*://[^\s\"'`]+")
_VARIABLE = re.compile(r"\$\(([A-Z_][A-Z0-9_]*)\)")


def _objects(kind: str) -> list[dict[str, Any]]:
    objects: list[Any] = []
    for path in sorted(MANIFESTS.rglob("*.yaml")):
        if path.name not in LOCAL_COPIES:
            objects += yaml.safe_load_all(path.read_text(encoding="utf-8"))
    return [item for item in objects if item and item["kind"] == kind]


def _pods() -> dict[str, dict[str, Any]]:
    return {d["metadata"]["name"]: d["spec"]["template"]["spec"] for d in _objects("Deployment")}


def _containers() -> Iterator[tuple[tuple[str, str], dict[str, Any], dict[str, Any]]]:
    """Each container, also each init container: (Deployment, container), the pod, the container."""
    for name, pod in _pods().items():
        for container in [*pod.get("initContainers", []), *pod["containers"]]:
            yield (name, container["name"]), pod, container


def _config() -> dict[str, str]:
    [config] = _objects("ConfigMap")
    data: dict[str, str] = config["data"]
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


def test_no_pod_mounts_the_kubernetes_api_token() -> None:
    for name, pod in _pods().items():
        # No pod uses the API. In a Debian image, the token mount is in /run/secrets.
        assert pod.get("automountServiceAccountToken") is False, name


def test_each_container_mounts_only_its_own_secret_files() -> None:
    volume_of: dict[tuple[str, str], tuple[str, str]] = {}
    for key, pod, container in _containers():
        mounts = _secret_mounts(pod, container)
        if key not in SECRETS_OF:
            assert mounts == [], key
            continue
        [mount] = mounts
        # One read-only directory, without subPath: Kubernetes can change the files in it.
        assert mount == {"mountPath": SECRETS_DIR, "name": mount["name"], "readOnly": True}, key
        [volume] = [v for v in pod["volumes"] if v["name"] == mount["name"]]
        assert volume.keys() == {"name", "secret"}, key
        secret = volume["secret"]
        # Not optional: then a key that is not in the Secret stops the pod. With optional, the
        # pod starts without the file, and the error comes later.
        assert secret.keys() <= {"secretName", "defaultMode", "items"}, key
        assert secret["secretName"] == SECRET, key
        assert secret["defaultMode"] == 0o440, key
        assert all(item.keys() == {"key", "path"} for item in secret["items"]), key
        assert {item["path"]: item["key"] for item in secret["items"]} == SECRETS_OF[key], key
        volume_of[key] = (key[0], mount["name"])
    assert volume_of.keys() == SECRETS_OF.keys()
    # A volume of secrets belongs to one container. For example, the API container cannot
    # read the files of the migrate init container in the same pod.
    assert all(count == 1 for count in Counter(volume_of.values()).values()), volume_of


def test_the_file_names_are_the_names_of_the_settings() -> None:
    # as_posix: on Windows, str() of the path has backslashes.
    assert docker_secrets._RUN_SECRETS.as_posix() == SECRETS_DIR
    for key, settings in SETTINGS_OF.items():
        prefix = str(settings.model_config.get("env_prefix", "")).lower()
        fields = {prefix + field for field in settings.model_fields}
        assert SECRETS_OF[key].keys() <= fields, key
    for key, setting in FILE_SETTINGS.items():
        if setting is None:
            continue
        name, file = setting
        [container] = [c for k, _, c in _containers() if k == key]
        env = {var["name"]: var.get("value") for var in container.get("env", [])}
        assert env[name] == f"{SECRETS_DIR}/{file}", key
        assert file in SECRETS_OF[key], key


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


def test_the_configmap_and_git_hold_no_secret() -> None:
    config = _config()
    assert [key for key in config if _is_secret_name(key)] == []
    assert [key for key, value in config.items() if _url_passwords(value)] == []
    assert _objects("Secret") == []  # the Secret comes from files, not from Git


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
