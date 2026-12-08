from datetime import UTC, datetime
from typing import get_args

import pytest
from pydantic import ValidationError

from bioparser.jobs import JOB_STATE_SCHEMA_VERSION, JobState, SafeError
from bioparser.jobs.state import ALLOWED_TRANSITIONS, CANCELLABLE_STATUSES, JobStatus

CHECKSUM = "ab" * 32
RESULT_REF = "7c2e1d3b-8e55-4f2b-ad4c-3a9f6b1e7d22"
EXTRACT_REF = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
CREATED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def _queued(**overrides: object) -> JobState:
    fields: dict[str, object] = {
        "job_id": "3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34",
        "status": "queued",
        "parser": "mineru",
        "extractor": "default",
        "document_checksum": CHECKSUM,
        "created_at": CREATED_AT,
    }
    fields.update(overrides)
    return JobState.model_validate(fields)


# --- round trips -------------------------------------------------------


def test_claim_counts_default_to_zero() -> None:
    state = _queued()
    assert state.parsing_claims == 0
    assert state.extracting_claims == 0
    assert state.claims("parsing") == 0
    assert state.claims("extracting") == 0


def test_a_negative_claim_count_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _queued(parsing_claims=-1)
    with pytest.raises(ValidationError):
        _queued(extracting_claims=-1)


def test_created_at_must_include_a_timezone() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        _queued(created_at=datetime(2026, 1, 1))


def test_every_status_has_a_transition_row() -> None:
    """The Redis transition test only walks this table, so a missing status would never run."""
    assert set(ALLOWED_TRANSITIONS) == set(get_args(JobStatus))


def test_queued_job_round_trips_through_json() -> None:
    state = _queued()
    restored = JobState.model_validate_json(state.model_dump_json())
    assert restored == state
    assert restored.schema_version == JOB_STATE_SCHEMA_VERSION


def test_running_job_round_trips_through_json() -> None:
    state = _queued(status="parsing")
    restored = JobState.model_validate_json(state.model_dump_json())
    assert restored == state


def test_succeeded_job_round_trips_through_json() -> None:
    state = _queued(status="parsed", parse_result_ref=RESULT_REF)
    restored = JobState.model_validate_json(state.model_dump_json())
    assert restored == state
    assert restored.parse_result_ref == RESULT_REF


def test_extracting_requires_parse_result_and_rejects_error() -> None:
    state = _queued(status="extracting", parse_result_ref=RESULT_REF)
    assert JobState.model_validate_json(state.model_dump_json()) == state
    with pytest.raises(ValidationError):
        _queued(status="extracting")
    with pytest.raises(ValidationError):
        _queued(
            status="extracting",
            parse_result_ref=RESULT_REF,
            error_code="extraction_failed",
        )


def test_done_requires_both_artifact_refs() -> None:
    state = _queued(status="done", parse_result_ref=RESULT_REF, extract_result_ref=EXTRACT_REF)
    assert JobState.model_validate_json(state.model_dump_json()) == state
    with pytest.raises(ValidationError):
        _queued(status="done", parse_result_ref=RESULT_REF)
    with pytest.raises(ValidationError):
        _queued(status="done", extract_result_ref=EXTRACT_REF)
    with pytest.raises(ValidationError):
        _queued(
            status="done",
            parse_result_ref=RESULT_REF,
            extract_result_ref=EXTRACT_REF,
            error_code="extraction_failed",
        )


def test_failed_job_round_trips_through_json() -> None:
    state = _queued(status="failed", error_code="parse_failed", failed_stage="parsing")
    restored = JobState.model_validate_json(state.model_dump_json())
    assert restored == state
    assert restored.error_code == "parse_failed"
    assert restored.failed_stage == "parsing"


# --- status/field invariants --------------------------------------------


def test_succeeded_job_requires_parse_result() -> None:
    with pytest.raises(ValidationError):
        _queued(status="parsed")


def test_succeeded_job_rejects_error() -> None:
    with pytest.raises(ValidationError):
        _queued(
            status="parsed",
            parse_result_ref=RESULT_REF,
            error_code="parse_failed",
        )


def test_failed_job_requires_error() -> None:
    with pytest.raises(ValidationError):
        _queued(status="failed")


def test_failed_job_may_keep_the_parser_artifact() -> None:
    state = _queued(
        status="failed",
        parse_result_ref=RESULT_REF,
        error_code="extraction_failed",
        failed_stage="extracting",
    )
    assert state.parse_result_ref == RESULT_REF
    assert state.extract_result_ref is None
    assert state.failed_stage == "extracting"


def test_failed_job_rejects_extraction_result() -> None:
    with pytest.raises(ValidationError):
        _queued(
            status="failed",
            parse_result_ref=RESULT_REF,
            extract_result_ref=EXTRACT_REF,
            error_code="extraction_failed",
            failed_stage="extracting",
        )


def test_failed_stage_must_match_the_parser_artifact() -> None:
    with pytest.raises(ValidationError):
        _queued(
            status="failed",
            error_code="parse_failed",
            failed_stage="parsing",
            parse_result_ref=RESULT_REF,
        )
    with pytest.raises(ValidationError):
        _queued(status="failed", error_code="extraction_failed", failed_stage="parsed")
    with pytest.raises(ValidationError):
        _queued(status="queued", failed_stage="queued")


def test_every_unfinished_status_can_be_cancelled_and_nothing_follows_a_cancel() -> None:
    unfinished = {"queued", "parsing", "parsed", "extracting"}
    assert set(CANCELLABLE_STATUSES) == unfinished
    for status, targets in ALLOWED_TRANSITIONS.items():
        assert ("cancelled" in targets) is (status in unfinished)
    assert ALLOWED_TRANSITIONS["cancelled"] == frozenset()


@pytest.mark.parametrize(
    ("stage", "parse_result_ref"),
    [("queued", None), ("parsing", None), ("parsed", RESULT_REF), ("extracting", RESULT_REF)],
)
def test_a_cancelled_job_keeps_the_parser_artifact_of_its_stage(
    stage: str, parse_result_ref: str | None
) -> None:
    state = _queued(status="cancelled", cancelled_stage=stage, parse_result_ref=parse_result_ref)
    assert JobState.model_validate_json(state.model_dump_json()) == state


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"cancelled_stage": "parsing", "parse_result_ref": RESULT_REF},
        {"cancelled_stage": "parsed"},
        {"cancelled_stage": "queued", "error_code": "internal_error"},
        {
            "cancelled_stage": "parsed",
            "parse_result_ref": RESULT_REF,
            "extract_result_ref": EXTRACT_REF,
        },
        {"cancelled_stage": "queued", "failed_stage": "queued"},
    ],
    ids=[
        "no-stage",
        "parse-ref-before-parsed",
        "no-parse-ref-after-parsed",
        "error",
        "extraction",
        "failed-stage",
    ],
)
def test_a_cancelled_job_must_match_its_stage(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _queued(status="cancelled", **fields)


@pytest.mark.parametrize("status", ["queued", "failed"])
def test_only_a_cancelled_job_has_a_cancelled_stage(status: str) -> None:
    fields: dict[str, object] = {"cancelled_stage": "queued"}
    if status == "failed":
        fields |= {"error_code": "internal_error", "failed_stage": "queued"}
    with pytest.raises(ValidationError):
        _queued(status=status, **fields)


def test_a_cancelled_job_cannot_be_waiting() -> None:
    with pytest.raises(ValidationError, match="cannot be waiting"):
        _queued(
            status="cancelled",
            cancelled_stage="queued",
            waiting_for="parser",
            waiting_since=datetime(2026, 11, 21, 8, 49, tzinfo=UTC),
        )


WAITING_SINCE = datetime(2026, 11, 21, 8, 49, tzinfo=UTC)
_FIELDS_FOR: dict[str, dict[str, object]] = {
    "queued": {},
    "parsing": {},
    "parsed": {"parse_result_ref": RESULT_REF},
    "extracting": {"parse_result_ref": RESULT_REF},
}


@pytest.mark.parametrize(
    ("status", "waiting_for"),
    [
        ("queued", "parser"),
        ("parsing", "parser"),
        ("parsed", "extractor"),
        ("extracting", "extractor"),
    ],
)
def test_a_stage_status_can_wait_for_its_own_service(status: str, waiting_for: str) -> None:
    state = _queued(
        status=status,
        waiting_for=waiting_for,
        waiting_since=WAITING_SINCE,
        **_FIELDS_FOR[status],
    )
    assert JobState.model_validate_json(state.model_dump_json()) == state


def test_a_job_waits_for_nothing_by_default() -> None:
    state = _queued()
    assert state.waiting_for is None
    assert state.waiting_since is None


@pytest.mark.parametrize(
    ("status", "waiting_for"),
    [("queued", "extractor"), ("parsed", "parser"), ("extracting", "parser")],
)
def test_a_job_cannot_wait_for_the_other_stage(status: str, waiting_for: str) -> None:
    with pytest.raises(ValidationError, match="cannot be waiting"):
        _queued(
            status=status,
            waiting_for=waiting_for,
            waiting_since=WAITING_SINCE,
            **_FIELDS_FOR[status],
        )


def test_a_finished_job_cannot_be_waiting() -> None:
    with pytest.raises(ValidationError, match="cannot be waiting"):
        _queued(
            status="failed",
            error_code="deferral_expired",
            failed_stage="queued",
            waiting_for="parser",
            waiting_since=WAITING_SINCE,
        )


def test_the_wait_and_its_start_are_set_together() -> None:
    with pytest.raises(ValidationError, match="set together"):
        _queued(waiting_for="parser")
    with pytest.raises(ValidationError, match="set together"):
        _queued(waiting_since=WAITING_SINCE)


def test_waiting_since_must_carry_a_time_zone() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        _queued(waiting_for="parser", waiting_since=datetime(2026, 11, 21, 8, 49))


@pytest.mark.parametrize("status", ["queued", "parsing"])
def test_non_terminal_job_rejects_parse_result(status: str) -> None:
    with pytest.raises(ValidationError):
        _queued(status=status, parse_result_ref=RESULT_REF)


@pytest.mark.parametrize("status", ["queued", "parsing"])
def test_non_terminal_job_rejects_error(status: str) -> None:
    with pytest.raises(ValidationError):
        _queued(status=status, error_code="parse_failed")


def test_with_changes_returns_new_validated_instance() -> None:
    state = _queued()
    running = state.with_changes(status="parsing")
    assert running.status == "parsing"
    assert running is not state
    assert state.status == "queued"  # original is untouched (frozen)


def test_with_changes_rejects_invalid_combination() -> None:
    state = _queued()
    # queued -> parsed with no parse_result_ref should be rejected,
    # same as constructing it directly would be.
    with pytest.raises(ValidationError):
        state.with_changes(status="parsed")


# --- Immutability and schema version --------------------------------------


def test_job_state_is_frozen() -> None:
    state = _queued()
    with pytest.raises(ValidationError):
        state.status = "parsing"


def test_job_state_rejects_unknown_schema_version() -> None:
    with pytest.raises(ValidationError):
        _queued(schema_version=1)


# --- Jobstate fields --------------------------------------------------------


def test_job_state_requires_an_extractor_name() -> None:
    raw = _queued().model_dump()
    del raw["extractor"]
    with pytest.raises(ValidationError):
        JobState.model_validate(raw)


def test_job_state_rejects_an_unknown_extractor() -> None:
    with pytest.raises(ValidationError, match="extractor"):
        _queued(extractor="other")


def test_job_state_loads_retired_mendel_extractor() -> None:
    state = _queued(
        extractor="mendel",
        status="done",
        parse_result_ref=RESULT_REF,
        extract_result_ref=EXTRACT_REF,
    )
    assert state.extractor == "mendel"


def test_job_state_rejects_unknown_field() -> None:
    with pytest.raises(ValidationError):
        _queued(unexpected_field="surprise")


def test_safe_error_rejects_unknown_field() -> None:
    with pytest.raises(ValidationError):
        SafeError.model_validate({"code": "parse_failed", "extra": "surprise"})


def test_job_id_must_be_uuid4() -> None:
    with pytest.raises(ValidationError):
        _queued(job_id="not-a-uuid")
    with pytest.raises(ValidationError):
        _queued(job_id="3f2b8c1e-9a4d-5f6b-8c2e-1d5a7b9c0e34")


def test_artifact_refs_accept_artifact_paths() -> None:
    state = _queued(
        status="parsed",
        parse_result_ref="artifacts/doc-1/parsed.json",
    )
    assert state.document_checksum == CHECKSUM
    assert state.parse_result_ref == "artifacts/doc-1/parsed.json"


@pytest.mark.parametrize("checksum", ["", "abc", "A" * 64, "g" * 64, "ab" * 32 + " "])
def test_malformed_document_checksum_is_rejected(checksum: str) -> None:
    with pytest.raises(ValidationError):
        _queued(document_checksum=checksum)


@pytest.mark.parametrize("path", ["", "/abs", "a//b", "a/../b", "has space"])
def test_malformed_parse_result_ref_is_rejected(path: str) -> None:
    with pytest.raises(ValidationError):
        _queued(status="parsed", parse_result_ref=path)


@pytest.mark.parametrize("path", ["", "/abs", "a//b", "a/../b", "has space"])
def test_malformed_extract_result_ref_is_rejected(path: str) -> None:
    with pytest.raises(ValidationError):
        _queued(
            status="done",
            parse_result_ref=RESULT_REF,
            extract_result_ref=path,
        )


def test_stored_uuid_refs_stay_readable() -> None:
    """Records written before the type change hold UUID strings. They must still load."""
    raw = _queued(status="parsed", parse_result_ref=RESULT_REF).model_dump_json()
    restored = JobState.model_validate_json(raw)
    assert restored.document_checksum == CHECKSUM
    assert restored.parse_result_ref == RESULT_REF


def test_parser_name_is_stored_as_given() -> None:
    assert _queued(parser="mineru").parser == "mineru"


def test_job_state_loads_retired_default_parser() -> None:
    state = _queued(
        parser="default",
        status="done",
        parse_result_ref=RESULT_REF,
        extract_result_ref=EXTRACT_REF,
    )
    assert state.parser == "default"


def test_unknown_parser_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _queued(parser="missing")


# --- stage times -------------------------------------------------------


def test_stage_times_default_to_empty() -> None:
    state = _queued()
    assert state.parsing_started_at is None
    assert state.parsed_at is None
    assert state.extracting_started_at is None
    assert state.finished_at is None


@pytest.mark.parametrize(
    ("status", "fields", "time"),
    [
        ("queued", {}, "parsing_started_at"),
        ("parsing", {}, "parsed_at"),
        ("parsed", {"parse_result_ref": RESULT_REF}, "extracting_started_at"),
        ("extracting", {"parse_result_ref": RESULT_REF}, "finished_at"),
    ],
)
def test_a_stage_time_before_its_status_is_rejected(
    status: str, fields: dict[str, object], time: str
) -> None:
    with pytest.raises(ValidationError, match=f"cannot have {time} set"):
        _queued(status=status, **fields, **{time: CREATED_AT})


def test_a_done_job_round_trips_its_stage_times() -> None:
    state = _queued(
        status="done",
        parse_result_ref=RESULT_REF,
        extract_result_ref=EXTRACT_REF,
        parsing_started_at=CREATED_AT,
        parsed_at=CREATED_AT,
        extracting_started_at=CREATED_AT,
        finished_at=CREATED_AT,
    )
    assert JobState.model_validate_json(state.model_dump_json()) == state


def test_a_job_older_than_the_stage_times_is_still_valid() -> None:
    """Jobs created before the times were recorded are done with none of them set."""
    state = _queued(status="done", parse_result_ref=RESULT_REF, extract_result_ref=EXTRACT_REF)
    assert state.finished_at is None
