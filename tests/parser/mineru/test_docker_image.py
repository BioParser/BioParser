import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from bioparser.parser.backend.mineru.schema import DOCVORTEX_VERSION, MINERU_VERSION
from bioparser.services.mineru.client import DEFAULT_TIER, MAX_WAIT_SECONDS

_REPO = Path(__file__).resolve().parents[3]
_DOCKERFILE = _REPO / "docker" / "mineru.Dockerfile"
_MINERU_LOCKS = _REPO / "docker" / "mineru"
_COMPOSE = [_REPO / f"docker-compose{suffix}.yml" for suffix in ("", ".cpu", ".gpu")]
_STAGE = re.compile(r"^FROM runtime AS (\w+)$(.*?)(?=^FROM |\Z)", re.MULTILINE | re.DOTALL)
_RUNTIME = re.compile(r"^FROM base AS runtime$(.*?)(?=^FROM |\Z)", re.MULTILINE | re.DOTALL)
_SERVED = re.compile(r'^CMD \["--tier", "([a-z]+)"', re.MULTILINE)
_VERIFIED = re.compile(r"models verify --tier ([a-z]+)")
_ENTRYPOINT = re.compile(r"^ENTRYPOINT (\[.*\])$", re.MULTILINE)
# A --tier is a ceiling. Model sets come in basic and standard; Advanced runs on Standard's.
_MODELS_FOR_TIER = {"basic": "basic", "standard": "standard", "advanced": "standard"}
_OTEL_FLOOR = "opentelemetry-api>=1.46.1"


def _lock_dependencies(target: str) -> list[str]:
    path = _MINERU_LOCKS / target / "pyproject.toml"
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return list(data["project"]["dependencies"])


def _lock_tool_uv(target: str) -> dict[str, object]:
    data = tomllib.loads((_MINERU_LOCKS / target / "pyproject.toml").read_text(encoding="utf-8"))
    tool_uv = data.get("tool", {}).get("uv", {})
    return dict(tool_uv) if isinstance(tool_uv, dict) else {}


def _lock_environments(target: str) -> list[str]:
    environments = _lock_tool_uv(target).get("environments", [])
    return list(environments) if isinstance(environments, list) else []


def _locked_package_version(target: str, name: str) -> str:
    lock = tomllib.loads((_MINERU_LOCKS / target / "uv.lock").read_text(encoding="utf-8"))
    for package in lock["package"]:
        if package["name"] == name:
            return str(package["version"])
    raise AssertionError(f"{name} missing from docker/mineru/{target}/uv.lock")


def _locked_opentelemetry_api_version(target: str) -> str:
    return _locked_package_version(target, "opentelemetry-api")


def test_mineru_image_pins_the_schema_version() -> None:
    cpu = _lock_dependencies("cpu")
    gpu = _lock_dependencies("gpu")
    assert f"mineru=={MINERU_VERSION}" in cpu
    assert f"mineru[full]=={MINERU_VERSION}" in gpu


def test_each_mineru_install_pins_the_docvortex_the_fixtures_came_from() -> None:
    # mineru accepts a range of docvortex releases, and docvortex makes the middle.json.
    pin = f"docvortex=={DOCVORTEX_VERSION}"
    assert pin in _lock_dependencies("cpu")
    assert pin in _lock_dependencies("gpu")


def test_mineru_image_skips_opentelemetry_api_1_46_0_for_fastapi_telemetry() -> None:
    # FastAPI 0.165 calls get_logger with positional args; 1.46.0 broke that, 1.46.1 fixed it.
    for target in ("cpu", "gpu"):
        assert _OTEL_FLOOR in _lock_dependencies(target)
        assert _locked_opentelemetry_api_version(target) != "1.46.0"


def test_mineru_lock_projects_are_virtual_not_packages() -> None:
    for target in ("cpu", "gpu"):
        assert _lock_tool_uv(target).get("package") is False


def test_mineru_lock_projects_scope_supported_platforms() -> None:
    assert _lock_environments("cpu") == [
        "sys_platform == 'linux'",
        "sys_platform == 'win32' and platform_machine == 'AMD64'",
    ]
    assert _lock_environments("gpu") == ["sys_platform == 'linux'"]


def test_gpu_lock_keeps_documented_vllm_for_linux() -> None:
    major, minor, *_ = (int(part) for part in _locked_package_version("gpu", "vllm").split("."))
    assert (major, minor) >= (0, 30)


def test_mineru_dockerfile_syncs_locked_dependencies_for_each_target() -> None:
    text = _DOCKERFILE.read_text(encoding="utf-8")
    assert text.count("uv sync --locked --directory /tmp/mineru-deps") == 2
    assert 'uv pip install --python /opt/mineru/bin/python "mineru' not in text


@pytest.mark.parametrize("target", ["cpu", "gpu"])
def test_mineru_lockfile_matches_its_pyproject(target: str) -> None:
    subprocess.run(
        ["uv", "lock", "--check"],
        cwd=_MINERU_LOCKS / target,
        check=True,
    )


def test_mineru_fixtures_come_from_the_pinned_service() -> None:
    # The image, the mapper and the fixtures move together. A fixture from another
    # version would let the mapper tests pass against a document the service never sends.
    fixtures = sorted(_REPO.glob("tests/parser/fixtures/mineru-middle*.json"))
    assert fixtures
    for path in fixtures:
        producer = json.loads(path.read_text(encoding="utf-8"))["metadata"]["producer"]
        assert producer == {"name": "mineru", "version": MINERU_VERSION}, path.name


def test_each_mineru_target_serves_the_tiers_its_models_cover() -> None:
    # cpu serves the client's default tier. gpu serves up to Advanced, so Standard, the tier the
    # GPU stack asks for, and Advanced both run. Since MinerU 4.1 a Standard ceiling lacks Advanced.
    stages = dict(_STAGE.findall(_DOCKERFILE.read_text(encoding="utf-8")))
    served = {name: _SERVED.findall(body) for name, body in stages.items()}
    verified = {name: _VERIFIED.findall(body) for name, body in stages.items()}
    assert served == {"cpu": [DEFAULT_TIER], "gpu": ["advanced"]}
    assert verified == {
        name: [_MODELS_FOR_TIER[tier] for tier in tiers] for name, tiers in served.items()
    }


@pytest.mark.parametrize("name", ["ORT_DISABLE_TELEMETRY", "MINERU_TELEMETRY_DISABLED"])
def test_mineru_image_turns_off_usage_telemetry(name: str) -> None:
    # ONNX Runtime 1.32 sends Microsoft telemetry from `import onnxruntime` on, unless its
    # variable is set before the process starts. MinerU's own variable is for its Doclib server.
    # Both targets build on runtime, so no stage sets either variable again.
    text = _DOCKERFILE.read_text(encoding="utf-8")
    [runtime] = _RUNTIME.findall(text)
    assignment = re.compile(rf"^(?:ENV\s+|\s+){name}=(\S+)", re.MULTILINE)
    assert assignment.findall(runtime) == ["1"]
    assert assignment.findall(text) == ["1"]


def test_compose_leaves_the_mineru_command_to_the_image() -> None:
    for path in _COMPOSE:
        assert "--tier" not in path.read_text(encoding="utf-8"), path.name


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None, reason="needs a POSIX shell"
)
def test_mineru_entrypoint_passes_each_setting_as_one_argument(tmp_path: Path) -> None:
    # The ENTRYPOINT's sh script, run against a mineru-api stub that prints its arguments.
    dockerfile = _DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", "")
    tini, separator, shell, flag, script, argv0 = json.loads(_ENTRYPOINT.findall(dockerfile)[0])
    assert (tini, separator, shell, flag) == ("/usr/bin/tini", "--", "/bin/sh", "-c")
    stub = tmp_path / "mineru-api"
    stub.write_text("#!/bin/sh\nprintf '%s\\0' \"$@\"\n", encoding="utf-8")
    stub.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "MINERU_API_CONCURRENCY": "2 --allow-http-source",
        "MINERU_API_TASK_TIMEOUT": "3900 --api-key x",
    }
    result = subprocess.run(
        ["sh", "-c", script, argv0, "--tier", "basic"],
        env=env,
        capture_output=True,
        check=True,
    )
    args = result.stdout.decode().split("\0")[:-1]
    fixed = ["--host", "0.0.0.0", "--port", "8000", "--preload-models"]
    assert args == [
        *fixed,
        "--concurrency",
        "2 --allow-http-source",
        "--task-timeout",
        "3900 --api-key x",
        "--tier",
        "basic",
    ]


def test_mineru_stops_a_parse_only_after_the_client_gave_up_on_it() -> None:
    # A parse that reaches --task-timeout makes mineru-api refuse all work until it restarts.
    # The image default stays above the wait used when a caller passes no limit.
    [timeout] = re.findall(
        r"MINERU_API_TASK_TIMEOUT=(\d+)", _DOCKERFILE.read_text(encoding="utf-8")
    )
    assert int(timeout) > MAX_WAIT_SECONDS
