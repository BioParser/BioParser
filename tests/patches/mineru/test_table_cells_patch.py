"""The table patch rewrites MinerU and DocVortex after the glyph patch.

The files come from the wheels named by ``MINERU_VERSION`` and ``DOCVORTEX_VERSION``.
Hooks on ``bioparser_glyphs.py`` anchor on the glyph runtime, not the published wheels.
"""

import io
import json
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

import pytest

_PATCHES = Path(__file__).resolve().parents[3] / "docker" / "patches"
sys.path[:0] = [str(_PATCHES / "mineru"), str(_PATCHES)]

import glyph_edges.hooks as _GLYPH_PATCH
import table_cells.hooks as _TABLE_PATCH
from patchkit.hooks import Feature, apply_feature

pytestmark = pytest.mark.network

_GLYPH = _GLYPH_PATCH.FEATURE
_TABLE = _TABLE_PATCH.FEATURE
_RUNTIME = _TABLE.modules[0]

_WHEEL_ANCHORS: tuple[tuple[str, str], ...] = tuple(
    (hook.path, hook.old) for hook in _TABLE.hooks if hook.path != _TABLE_PATCH._GLYPHS
)
_GLYPH_ANCHORS: tuple[tuple[str, str], ...] = tuple(
    (hook.path, hook.old) for hook in _TABLE.hooks if hook.path == _TABLE_PATCH._GLYPHS
)


def _wheel_bytes(project: str, version: str) -> bytes:
    with urllib.request.urlopen(
        f"https://pypi.org/pypi/{project}/{version}/json", timeout=60
    ) as response:
        payload = json.load(response)
    wheels = [item for item in payload["urls"] if item["packagetype"] == "bdist_wheel"]
    pure = [item for item in wheels if item["filename"].endswith("py3-none-any.whl")]
    chosen = (pure or wheels)[0]
    with urllib.request.urlopen(chosen["url"], timeout=60) as response:
        downloaded = response.read()
    if not isinstance(downloaded, bytes):
        raise TypeError(project)
    return downloaded


def _text(site: Path, relative: str) -> str:
    return (site / relative).read_text(encoding="utf-8")


def _install(tmp_path: Path, sources: Path) -> Path:
    site = tmp_path / "site-packages"
    for package in ("mineru", "docvortex"):
        shutil.copytree(sources / package, site / package)
    return site


def _files(feature: Feature = _TABLE) -> list[str]:
    return list(dict.fromkeys(hook.path for hook in feature.hooks))


def _apply_glyph(site: Path) -> None:
    apply_feature(site, _GLYPH)


def _apply_table(site: Path) -> None:
    apply_feature(site, _TABLE)


def _assert_table_patch(site: Path) -> None:
    runtime = site / f"{_RUNTIME}.py"
    glyphs = site / _TABLE_PATCH._GLYPHS
    assert runtime.is_file()
    assert (site / "bioparser_table_match.py").is_file()
    assert glyphs.is_file()
    for relative in _files():
        text = _text(site, relative)
        compile(text, relative, "exec")
        for hook in _TABLE.hooks:
            if hook.path == relative:
                assert text.count(hook.new) == 1, hook.path
        if f"{_RUNTIME}." in text:
            assert text.count(f"import {_RUNTIME}\n") == 1, relative
    assert "bioparser_tables._bioparser_remember_native_cells" in _text(
        site, _TABLE_PATCH._MATERIAL
    )
    assert '"bioparser_table_cells",' in _text(site, _TABLE_PATCH._PAGES)
    assert "bioparser_tables._bioparser_structure_cells" in _text(site, _TABLE_PATCH._TABLES)
    assert "plot_html_table.bioparser_cells = []" in _text(site, _TABLE_PATCH._RECOVER)
    assert "bioparser_tables._bioparser_tables_extension" in glyphs.read_text(encoding="utf-8")
    assert "def _apply_vlm_table_cell_geometry" in _text(site, _TABLE_PATCH._TABLES)
    assert 'block.get("bioparser_table_cells")' in glyphs.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def published_sources(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from bioparser.parser.backend.mineru.schema import DOCVORTEX_VERSION, MINERU_VERSION

    root = tmp_path_factory.mktemp("table-published-sources")
    wheels = {
        "mineru": _wheel_bytes("mineru", MINERU_VERSION),
        "docvortex": _wheel_bytes("docvortex", DOCVORTEX_VERSION),
    }
    for project, payload in wheels.items():
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            archive.extractall(root)
        if not (root / project).is_dir():
            raise RuntimeError(project)
    return root


def test_published_sources_contain_wheel_anchors(published_sources: Path) -> None:
    for relative, anchor in _WHEEL_ANCHORS:
        assert anchor in (published_sources / relative).read_text(encoding="utf-8")
    for path in published_sources.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "bioparser_table_cells" not in text
        assert "def _bioparser_cells_from_native" not in text


def test_glyph_runtime_has_glyph_extension_anchors(tmp_path: Path, published_sources: Path) -> None:
    site = _install(tmp_path, published_sources)
    _apply_glyph(site)
    glyphs = site / _TABLE_PATCH._GLYPHS
    text = glyphs.read_text(encoding="utf-8")
    for _relative, anchor in _GLYPH_ANCHORS:
        assert anchor in text


def test_table_patch_follows_glyph_and_rewrites_once(
    tmp_path: Path, published_sources: Path
) -> None:
    site = _install(tmp_path, published_sources)
    _apply_glyph(site)
    assert "import bioparser_glyphs" in _text(site, _TABLE_PATCH._PAGES)
    _apply_table(site)
    _assert_table_patch(site)
    snapshot = {relative: _text(site, relative) for relative in _files()}
    _apply_table(site)
    assert snapshot == {relative: _text(site, relative) for relative in snapshot}


def test_table_patch_refuses_a_moved_wheel_anchor(tmp_path: Path, published_sources: Path) -> None:
    site = _install(tmp_path, published_sources)
    _apply_glyph(site)
    material = site / _TABLE_PATCH._MATERIAL
    needle = next(
        hook.old
        for hook in _TABLE.hooks
        if hook.path == _TABLE_PATCH._MATERIAL and "preserve_font_styles" in hook.old
    )
    text = material.read_text(encoding="utf-8")
    assert text.count(needle) == 1
    material.write_text(text.replace(needle, "    return content, result\n", 1), encoding="utf-8")
    with pytest.raises(SystemExit, match="does not match"):
        _apply_table(site)


def test_table_patch_refuses_a_moved_glyph_anchor(tmp_path: Path, published_sources: Path) -> None:
    site = _install(tmp_path, published_sources)
    _apply_glyph(site)
    glyphs = site / _TABLE_PATCH._GLYPHS
    needle = next(old for _path, old in _GLYPH_ANCHORS if "attach_lines" in old)
    text = glyphs.read_text(encoding="utf-8")
    assert needle in text
    glyphs.write_text(
        text.replace(needle, needle.replace("bioparser_lines", "bioparser_lines_moved"), 1),
        encoding="utf-8",
    )
    with pytest.raises(SystemExit, match="does not match"):
        _apply_table(site)
