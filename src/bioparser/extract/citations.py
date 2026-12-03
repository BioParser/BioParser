"""Check that a stored range is the slice it names.

The schema cannot do this. It does not open the parser artifact.
"""

from __future__ import annotations

from bioparser.extract.errors import ExtractionFailedError
from bioparser.extract.models import (
    Citation,
    Correction,
    Interpretation,
    Observation,
    TextRange,
)
from bioparser.parser.models import ParserArtifact, TableContent, TextContent

_TargetKey = tuple[str, int | None, int | None]
_OrderKey = tuple[int, int, int]


def reject_mismatched_ranges(
    observations: list[Observation], parser_artifact: ParserArtifact
) -> None:
    """Reject a claimed range that is not the slice it names.

    Every citation has a range list. A range must stay inside its text block or
    table cell. Several ranges must follow the parser's reading order, and their
    slices must join to the citation text.
    An interpretation value is not compared with its passage.
    """
    texts, order = _blocks(parser_artifact)
    for observation in observations:
        for name in type(observation).model_fields:
            _check(getattr(observation, name), texts, order)


def _check(value: object, texts: dict[_TargetKey, str], order: dict[_TargetKey, _OrderKey]) -> None:
    if isinstance(value, Citation):
        _check_citation(value, texts, order)
    elif isinstance(value, Interpretation):
        _check_citation(value.passage, texts, order)
    elif isinstance(value, Correction):
        _check_citation(value.citation, texts, order)
        _check_citation(value.interpretation.passage, texts, order)


def _target_key(evidence: TextRange) -> _TargetKey:
    return (evidence.block_id, evidence.row, evidence.column)


def _check_citation(
    citation: Citation, texts: dict[_TargetKey, str], order: dict[_TargetKey, _OrderKey]
) -> None:
    parts: list[str] = []
    previous: tuple[_OrderKey, int] | None = None
    for evidence in citation.evidence:
        part = _slice(evidence, texts, order)
        key = _target_key(evidence)
        if previous is not None and _out_of_order(previous, evidence, order):
            raise ExtractionFailedError("cited ranges are out of reading order")
        previous = (order[key], evidence.end)
        parts.append(part)
    if "".join(parts) != citation.text:
        raise ExtractionFailedError("cited text does not match its range")


def _slice(
    evidence: TextRange, texts: dict[_TargetKey, str], order: dict[_TargetKey, _OrderKey]
) -> str:
    key = _target_key(evidence)
    text = texts.get(key)
    # Python slicing stops at the end of the string, so a range past the block
    # would otherwise look like a shorter slice.
    if text is None or key not in order or evidence.end > len(text):
        raise ExtractionFailedError("cited text does not match its range")
    return text[evidence.start : evidence.end]


def _out_of_order(
    previous: tuple[_OrderKey, int], evidence: TextRange, order: dict[_TargetKey, _OrderKey]
) -> bool:
    previous_target, previous_end = previous
    position = order[_target_key(evidence)]
    return position < previous_target or (
        position == previous_target and evidence.start < previous_end
    )


def _blocks(
    parser_artifact: ParserArtifact,
) -> tuple[dict[_TargetKey, str], dict[_TargetKey, _OrderKey]]:
    texts: dict[_TargetKey, str] = {}
    order: dict[_TargetKey, _OrderKey] = {}
    seen_blocks: set[str] = set()
    index = 0
    for page in parser_artifact.pages:
        for block in page.blocks:
            if block.block_id in seen_blocks:
                continue
            if isinstance(block.content, TextContent):
                seen_blocks.add(block.block_id)
                key: _TargetKey = (block.block_id, None, None)
                texts[key] = block.content.text
                order[key] = (index, -1, -1)
                index += 1
            elif isinstance(block.content, TableContent):
                seen_blocks.add(block.block_id)
                for cell in block.content.cells:
                    cell_key: _TargetKey = (block.block_id, cell.row, cell.column)
                    if cell_key in texts:
                        continue
                    texts[cell_key] = cell.text
                    order[cell_key] = (index, cell.row, cell.column)
                index += 1
    return texts, order
