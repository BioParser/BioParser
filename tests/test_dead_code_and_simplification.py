"""Regression tests for PR 4 dead-code removal and safe simplifications."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from bioparser.api.ets_edits_apply import (
    InvalidEtsEdit,
    normalize_patch_ets_edits,
    verify_projected_ets_edits,
)
from bioparser.api.extraction_artifact import LoadedExtractionEts
from bioparser.ets import edits as ets_edits
from bioparser.ets.edits import (
    CellEdit,
    StoredEdit,
    apply_job_edits,
    validate_new_cell_values,
)
from bioparser.ets.models import CanonicalEtsRow, EtsRow
from bioparser.extract.backend.default import linker, postprocess, table_grid
from bioparser.extract.models import Citation, ExtractionArtifact, Observation, TextRange
from bioparser.services.vllm import vllm as vllm_module
from bioparser.storage import (
    ArtifactMetadata,
    ArtifactNotFoundError,
    FileSystemArtifactStorage,
    StoragePayloadError,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _minimal_artifact() -> ExtractionArtifact:
    tr = TextRange(block_id="b1", start=0, end=4)
    return ExtractionArtifact(
        extractor="default",
        extractor_version="1",
        observations=[
            Observation(
                verbatimTraitName=Citation(text="mass", evidence=[tr]),
                verbatimTraitValue=Citation(text="12.5", evidence=[tr]),
            )
        ],
    )


def test_ets_row_and_canonical_ets_row_share_exact_56_column_order() -> None:
    ets_fields = list(EtsRow.model_fields)
    canonical_fields = list(CanonicalEtsRow.model_fields)
    assert len(ets_fields) == 56
    assert ets_fields == canonical_fields
    assert EtsRow.model_fields["taxonClass"].alias == "class"
    assert CanonicalEtsRow.model_fields["taxonClass"].alias == "class"
    assert not EtsRow.model_fields["measurementID"].is_required()
    assert CanonicalEtsRow.model_fields["measurementID"].is_required()
    assert CanonicalEtsRow.model_config.get("hide_input_in_errors") is True

    with pytest.raises(ValidationError):
        EtsRow.model_validate({"verbatimTraitName": "body mass", "aggregateMeasure": True})

    row = EtsRow.model_validate({"verbatimTraitName": "body mass", "class": "Mammalia"})
    dumped = row.model_dump(by_alias=True)
    assert dumped["class"] == "Mammalia"
    assert "taxonClass" not in dumped


@pytest.mark.anyio
async def test_patch_ets_edits_normalizes_each_edited_cell_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []
    real_normalize = ets_edits.normalize_edit_value

    def counting_normalize(column: str, value: str) -> str:
        calls.append((column, value))
        return real_normalize(column, value)

    monkeypatch.setattr(ets_edits, "normalize_edit_value", counting_normalize)

    base_row = EtsRow(
        measurementID="1",
        verbatimTraitName="mass",
        verbatimTraitValue="12.5",
        sex="female",
    )
    loaded = LoadedExtractionEts(
        artifact=_minimal_artifact(),
        extractor_rows=[base_row],
    )
    patch = [
        CellEdit(observation_index=0, column="sex", value="  Mixed  "),
        CellEdit(observation_index=0, column="measurementRemarks", value="line 1\nline 2"),
    ]
    batch = await normalize_patch_ets_edits(loaded, patch)
    verify_projected_ets_edits(
        loaded,
        existing=[StoredEdit(observation_index=0, column="verbatimLocality", value="Helsinki")],
        batch=batch,
        batch_sanitized=True,
    )

    # New batch edits are normalized once (not 3x); DB-loaded existing edits remain validated.
    assert calls == [
        ("sex", "  Mixed  "),
        ("measurementRemarks", "line 1\nline 2"),
        ("verbatimLocality", "Helsinki"),
    ]

    # Legacy/corrupt existing DB values are still caught even when batch_sanitized=True.
    with pytest.raises(InvalidEtsEdit):
        verify_projected_ets_edits(
            loaded,
            existing=[
                StoredEdit(
                    observation_index=0,
                    column="verbatimLocality",
                    value="x" * (ets_edits.MAX_EDIT_VALUE_LENGTH + 1),
                )
            ],
            batch=batch,
            batch_sanitized=True,
        )


def test_ets_validation_and_apply_still_normalize_by_default() -> None:
    base_row = EtsRow(measurementID="1", verbatimTraitName="body mass")
    validate_new_cell_values([CellEdit(0, "sex", "  mixed  ")])
    merged = apply_job_edits(
        [base_row],
        [StoredEdit(observation_index=0, column="measurementRemarks", value="a\nb")],
    )
    assert merged[0].measurementRemarks == "a | b"


def test_script_digits_translation_table_is_shared() -> None:
    assert linker.__dict__["SCRIPT_DIGITS"] is table_grid.SCRIPT_DIGITS
    assert postprocess.__dict__["SCRIPT_DIGITS"] is table_grid.SCRIPT_DIGITS
    assert "²³₀₁".translate(table_grid.SCRIPT_DIGITS) == "2301"


@pytest.mark.anyio
async def test_filesystem_storage_write_once_reads_and_errors(tmp_path: Path) -> None:
    storage = FileSystemArtifactStorage(tmp_path)
    meta_in = ArtifactMetadata(artifact_path="pdf/abc", media_type="application/pdf")
    await storage.store(b"hello world", meta_in)

    assert await storage.exists("pdf/abc")
    assert await storage.retrieve("pdf/abc") == b"hello world"
    meta = await storage.retrieve_metadata("pdf/abc")
    assert meta.size_bytes == 11
    blob_path, st = await storage.resolve_blob_path("pdf/abc")
    assert blob_path.is_file()
    assert st.st_size == 11

    # Tampered blob size fails immediately with StoragePayloadError.
    blob_path.write_bytes(b"short")
    with pytest.raises(StoragePayloadError):
        await storage.resolve_blob_path("pdf/abc")

    # Missing blob file fails immediately with ArtifactNotFoundError (no retry loop).
    blob_path.unlink()
    with pytest.raises(ArtifactNotFoundError):
        await storage.retrieve("pdf/abc")
    with pytest.raises(ArtifactNotFoundError):
        await storage.retrieve_metadata("pdf/abc")
    with pytest.raises(ArtifactNotFoundError):
        await storage.resolve_blob_path("pdf/abc")


def test_dead_vllm_symbols_removed() -> None:
    for removed in (
        "VLLMSchemaError",
        "VLLMTruncatedError",
        "_prefix_nbytes",
        "_byte_fit_end",
        "_end_reaching",
    ):
        assert not hasattr(vllm_module, removed)
    for removed_method in (
        "count_chat_tokens",
        "fit_prefix",
        "generate",
        "generate_model",
        "_chat_completion",
    ):
        assert not hasattr(vllm_module.VLLMService, removed_method)
