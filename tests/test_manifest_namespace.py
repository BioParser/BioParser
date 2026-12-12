"""No committed OKD manifest sets a namespace.

okd-apply.sh gives the project to oc with -n. oc refuses an object that has a different
namespace in its YAML ("the namespace from the provided object ... does not match the
namespace ..."). Then the apply fails in a different project, for example in a fork.
"""

from pathlib import Path
from typing import Any

import yaml

MANIFESTS = Path(__file__).resolve().parents[1] / "manifests"
# Git ignores this local copy of the Secret. The copy is not a committed manifest.
LOCAL_COPIES = {"bioparser-secret.yaml"}


def _committed_manifests() -> list[Path]:
    return [path for path in sorted(MANIFESTS.rglob("*.yaml")) if path.name not in LOCAL_COPIES]


def test_no_committed_manifest_sets_a_namespace() -> None:
    paths = _committed_manifests()
    assert MANIFESTS / "bioparser-configmap.yaml" in paths  # the test found the manifests
    namespaces: dict[str, Any] = {}
    for path in paths:
        for document in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            metadata = (document or {}).get("metadata") or {}
            if "namespace" in metadata:
                namespaces[path.relative_to(MANIFESTS).as_posix()] = metadata["namespace"]
    assert namespaces == {}, "remove metadata.namespace: okd-apply.sh -n gives the project"
