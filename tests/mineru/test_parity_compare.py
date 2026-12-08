import copy
from typing import Any

from scripts.mineru_parity_lib.compare import (
    compare_documents,
    length_jitter_paths,
    line_errors,
    path_pattern,
    percent_change,
    repeat_jitter,
    stable_diffs,
    under_length_jitter,
)

_PAGE = {
    "type": "text",
    "bbox": [0.1, 0.2, 0.3, 0.4],
    "content": "hello",
    "continues_prev": False,
    "lines": [{"text": "hello", "bbox": [0.1, 0.2, 0.3, 0.4]}],
}


def _document() -> dict[str, Any]:
    return {
        "pages": [{"page_idx": 0, "blocks": [copy.deepcopy(_PAGE)]}],
        "extensions": {
            "bioparser_lines": {"version": 1, "pages": [], "errors": 0},
            "bioparser_tables": {"version": 1, "pages": []},
            "docvortex_layout": {"pages": [{"width_pt": 100}]},
        },
    }


def test_extensions_are_stripped_and_layout_stays() -> None:
    result = compare_documents(_document(), _document())
    assert result.ok
    assert result.diffs == ()


def test_a_private_key_on_the_finished_document_fails() -> None:
    patched = _document()
    patched["pages"][0]["blocks"][0]["_lines"] = [{"text": "note"}]
    result = compare_documents(_document(), patched)
    assert result.leaks == ("pages[0].blocks[0]._lines",)
    assert not result.ok


def test_an_extra_public_line_fails() -> None:
    patched = _document()
    patched["pages"][0]["blocks"][0]["lines"].append({"text": "more", "bbox": [0, 0, 1, 1]})
    result = compare_documents(_document(), patched)
    assert "pages[0].blocks[0].lines.length" in result.diffs
    assert "pages[0].blocks[0].lines[1]" in result.diffs
    assert path_pattern(result.diffs[0]).startswith("pages[].blocks[].lines")


def test_table_html_is_reported_and_does_not_fail() -> None:
    baseline = _document()
    patched = _document()
    baseline["pages"][0]["blocks"].append(
        {"type": "table_body", "content": "<table><td>1</td></table>", "bbox": [0, 0, 1, 1]}
    )
    patched["pages"][0]["blocks"].append(
        {"type": "table_body", "content": "<table><td>2</td></table>", "bbox": [0, 0, 1, 1]}
    )
    result = compare_documents(baseline, patched)
    assert result.ok
    assert result.table_html[0].path == "pages[0].blocks[1].content"
    assert result.table_html[0].baseline != result.table_html[0].patched


def test_a_table_box_change_still_fails() -> None:
    baseline = _document()
    patched = _document()
    baseline["pages"][0]["blocks"].append(
        {"type": "table_body", "content": "<table></table>", "bbox": [0, 0, 1, 1]}
    )
    patched["pages"][0]["blocks"].append(
        {"type": "table_body", "content": "<table></table>", "bbox": [0, 0, 1, 0.5]}
    )
    result = compare_documents(baseline, patched)
    assert result.diffs == ("pages[0].blocks[1].bbox[3]",)
    assert result.grouped == {"pages[].blocks[].bbox[]": 1}


def test_repeat_jitter_is_reported_and_does_not_hide_the_patched_diff() -> None:
    first = _document()
    second = _document()
    second["pages"][0]["blocks"][0]["bbox"][3] = 0.5
    second["pages"][0]["blocks"].append(
        {"type": "table_body", "content": "<table><td>2</td></table>", "bbox": [0, 0, 1, 1]}
    )
    first["pages"][0]["blocks"].append(
        {"type": "table_body", "content": "<table><td>1</td></table>", "bbox": [0, 0, 1, 1]}
    )
    jitter = repeat_jitter([first, second])
    assert jitter.diffs == ("pages[0].blocks[0].bbox[3]",)
    assert jitter.table_html == ("pages[0].blocks[1].content",)
    patched = copy.deepcopy(first)
    patched["pages"][0]["blocks"][0]["bbox"][3] = 0.9
    result = compare_documents(first, patched)
    assert result.diffs == ("pages[0].blocks[0].bbox[3]",)


def test_a_path_that_moves_between_repeats_does_not_fail_the_run() -> None:
    moved = _document()
    moved["pages"][0]["blocks"][0]["bbox"][3] = 0.9
    moving = compare_documents(_document(), moved)
    steady = _document()
    steady["pages"][0]["blocks"][0]["content"] = "other"
    held = compare_documents(_document(), steady)
    jitter = repeat_jitter([_document(), moved])
    assert stable_diffs([moving, held], jitter, repeat_jitter([])) == (
        "pages[0].blocks[0].content",
    )


def test_a_length_change_does_not_hide_the_later_index() -> None:
    first = _document()
    second = _document()
    inserted = copy.deepcopy(_PAGE)
    inserted["content"] = "inserted"
    second["pages"][0]["blocks"].insert(0, inserted)
    jitter = repeat_jitter([first, second])
    assert length_jitter_paths(jitter, repeat_jitter([])) == ("pages[0].blocks.length",)
    assert under_length_jitter("pages[0].blocks[0].content", ("pages[0].blocks.length",))
    patched = _document()
    patched["pages"][0]["blocks"][0]["content"] = "patched"
    result = compare_documents(first, patched)
    assert stable_diffs([result], jitter, repeat_jitter([])) == ("pages[0].blocks[0].content",)


def test_one_repeat_has_no_jitter() -> None:
    assert repeat_jitter([_document()]) == repeat_jitter([])


def test_patch_errors_fail_a_matching_document() -> None:
    patched = _document()
    patched["extensions"]["bioparser_lines"]["errors"] = 2
    result = compare_documents(_document(), patched)
    assert result.errors == 2
    assert not result.ok
    assert line_errors(_document()) == 0


def test_percent_change_is_none_when_the_baseline_is_zero() -> None:
    assert percent_change(10, 15) == 50
    assert percent_change(0, 15) is None


def test_batches_stay_near_thirty_parses_and_keep_a_cell_whole() -> None:
    from scripts.mineru_parity_lib.run import batch_cell_counts

    assert batch_cell_counts(2, 4) == [4]
    assert batch_cell_counts(2, 16) == [16]
    assert batch_cell_counts(1, 40) == [20, 20]
    assert batch_cell_counts(40, 1) == [1]
    assert sum(batch_cell_counts(2, 80)) == 80


def test_memory_samples_parse_docker_and_gpu_units() -> None:
    from scripts.mineru_parity_lib.run import _gpu_rise, _parse_memory

    assert _parse_memory("1.5GiB / 16GiB") == int(1.5 * 1024**3)
    assert _gpu_rise(100, [150, 120]) == 50 * 1024 * 1024
    assert _gpu_rise(None, [150]) is None
