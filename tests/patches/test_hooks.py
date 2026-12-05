"""Build-time checks for a patch feature."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docker" / "patches"))

from patchkit.hooks import Feature, apply_feature


def test_apply_feature_rejects_a_missing_helper(tmp_path: Path) -> None:
    site = tmp_path / "site"
    relative = "pkg/mod.py"
    (site / "pkg").mkdir(parents=True)
    (site / relative).write_text("def kept():\n    return 1\n", encoding="utf-8")
    source = tmp_path / "source"
    source.mkdir()
    (source / "runtime.py").write_text("VALUE = 1\n", encoding="utf-8")
    feature = Feature(
        name="demo",
        modules=("runtime",),
        source=source,
        hooks=(),
        required={"the file is missing": (relative,)},
        symbols={relative: ("kept", "gone")},
    )
    with pytest.raises(SystemExit, match="gone"):
        apply_feature(site, feature)
