import logging
from pathlib import Path

from pydantic import AnyUrl, Field, PostgresDsn, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from bioparser.docker_secrets import SECRETS_DIR
from bioparser.extract.backend.default.blocks import DEFAULT_BLOCK_CHARS
from bioparser.extract.backend.default.config import DefaultExtractorConfig
from bioparser.logging_config import parse_level

DEFAULT_EXTRACT_TIME_LIMIT_SECONDS = 10 * 60
DEFAULT_EXTRACT_MAX_RETRIES = 3

# Probe port for GET /health.
DEFAULT_LIVENESS_PORT = 8081


class ExtractWorkerSettings(BaseSettings):
    """Environment configuration for the extractor worker.

    One job runs at a time on the queue's consumer event loop.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="BIOPARSER_",
        extra="ignore",
        hide_input_in_errors=True,
        secrets_dir=SECRETS_DIR,
    )

    log_level: int = logging.INFO
    # A URL can hold its password: repr=False and exclude=True hide it. Compose gives the
    # passwords as Docker secrets instead (see bioparser.docker_secrets).
    redis_url: AnyUrl = Field(repr=False, exclude=True)
    redis_password: SecretStr | None = None
    database_url: PostgresDsn = Field(repr=False, exclude=True)
    database_password: SecretStr | None = None
    artifact_storage_path: Path
    extract_queue_name: str = Field(min_length=1)
    redis_timeout_seconds: float = Field(default=5.0, gt=0)
    extract_time_limit_seconds: float = Field(default=DEFAULT_EXTRACT_TIME_LIMIT_SECONDS, gt=0)
    extract_max_retries: int = Field(default=DEFAULT_EXTRACT_MAX_RETRIES, ge=0)
    liveness_port: int = Field(default=DEFAULT_LIVENESS_PORT, ge=1, le=65535)
    # Default-extractor operational knobs. GPU deployments use 8-sample / 5-vote consensus;
    # CPU deployments set BIOPARSER_EXTRACT_SAMPLES=0 for the single-pass greedy fast path.
    extract_samples: int = Field(default=8, ge=0)
    extract_min_votes: int = Field(default=5, ge=1)
    extract_decision_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    extract_block_chars: int = Field(default=DEFAULT_BLOCK_CHARS, ge=1_000)
    extract_max_concurrency: int = Field(default=4, ge=1, le=64)

    @property
    def extract_max_claims(self) -> int:
        """Extract-stage starts allowed, one more than the queue retry count."""
        return self.extract_max_retries + 1

    def default_extractor_config(self) -> DefaultExtractorConfig:
        """Build the default-extractor runtime config from worker settings."""
        return DefaultExtractorConfig(
            samples=self.extract_samples,
            min_votes=self.extract_min_votes,
            decision_threshold=self.extract_decision_threshold,
            block_chars=self.extract_block_chars,
            max_concurrency=self.extract_max_concurrency,
        )

    @model_validator(mode="after")
    def _validate_voting(self) -> "ExtractWorkerSettings":
        if self.extract_samples > 0 and self.extract_min_votes > self.extract_samples:
            raise ValueError(
                f"BIOPARSER_EXTRACT_MIN_VOTES ({self.extract_min_votes}) "
                f"cannot exceed BIOPARSER_EXTRACT_SAMPLES ({self.extract_samples})"
            )
        return self

    @field_validator("log_level", mode="before")
    @classmethod
    def parse_log_level(cls, value: object) -> int:
        return parse_level(value)

    @field_validator("redis_url", mode="before")
    @classmethod
    def empty_redis_url_is_rejected(cls, value: object) -> object:
        if value == "":
            raise ValueError("BIOPARSER_REDIS_URL is set but empty")
        return value

    @field_validator("database_url", mode="before")
    @classmethod
    def empty_database_url_is_rejected(cls, value: object) -> object:
        if value == "":
            raise ValueError("BIOPARSER_DATABASE_URL is set but empty")
        return value
