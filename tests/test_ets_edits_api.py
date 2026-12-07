"""API tests for persisting curator edits via PATCH /api/jobs/{job_id}/ets."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from stubs import StubArtifactStorage, StubJobs, StubParseQueue

from bioparser.api.app import app
from bioparser.artifact_paths import ets_edits_path
from bioparser.ets.edits import MAX_EDIT_VALUE_LENGTH
from bioparser.extract.models import (
    Citation,
    ExtractionArtifact,
    Interpretation,
    Observation,
    TextRange,
)
from bioparser.jobs import JobState, JobStatus
from bioparser.storage import (
    ArtifactMetadata,
    FileSystemArtifactStorage,
    StorageError,
)

JOB_ID = UUID("3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34")
DOC_CHECKSUM = "a" * 64
PARSE_REF = f"pdf/{DOC_CHECKSUM}/parsed/mineru/8/standard"
EXTRACT_REF = f"{PARSE_REF}/extracted/default/5/{JOB_ID}"


def _sample_artifact() -> ExtractionArtifact:
    evidence = [TextRange(block_id="p1-b0", start=0, end=10)]
    return ExtractionArtifact(
        extractor="default",
        extractor_version="5",
        observations=[
            Observation(
                verbatimTraitName=Citation(text="body mass", evidence=evidence),
                verbatimScientificName=Citation(text="M. musculus", evidence=evidence),
                scientificName=Interpretation(
                    value="Mus musculus",
                    passage=Citation(text="M. musculus", evidence=evidence),
                ),
                verbatimTraitValue=Citation(text="21.5", evidence=evidence),
                verbatimTraitUnit=Citation(text="g", evidence=evidence),
            ),
            Observation(
                verbatimTraitName=Citation(text="wing length", evidence=evidence),
                verbatimScientificName=Citation(text="S. araneus", evidence=evidence),
                scientificName=Interpretation(
                    value="Sorex araneus",
                    passage=Citation(text="S. araneus", evidence=evidence),
                ),
                verbatimTraitValue=Citation(text="42", evidence=evidence),
                verbatimTraitUnit=Citation(text="mm", evidence=evidence),
            ),
        ],
    )


def _seed_done_job(
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
    *,
    status: JobStatus = "done",
) -> None:
    storage, jobs, _, _ = stub_api_adapters
    payload = _sample_artifact().model_dump_json().encode("utf-8")
    if status == "done":
        storage.artifacts[EXTRACT_REF] = (
            payload,
            ArtifactMetadata(artifact_path=EXTRACT_REF, media_type="application/json"),
        )
    fields: dict[str, object] = {
        "job_id": JOB_ID,
        "status": status,
        "parser": "mineru",
        "extractor": "default",
        "document_checksum": DOC_CHECKSUM,
        "created_at": datetime(2026, 11, 10, 10, 0, tzinfo=UTC),
    }
    if status in ("parsed", "extracting", "done"):
        fields["parse_result_ref"] = PARSE_REF
    if status == "done":
        fields["extract_result_ref"] = EXTRACT_REF
    if status == "failed":
        fields["error_code"] = "internal_error"
        fields["failed_stage"] = "queued"
    if status == "cancelled":
        fields["cancelled_stage"] = "queued"
    jobs.states[str(JOB_ID)] = JobState.model_validate(fields)


def test_patch_ets_persists_edits_in_storage_and_subsequent_get(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    storage, _, _, _ = stub_api_adapters
    _seed_done_job(stub_api_adapters)
    original_extraction = storage.artifacts[EXTRACT_REF][0]

    patch = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={
            "edits": [
                {
                    "row_index": 0,
                    "fields": {
                        "measurementMethod": "digital calipers",
                        "sex": "female",
                        "verbatimTraitValue": "22.0",
                        "taxonRank": "subspecies",
                    },
                }
            ]
        },
    )
    assert patch.status_code == 200
    assert patch.headers.get("cache-control") == "no-store"
    body = patch.json()
    assert body["rows"][0]["measurementMethod"] == "digital calipers"
    assert body["rows"][0]["sex"] == "female"
    assert body["rows"][0]["verbatimTraitValue"] == "22.0"
    assert body["rows"][0]["taxonRank"] == "subspecies"
    assert body["rows"][1]["verbatimTraitName"] == "wing length"

    # Original extraction artifact stays immutable; curator edits live under jobs/<id>/ets-edits.
    assert storage.artifacts[EXTRACT_REF][0] == original_extraction
    edits_key = ets_edits_path(JOB_ID)
    assert edits_key in storage.artifacts
    stored_edits = json.loads(storage.artifacts[edits_key][0])
    assert stored_edits == {
        "schema_version": "1",
        "rows": {
            "1": {
                "measurementMethod": "digital calipers",
                "sex": "female",
                "verbatimTraitValue": "22.0",
                "taxonRank": "subspecies",
            }
        },
    }

    # Subsequent GET /ets returns the persisted edits with no-store cache policy.
    fetched = client.get(f"/api/jobs/{JOB_ID}/ets")
    assert fetched.status_code == 200
    assert fetched.headers.get("cache-control") == "no-store"
    assert fetched.json() == body


def test_patch_ets_merges_incremental_updates_and_clears_optional_fields(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    storage, _, _, _ = stub_api_adapters
    _seed_done_job(stub_api_adapters)

    first = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={"edits": [{"row_index": 0, "fields": {"sex": "male", "lifeStage": "adult"}}]},
    )
    assert first.status_code == 200

    second = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={
            "edits": [
                {"row_index": 0, "fields": {"sex": "   ", "measurementRemarks": "line 1\nline 2"}},
                {"row_index": 1, "fields": {"verbatimLocality": "Åland"}},
            ]
        },
    )
    assert second.status_code == 200
    rows = second.json()["rows"]
    assert rows[0]["sex"] is None
    assert rows[0]["lifeStage"] == "adult"
    assert rows[0]["measurementRemarks"] == "line 1\nline 2"
    assert rows[1]["verbatimLocality"] == "Åland"

    stored_edits = json.loads(storage.artifacts[ets_edits_path(JOB_ID)][0])
    assert stored_edits["rows"] == {
        "1": {"lifeStage": "adult", "measurementRemarks": "line 1\nline 2"},
        "2": {"verbatimLocality": "Åland"},
    }


def test_patch_ets_with_real_filesystem_storage(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
    tmp_path: Path,
) -> None:
    previous_storage, jobs, _, _ = stub_api_adapters
    fs_storage = FileSystemArtifactStorage(tmp_path / "artifacts")
    app.state.artifact_storage = fs_storage
    try:
        asyncio.run(
            fs_storage.store(
                _sample_artifact().model_dump_json().encode("utf-8"),
                ArtifactMetadata(artifact_path=EXTRACT_REF, media_type="application/json"),
            )
        )
        jobs.states[str(JOB_ID)] = JobState(
            job_id=JOB_ID,
            status="done",
            parser="mineru",
            extractor="default",
            document_checksum=DOC_CHECKSUM,
            parse_result_ref=PARSE_REF,
            extract_result_ref=EXTRACT_REF,
            created_at=datetime(2026, 11, 10, 10, 0, tzinfo=UTC),
        )

        first = client.patch(
            f"/api/jobs/{JOB_ID}/ets",
            json={"edits": [{"row_index": 0, "fields": {"measurementMethod": "scale"}}]},
        )
        assert first.status_code == 200
        second = client.patch(
            f"/api/jobs/{JOB_ID}/ets",
            json={"edits": [{"row_index": 0, "fields": {"measurementMethod": "balance"}}]},
        )
        assert second.status_code == 200
        assert second.json()["rows"][0]["measurementMethod"] == "balance"

        edits_ref = ets_edits_path(JOB_ID)
        assert (fs_storage.root_path / f"{edits_ref}.meta.json").is_file()
        fetched = client.get(f"/api/jobs/{JOB_ID}/ets")
        assert fetched.status_code == 200
        assert fetched.json()["rows"][0]["measurementMethod"] == "balance"
    finally:
        app.state.artifact_storage = previous_storage


def test_patch_ets_requires_auth(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    _seed_done_job(stub_api_adapters)
    res = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        headers={"X-API-Key": "wrong-key"},
        json={"edits": [{"row_index": 0, "fields": {"sex": "female"}}]},
    )
    assert res.status_code == 401


def test_patch_ets_missing_and_invalid_job_id(client: TestClient) -> None:
    missing = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={"edits": [{"row_index": 0, "fields": {"sex": "female"}}]},
    )
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "job_not_found"

    invalid = client.patch(
        "/api/jobs/not-a-uuid/ets",
        json={"edits": [{"row_index": 0, "fields": {"sex": "female"}}]},
    )
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["code"] == "invalid_job_id"


@pytest.mark.parametrize(
    "status", ["queued", "parsing", "parsed", "extracting", "failed", "cancelled"]
)
def test_patch_ets_rejects_unfinished_job(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
    status: JobStatus,
) -> None:
    _seed_done_job(stub_api_adapters, status=status)
    res = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={"edits": [{"row_index": 0, "fields": {"sex": "female"}}]},
    )
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "artifact_not_available"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"edits": []},
        {"edits": [{"row_index": 0, "fields": {}}]},
        {"edits": [{"row_index": -1, "fields": {"sex": "female"}}]},
        {"edits": [{"row_index": True, "fields": {"sex": "female"}}]},
        {"edits": [{"row_index": "0", "fields": {"sex": "female"}}]},
        {"edits": [{"row_index": 0, "fields": {"warnings": "x"}}]},
        {"edits": [{"row_index": 0, "fields": {"measurementID": "99"}}]},
        {"edits": [{"row_index": 0, "fields": {"unknownColumn": "x"}}]},
        {"edits": [{"row_index": 0, "fields": {"sex": 123}}]},
        {"edits": [{"row_index": 0, "fields": {"sex": True}}]},
        {"edits": [{"row_index": 0, "fields": {"sex": "female"}, "extra": 1}]},
        {"edits": [{"row_index": 0, "fields": {"sex": "female"}}], "extra": 1},
    ],
)
def test_patch_ets_rejects_invalid_schema_payloads(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
    payload: dict[str, object],
) -> None:
    _seed_done_job(stub_api_adapters)
    res = client.patch(f"/api/jobs/{JOB_ID}/ets", json=payload)
    assert res.status_code == 422


@pytest.mark.parametrize(
    ("edits", "expected_fragment"),
    [
        ([{"row_index": 2, "fields": {"sex": "female"}}], "row_index"),
        ([{"row_index": 0, "fields": {"verbatimTraitName": None}}], "verbatimTraitName"),
        ([{"row_index": 0, "fields": {"verbatimTraitName": "   "}}], "verbatimTraitName"),
        (
            [{"row_index": 0, "fields": {"measurementRemarks": "x" * (MAX_EDIT_VALUE_LENGTH + 1)}}],
            str(MAX_EDIT_VALUE_LENGTH),
        ),
    ],
)
def test_patch_ets_rejects_invalid_domain_edits_with_structured_error(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
    edits: list[dict[str, object]],
    expected_fragment: str,
) -> None:
    _seed_done_job(stub_api_adapters)
    res = client.patch(f"/api/jobs/{JOB_ID}/ets", json={"edits": edits})
    assert res.status_code == 422
    detail = res.json()["detail"]
    assert detail["code"] == "invalid_ets_edit"
    assert expected_fragment in detail["message"]


def test_patch_ets_storage_error_returns_503(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    storage, _, _, _ = stub_api_adapters
    _seed_done_job(stub_api_adapters)
    storage.store_error = StorageError("disk full")

    res = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={"edits": [{"row_index": 0, "fields": {"sex": "female"}}]},
    )
    assert res.status_code == 503
    assert res.json()["detail"]["code"] == "storage_unavailable"


def test_get_ets_returns_500_when_stored_edits_artifact_is_corrupt(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    storage, _, _, _ = stub_api_adapters
    _seed_done_job(stub_api_adapters)
    asyncio.run(
        storage.replace(
            b"{not valid json",
            ArtifactMetadata(artifact_path=ets_edits_path(JOB_ID), media_type="application/json"),
        )
    )
    res = client.get(f"/api/jobs/{JOB_ID}/ets")
    assert res.status_code == 500
    assert res.json()["detail"]["code"] == "artifact_invalid"

    patch_res = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={"edits": [{"row_index": 0, "fields": {"sex": "female"}}]},
    )
    assert patch_res.status_code == 500
    assert patch_res.json()["detail"]["code"] == "artifact_invalid"


def test_missing_edits_blob_returns_500_instead_of_wiping_saved_edits(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
    tmp_path: Path,
) -> None:
    previous_storage, jobs, _, _ = stub_api_adapters
    fs_storage = FileSystemArtifactStorage(tmp_path / "artifacts")
    app.state.artifact_storage = fs_storage
    try:
        asyncio.run(
            fs_storage.store(
                _sample_artifact().model_dump_json().encode("utf-8"),
                ArtifactMetadata(artifact_path=EXTRACT_REF, media_type="application/json"),
            )
        )
        jobs.states[str(JOB_ID)] = JobState(
            job_id=JOB_ID,
            status="done",
            parser="mineru",
            extractor="default",
            document_checksum=DOC_CHECKSUM,
            parse_result_ref=PARSE_REF,
            extract_result_ref=EXTRACT_REF,
            created_at=datetime(2026, 11, 10, 10, 0, tzinfo=UTC),
        )

        ok = client.patch(
            f"/api/jobs/{JOB_ID}/ets",
            json={"edits": [{"row_index": 0, "fields": {"measurementMethod": "scale"}}]},
        )
        assert ok.status_code == 200

        # Corrupt storage by removing the referenced .data blob while keeping .meta.json.
        edits_ref = ets_edits_path(JOB_ID)
        for blob in fs_storage.root_path.glob(f"{edits_ref}.*.data"):
            blob.unlink()

        fetched = client.get(f"/api/jobs/{JOB_ID}/ets")
        assert fetched.status_code == 500
        assert fetched.json()["detail"]["code"] == "artifact_invalid"

        # PATCH must also fail 500 rather than treating the missing blob as empty and wiping edits.
        patched = client.patch(
            f"/api/jobs/{JOB_ID}/ets",
            json={"edits": [{"row_index": 0, "fields": {"sex": "female"}}]},
        )
        assert patched.status_code == 500
        assert patched.json()["detail"]["code"] == "artifact_invalid"
    finally:
        app.state.artifact_storage = previous_storage


def test_patch_ets_handles_lone_surrogates_noop_and_reverting_all_edits(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    storage, _, _, _ = stub_api_adapters
    _seed_done_job(stub_api_adapters)
    edits_key = ets_edits_path(JOB_ID)

    # No-op edit matching the base row does not create an empty edits file.
    noop = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={"edits": [{"row_index": 0, "fields": {"verbatimTraitValue": "21.5"}}]},
    )
    assert noop.status_code == 200
    assert edits_key not in storage.artifacts

    # Lone surrogate in raw JSON is stripped cleanly rather than crashing.
    surrogate = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        content=b'{"edits":[{"row_index":0,"fields":{"measurementMethod":"\\ud800scale"}}]}',
        headers={"Content-Type": "application/json"},
    )
    assert surrogate.status_code == 200
    assert surrogate.json()["rows"][0]["measurementMethod"] == "scale"

    # Reverting all edits writes an empty rows map and returns original values.
    reverted = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={"edits": [{"row_index": 0, "fields": {"measurementMethod": None}}]},
    )
    assert reverted.status_code == 200
    assert reverted.json()["rows"][0]["measurementMethod"] is None
    assert json.loads(storage.artifacts[edits_key][0]) == {"schema_version": "1", "rows": {}}


def test_patch_ets_rejects_over_1000_edits_and_merges_duplicate_row_indices(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    _seed_done_job(stub_api_adapters)
    too_many = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={"edits": [{"row_index": 0, "fields": {"sex": "female"}}] * 1001},
    )
    assert too_many.status_code == 422

    # Duplicate row_index entries apply in order.
    dup = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={
            "edits": [
                {"row_index": 0, "fields": {"sex": "male", "lifeStage": "adult"}},
                {"row_index": 0, "fields": {"sex": "female"}},
            ]
        },
    )
    assert dup.status_code == 200
    assert dup.json()["rows"][0]["sex"] == "female"
    assert dup.json()["rows"][0]["lifeStage"] == "adult"


def test_patch_ets_prevalidates_oversized_value_before_reading_storage(
    client: TestClient,
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    storage, _, _, _ = stub_api_adapters
    _seed_done_job(stub_api_adapters)
    storage.retrieve_error = StorageError("should not touch storage")

    res = client.patch(
        f"/api/jobs/{JOB_ID}/ets",
        json={
            "edits": [
                {
                    "row_index": 0,
                    "fields": {"measurementRemarks": "x" * (MAX_EDIT_VALUE_LENGTH + 1)},
                }
            ]
        },
    )
    assert res.status_code == 422
    assert res.json()["detail"]["code"] == "invalid_ets_edit"


@pytest.mark.anyio
async def test_concurrent_patch_requests_to_different_columns_do_not_lose_updates(
    stub_api_adapters: tuple[StubArtifactStorage, StubJobs, StubParseQueue, list[str]],
) -> None:
    import httpx2
    from conftest import TEST_API_KEY

    _seed_done_job(stub_api_adapters)
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(
        transport=transport,
        base_url="http://testserver",
        headers={"X-API-Key": TEST_API_KEY},
    ) as async_client:
        res_a, res_b = await asyncio.gather(
            async_client.patch(
                f"/api/jobs/{JOB_ID}/ets",
                json={"edits": [{"row_index": 0, "fields": {"sex": "female"}}]},
            ),
            async_client.patch(
                f"/api/jobs/{JOB_ID}/ets",
                json={"edits": [{"row_index": 0, "fields": {"lifeStage": "adult"}}]},
            ),
        )
        assert res_a.status_code == 200
        assert res_b.status_code == 200

        final = await async_client.get(f"/api/jobs/{JOB_ID}/ets")
        assert final.status_code == 200
        assert final.json()["rows"][0]["sex"] == "female"
        assert final.json()["rows"][0]["lifeStage"] == "adult"
