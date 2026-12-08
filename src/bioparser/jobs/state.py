from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal, Self

from pydantic import (
    UUID4,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from bioparser.artifact_paths import ArtifactPath
from bioparser.extractor_names import STORED_EXTRACTOR_NAMES
from bioparser.hashing import Sha256Hex
from bioparser.parser_names import STORED_PARSER_NAMES


class JobStateError(RuntimeError):
    """A pipeline rule rejected a job read or write."""


class JobNotFoundError(JobStateError):
    """No state exists for the given job ID."""


class CorruptJobStateError(JobStateError):
    """Stored state could not be parsed into a valid JobState."""


# One linear pipeline. The parse worker owns queued -> parsing -> parsed.
# The extract worker owns parsed -> extracting -> done. `failed` records the
# status it replaced in `failed_stage`. `parsed` can fail when the extract queue
# gives up. A delivery that is skipped does not mark it failed, so a later
# wake-up can still claim it. A curator can cancel a job that has not finished.
# `cancelled` records the status it replaced in `cancelled_stage`.
JobStatus = Literal["queued", "parsing", "parsed", "extracting", "done", "failed", "cancelled"]
FailedStage = Literal["queued", "parsing", "parsed", "extracting"]
CancelledStage = FailedStage
# The statuses a job may be cancelled from: every status that is not final.
CANCELLABLE_STATUSES: tuple[JobStatus, ...] = ("queued", "parsing", "parsed", "extracting")
# The service a job is waiting for while its stage cannot claim it: MinerU for the
# parser, vLLM for the extractor. A stage sets it only for a status it owns.
WaitingService = Literal["parser", "extractor"]
WAITING_STATUSES: Mapping[WaitingService, frozenset[JobStatus]] = MappingProxyType(
    {
        "parser": frozenset({"queued", "parsing"}),
        "extractor": frozenset({"parsed", "extracting"}),
    }
)

# Every legal status change, keyed by the stored status. A store must refuse any write
# whose status is not listed for the stored one, so a stale or duplicate writer cannot
# undo or rewrite progress. Self-loops let a retried attempt report its own status again.
# `done`, `failed` and `cancelled` are final: nothing may follow them. This mirrors the
# state diagram in docs/architecture.md.
ALLOWED_TRANSITIONS: Mapping[JobStatus, frozenset[JobStatus]] = MappingProxyType(
    {
        "queued": frozenset({"parsing", "failed", "cancelled"}),
        "parsing": frozenset({"parsing", "parsed", "failed", "cancelled"}),
        "parsed": frozenset({"extracting", "failed", "cancelled"}),
        "extracting": frozenset({"extracting", "done", "failed", "cancelled"}),
        "done": frozenset(),
        "failed": frozenset(),
        "cancelled": frozenset(),
    }
)
SafeErrorCode = Literal[
    "invalid_pdf",
    "parse_failed",
    "extraction_failed",
    "timeout",
    "deferral_expired",
    "retries_exhausted",
    "internal_error",
]

# The statuses a job may have once each stage time is set.
_STAGE_TIME_STATUSES: Mapping[str, frozenset[JobStatus]] = MappingProxyType(
    {
        "parsing_started_at": frozenset(
            {"parsing", "parsed", "extracting", "done", "failed", "cancelled"}
        ),
        "parsed_at": frozenset({"parsed", "extracting", "done", "failed", "cancelled"}),
        "extracting_started_at": frozenset({"extracting", "done", "failed", "cancelled"}),
        "finished_at": frozenset({"done", "failed", "cancelled"}),
    }
)

# Schema version for the JobState contract. Bump the version up when the shape of JobState
# changes in a way that is not backward compatible, so a stored record from
# an older version is recognized as such rather than silently misread.
JOB_STATE_SCHEMA_VERSION: Literal[2] = 2


class SafeError(BaseModel):
    """A short, non-sensitive description of why a job failed."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    code: SafeErrorCode


class JobState(BaseModel):
    """Typed, versioned state for a single parse/extract job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[2] = JOB_STATE_SCHEMA_VERSION
    job_id: UUID4
    status: JobStatus
    parser: str = Field(min_length=1)
    extractor: str = Field(min_length=1)
    document_checksum: Sha256Hex
    parse_result_ref: ArtifactPath | None = None
    extract_result_ref: ArtifactPath | None = None
    error_code: SafeErrorCode | None = None
    # The status this job had when it was marked failed. Empty for every other status.
    failed_stage: FailedStage | None = None
    # The status this job had when it was cancelled. Empty for every other status.
    cancelled_stage: CancelledStage | None = None
    # Set when the stage's service could not take the job and the job was deferred.
    # Both are empty again once the job is claimed, retried, failed, or cancelled.
    # `waiting_since` is the first deferral of this wait.
    waiting_for: WaitingService | None = None
    waiting_since: AwareDatetime | None = None
    parsing_claims: int = Field(default=0, ge=0)
    extracting_claims: int = Field(default=0, ge=0)
    created_at: AwareDatetime
    # When each stage started and ended. A claim overwrites its stage's start time, so a
    # retried stage keeps the start of its latest attempt: for a stage that ended, the
    # attempt that succeeded. `finished_at` is when the job became done, failed or
    # cancelled. All are empty on jobs created before they were recorded.
    parsing_started_at: AwareDatetime | None = None
    parsed_at: AwareDatetime | None = None
    extracting_started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None

    def claims(self, status: JobStatus) -> int:
        """How many times this stage has been claimed. Other statuses are not claims."""
        if status == "parsing":
            return self.parsing_claims
        if status == "extracting":
            return self.extracting_claims
        return 0

    def with_changes(self, **changes: object) -> Self:
        """Return a new, validated JobState with the given fields changed.
        Use instead of model_copy(update=...), which skips validation
        entirely and can silently produce a JobState that violates
        _fields_match_status.
        """
        return self.model_validate(self.model_dump() | changes)

    @field_validator("parser")
    @classmethod
    def known_parser(cls, value: str) -> str:
        if value not in STORED_PARSER_NAMES:
            raise ValueError(f"must be one of: {', '.join(STORED_PARSER_NAMES)}")
        return value

    @field_validator("extractor")
    @classmethod
    def known_extractor(cls, value: str) -> str:
        if value not in STORED_EXTRACTOR_NAMES:
            raise ValueError(f"must be one of: {', '.join(STORED_EXTRACTOR_NAMES)}")
        return value

    @model_validator(mode="after")
    def _waiting_matches_status(self) -> Self:
        if (self.waiting_for is None) != (self.waiting_since is None):
            raise ValueError(
                "waiting_for and waiting_since must be set together, "
                f"got waiting_for={self.waiting_for!r}, waiting_since={self.waiting_since!r}"
            )
        if self.waiting_for is not None and self.status not in WAITING_STATUSES[self.waiting_for]:
            raise ValueError(f"status={self.status!r} cannot be waiting for the {self.waiting_for}")
        return self

    @model_validator(mode="after")
    def _stage_times_match_status(self) -> Self:
        # The same rules as the jobs table's checks: a time is never set before the status
        # that writes it. A missing time is allowed, for jobs older than these fields.
        reached = _STAGE_TIME_STATUSES
        for name in ("parsing_started_at", "parsed_at", "extracting_started_at", "finished_at"):
            if getattr(self, name) is not None and self.status not in reached[name]:
                raise ValueError(f"status={self.status!r} cannot have {name} set")
        return self

    @model_validator(mode="after")
    def _fields_match_status(self) -> Self:
        has_parse = self.parse_result_ref is not None
        has_extract = self.extract_result_ref is not None
        has_error = self.error_code is not None
        failed = self.failed_stage
        cancelled = self.cancelled_stage
        # The parser artifact is stored when the job becomes `parsed`, and failing or
        # cancelling does not clear it. So a failed or cancelled job kept that artifact
        # exactly when it stopped at `parsed` or `extracting`. The extraction artifact is
        # only recorded on `done`.
        if self.status == "failed":
            ok = (
                has_error
                and not has_extract
                and failed is not None
                and cancelled is None
                and has_parse is _kept_parse(failed)
            )
            required = (
                "an error, no extract_result_ref, no cancelled_stage, and a failed_stage "
                "that matches whether the parser artifact was stored"
            )
        elif self.status == "cancelled":
            ok = (
                not has_error
                and not has_extract
                and failed is None
                and cancelled is not None
                and has_parse is _kept_parse(cancelled)
            )
            required = (
                "no error, no extract_result_ref, no failed_stage, and a cancelled_stage "
                "that matches whether the parser artifact was stored"
            )
        elif failed is not None or cancelled is not None:
            ok = False
            required = "no failed_stage and no cancelled_stage"
        elif self.status in ("parsed", "extracting"):
            ok = has_parse and not has_extract and not has_error
            required = "a parse_result_ref, no extract_result_ref, and no error"
        elif self.status == "done":
            ok = has_parse and has_extract and not has_error
            required = "both artifact refs and no error"
        else:
            ok = not has_parse and not has_extract and not has_error
            required = "no artifact refs and no error"
        if ok:
            return self
        raise ValueError(
            f"status={self.status!r} requires {required}, "
            f"got parse_result_ref={self.parse_result_ref!r}, "
            f"extract_result_ref={self.extract_result_ref!r}, error_code={self.error_code!r}, "
            f"failed_stage={self.failed_stage!r}, cancelled_stage={self.cancelled_stage!r}"
        )


def _kept_parse(stage: FailedStage) -> bool:
    """True when a job that stopped at `stage` has its parser artifact."""
    return stage in ("parsed", "extracting")
