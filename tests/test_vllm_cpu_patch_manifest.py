"""vLLM OKD CPU logprob patch files stay aligned."""

import ast
from pathlib import Path

import yaml

MANIFESTS = Path(__file__).resolve().parents[1] / "manifests" / "vllm"
SOURCE_PATCH = MANIFESTS / "cpu-logprob-sitecustomize.py"
SOURCE_VERIFY = MANIFESTS / "verify-cpu-logprob-patch.py"
CONFIGMAP = MANIFESTS / "vllm-cpu-patch-configmap.yaml"
DEPLOYMENT = MANIFESTS / "vllm-deployment.yaml"


def _module_source_without_docstring(path: Path) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assert isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant)
    assert isinstance(tree.body[0].value.value, str)
    lines = path.read_text(encoding="utf-8").splitlines()
    start = tree.body[0].end_lineno or 1
    return "\n".join(lines[start:]).strip() + "\n"


def _configmap_data() -> dict[str, str]:
    data = yaml.safe_load(CONFIGMAP.read_text(encoding="utf-8"))["data"]
    assert isinstance(data, dict)
    return data


def test_configmap_sitecustomize_matches_source_file() -> None:
    embedded = _configmap_data()["sitecustomize.py"]
    assert embedded.strip() == _module_source_without_docstring(SOURCE_PATCH).strip()


def test_configmap_verify_matches_source_file() -> None:
    embedded = _configmap_data()["verify-cpu-logprob-patch.py"]
    assert embedded.strip() == SOURCE_VERIFY.read_text(encoding="utf-8").strip()


def test_vllm_deployment_refuses_to_start_without_patch_files() -> None:
    text = DEPLOYMENT.read_text(encoding="utf-8")
    assert "name: vllm-cpu-patch" in text
    assert "verify-cpu-logprob-patch.py" in text
    assert 'test -f "$patch_dir/sitecustomize.py"' in text
    assert "name: PYTHONPATH" in text or "- name: PYTHONPATH" in text
