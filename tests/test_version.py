"""Keep every version copy aligned with pyproject.toml (docs/releasing.md).

The Release workflow also compares these files with the Git tag. This test catches any drift
before a tag is pushed.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import bioparser
from bioparser.api.app import app

ROOT = Path(__file__).resolve().parents[1]
_PEP440_PRERELEASE = re.compile(r"(a|b|rc)(\d+)$")


def _to_npm_semver(version: str) -> str:
    return _PEP440_PRERELEASE.sub(r"-\1.\2", version)


def test_package_versions_stay_in_sync() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project_version = pyproject["project"]["version"]
    expected_npm = _to_npm_semver(project_version)

    assert bioparser.__version__ == project_version
    assert app.version == project_version

    openapi = json.loads((ROOT / "frontend" / "openapi.json").read_text(encoding="utf-8"))
    assert openapi["info"]["version"] == project_version

    package_json = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert package_json["version"] == expected_npm

    package_lock = json.loads((ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    assert package_lock["version"] == expected_npm
    assert package_lock["packages"][""]["version"] == expected_npm
