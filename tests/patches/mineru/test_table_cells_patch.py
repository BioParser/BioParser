"""The table patch rewrites MinerU and DocVortex after the glyph patch.

The files come from the wheels named by ``MINERU_VERSION`` and ``DOCVORTEX_VERSION``.
Hooks on ``bioparser_glyphs.py`` anchor on the glyph runtime, not the published wheels.
"""

import ast
import io
import json
import logging
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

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

_WHEEL_ANCHORS: tuple[tuple[str, str], ...] = tuple((hook.path, hook.old) for hook in _TABLE.hooks)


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
    assert "register_document_extension" in runtime.read_text(encoding="utf-8")
    assert "bioparser_tables" not in glyphs.read_text(encoding="utf-8")
    runtime_text = runtime.read_text(encoding="utf-8")
    assert "def _bioparser_apply_vlm_table_cell_geometry" in runtime_text
    assert "def _apply_vlm_table_cell_geometry" not in _text(site, _TABLE_PATCH._TABLES)
    assert "bioparser_tables._bioparser_apply_vlm_table_cell_geometry" in _text(
        site, _TABLE_PATCH._WINDOW
    )
    assert 'block.get("bioparser_table_cells")' in _text(site, "bioparser_tables.py")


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


def test_table_patch_leaves_the_glyph_runtime_in_place(
    tmp_path: Path, published_sources: Path
) -> None:
    site = _install(tmp_path, published_sources)
    _apply_glyph(site)
    glyphs = site / _TABLE_PATCH._GLYPHS
    before = glyphs.read_text(encoding="utf-8")
    assert "def register_block_extra" in before
    assert "def register_document_extension" in before
    _apply_table(site)
    assert glyphs.read_text(encoding="utf-8") == before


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


def _patched_medium_recognition(site: Path) -> Any:
    """The patched MinerU function, with its helpers left for the test to supply."""
    text = (site / "mineru/backend/analysis/pdf/tables.py").read_text(encoding="utf-8")
    tree = ast.parse(text)
    node = next(
        item
        for item in tree.body
        if isinstance(item, ast.FunctionDef) and item.name == "_apply_medium_table_recognition"
    )
    source = ast.get_source_segment(text, node)
    assert source is not None
    namespace: dict[str, Any] = {"Any": object, "logger": logging.getLogger("test-native-tables")}
    exec(compile("from __future__ import annotations\n" + source, "tables.py", "exec"), namespace)  # noqa: S102
    return namespace["_apply_medium_table_recognition"]


def _table_task(label: str, *, native: bool, html: str) -> dict[str, Any]:
    return {
        "label": label,
        "native": native,
        "table_block": {"content": html},
        "table_res": {},
    }


def _run_medium_recognition(apply: Any, tasks: list[dict[str, Any]]) -> list[tuple[str, list[str]]]:
    trace: list[tuple[str, list[str]]] = []

    def collect(_model_list: object, _inline: object, _images: object) -> list[dict[str, Any]]:
        return tasks

    def prepare(_context: object, found: list[dict[str, Any]]) -> None:
        trace.append(("ocr", [str(task["label"]) for task in found]))

    def cells(task: dict[str, Any], _records: object = None) -> list[dict[str, int]]:
        trace.append(("cells", [str(task["label"])]))
        return [{"row": 0, "col": 0}]

    class _Batch:
        def __init__(self, name: str) -> None:
            self.name = name

        def batch_predict(self, found: list[dict[str, Any]]) -> None:
            trace.append((self.name, [str(task["label"]) for task in found]))
            if self.name == "cls":
                for task in found:
                    result = task["table_res"]
                    assert isinstance(result, dict)
                    result["html"] = "<div><table><tr><td>M</td></tr></table></div>"
                    result["cls_label"] = "wireless"
                    result["cls_score"] = 0.95

    class _Wired:
        def predict(self, *_args: object, **_kwargs: object) -> str:
            trace.append(("wired", []))
            return "<table><tr><td>W</td></tr></table>"

    def trim(html: object) -> str:
        if not isinstance(html, str):
            return ""
        start = html.lower().find("<table")
        end = html.lower().rfind("</table>")
        if start >= 0 and end >= start:
            return html[start : end + len("</table>")]
        return html

    apply.__globals__["_collect_medium_table_tasks"] = collect
    apply.__globals__["_prepare_medium_table_ocr_results"] = prepare
    apply.__globals__["_trim_medium_table_html"] = trim
    apply.__globals__["bioparser_tables"] = SimpleNamespace(_bioparser_structure_cells=cells)
    apply.__globals__["AtomicModelName"] = SimpleNamespace(
        WiredTable="wired", WirelessTable="wireless"
    )
    context = SimpleNamespace(
        table_cls_model=_Batch("cls"),
        wireless_table_model=_Batch("wireless"),
        wired_table_model=_Wired(),
    )
    apply(context, [], [], [])
    return trace


def test_native_tables_skip_the_structure_models(tmp_path: Path, published_sources: Path) -> None:
    site = _install(tmp_path, published_sources)
    _apply_glyph(site)
    _apply_table(site)
    apply = _patched_medium_recognition(site)
    native_html = "<table><tr><td>Native</td></tr></table>"
    model_html = "<table><tr><td>Empty</td></tr></table>"
    native = _table_task("native", native=True, html=native_html)
    other = _table_task("model", native=False, html=model_html)

    assert _run_medium_recognition(apply, [native]) == [("ocr", ["native"]), ("cells", ["native"])]
    assert native["table_block"]["content"] == native_html
    assert native["table_block"]["bioparser_table_cells"] == [{"row": 0, "col": 0}]

    native = _table_task("native", native=True, html=native_html)
    other = _table_task("model", native=False, html=model_html)
    assert _run_medium_recognition(apply, [native, other]) == [
        ("ocr", ["native", "model"]),
        ("cells", ["native"]),
        ("cls", ["model"]),
        ("wireless", ["model"]),
        ("cells", ["model"]),
    ]
    assert native["table_block"]["content"] == native_html
    assert other["table_block"]["content"] == "<table><tr><td>M</td></tr></table>"
    assert other["table_block"]["bioparser_table_cells"] == [{"row": 0, "col": 0}]


def test_table_patch_requires_the_glyph_runtime(tmp_path: Path, published_sources: Path) -> None:
    site = _install(tmp_path, published_sources)
    _apply_glyph(site)
    (site / _TABLE_PATCH._GLYPHS).unlink()
    with pytest.raises(SystemExit, match="glyph_edges"):
        _apply_table(site)
