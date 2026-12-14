"""setup_logging(): one JSON handler on the root logger, level from BIOPARSER_LOG_LEVEL.

Also log_context(), error_fields() and redact_url()."""

import contextlib
import importlib
import io
import itertools
import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import AnyUrl, ValidationError

from bioparser.api import config
from bioparser.api.app import app
from bioparser.logging_config import (
    HANDLER_NAME,
    JsonFormatter,
    error_fields,
    log_context,
    parse_level,
    redact_url,
    setup_logging,
)
from bioparser.services.mineru import MinerUError

# bioparser.api re-exports the FastAPI instance as `app`, which shadows the
# submodule of the same name; import_module returns the module itself.
app_module = importlib.import_module("bioparser.api.app")

LOGGER = logging.getLogger("bioparser.tests")


def _our_handlers() -> list[logging.Handler]:
    return [h for h in logging.getLogger().handlers if h.name == HANDLER_NAME]


def test_repeated_setup_keeps_one_handler_and_applies_the_latest_level(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("INFO")
    setup_logging("DEBUG")

    LOGGER.debug("once")

    assert len(_our_handlers()) == 1
    [line] = capsys.readouterr().err.splitlines()  # a second handler would print it twice
    assert json.loads(line)["msg"] == "once"


@pytest.mark.parametrize(
    ("level", "ours", "third_party"),
    [("DEBUG", logging.DEBUG, logging.WARNING), ("ERROR", logging.ERROR, logging.ERROR)],
)
def test_level_applies_to_bioparser_and_never_lowers_third_party_below_warning(
    level: str, ours: int, third_party: int
) -> None:
    setup_logging(level)

    assert logging.getLogger("bioparser.services.mineru.client").getEffectiveLevel() == ours
    # httpx2 logs full URLs at INFO, httpcore2 header tuples at DEBUG
    for name in ("httpx2", "httpcore2.http11", "openai"):
        assert logging.getLogger(name).getEffectiveLevel() == third_party


def test_a_record_is_one_line_of_json_with_its_extra_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("INFO")

    LOGGER.info("parsed %d pages", 12, extra={"status_code": 200, "latency_ms": 12.5})

    [line] = capsys.readouterr().err.splitlines()
    record = json.loads(line)
    ts = record.pop("timestamp")
    assert record == {
        "level": "INFO",
        "logger": "bioparser.tests",
        "msg": "parsed 12 pages",
        "status_code": 200,
        "latency_ms": 12.5,
    }
    assert datetime.fromisoformat(ts).utcoffset() == timedelta(0)


def test_a_line_break_in_a_message_cannot_forge_a_second_entry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("INFO")
    forged = 'a.pdf\n{"level": "CRITICAL"}\u2028{"level": "CRITICAL"}'

    LOGGER.warning("rejected %s", forged)

    # str.splitlines() also splits on U+2028/U+0085, so this checks those too
    [line] = capsys.readouterr().err.splitlines()
    assert json.loads(line)["msg"] == f"rejected {forged}"


def test_a_traceback_names_every_type_but_quotes_only_our_own_messages(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("INFO")
    # Off the raise line: a traceback prints each frame's source line
    quoted = "canary: quotes what it was sent"

    try:
        try:
            try:
                raise TimeoutError()  # no message: nothing to hide
            except TimeoutError as exc:
                raise ConnectionError(quoted) from exc
        except ConnectionError as exc:
            raise MinerUError("mineru-api unreachable: ConnectionError") from exc
    except MinerUError:
        LOGGER.exception("stage failed")

    [line] = capsys.readouterr().err.splitlines()
    record = json.loads(line)
    rendered = record["exc_info"]
    assert record["exc_type"] == "MinerUError"
    assert rendered.startswith("Traceback (most recent call last):")
    assert "\nTimeoutError\n" in rendered
    assert "\nConnectionError: [message redacted]\n" in rendered
    assert rendered.count("The above exception was the direct cause") == 2
    assert rendered.endswith("MinerUError: mineru-api unreachable: ConnectionError")
    assert "canary" not in rendered


def test_a_traceback_cached_by_another_formatter_is_not_reused() -> None:
    """Another handler (pytest's caplog, Sentry) may format the record first."""
    secret = "canary-secret"
    try:
        raise ValueError(secret)
    except ValueError:
        record = LOGGER.makeRecord(
            LOGGER.name, logging.ERROR, __file__, 0, "failed", (), sys.exc_info()
        )

    logging.Formatter().format(record)  # caches the full traceback in record.exc_text
    assert "canary-secret" in (record.exc_text or "")

    assert "canary-secret" not in JsonFormatter().format(record)


def test_a_bytes_extra_is_rendered_as_its_size_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("INFO")

    LOGGER.info("upload received", extra={"content": b"%PDF-1.4 confidential"})

    err = capsys.readouterr().err
    assert json.loads(err)["content"] == "<21 bytes>"
    assert "confidential" not in err


def test_an_extra_cannot_overwrite_a_core_field(capsys: pytest.CaptureFixture[str]) -> None:
    setup_logging("INFO")

    LOGGER.warning("real", extra={"level": "DEBUG", "logger": "forged"})

    record = json.loads(capsys.readouterr().err)
    assert (record["level"], record["logger"]) == ("WARNING", "bioparser.tests")


def test_uvicorn_records_are_rerouted_through_the_json_handler(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # What uvicorn.config.LOGGING_CONFIG leaves behind: private handlers, propagate=False
    for name in ("uvicorn", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.addHandler(logging.StreamHandler(io.StringIO()))
        uvicorn_logger.propagate = False
        uvicorn_logger.setLevel(logging.INFO)

    setup_logging("WARNING")  # uvicorn keeps its own INFO level
    logging.getLogger("uvicorn.error").info(
        "Uvicorn running", extra={"color_message": "\x1b[1mUvicorn running\x1b[0m"}
    )
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET", "/health?token=hunter2", "1.1", 200
    )

    running, access = map(json.loads, capsys.readouterr().err.splitlines())
    assert (running["logger"], running["msg"]) == ("uvicorn.error", "Uvicorn running")
    assert "color_message" not in running
    access.pop("timestamp")
    assert access == {
        "level": "INFO",
        "logger": "uvicorn.access",
        "client_addr": "127.0.0.1:5000",
        "method": "GET",
        "path": "/health",
        "http_version": "1.1",
        "status_code": 200,
    }
    assert logging.getLogger("uvicorn").handlers == []
    assert logging.getLogger("uvicorn.access").handlers == []


def test_no_access_log_stays_off() -> None:
    # What uvicorn --no-access-log leaves behind: no handlers, propagate=False
    access = logging.getLogger("uvicorn.access")
    access.handlers = []
    access.propagate = False

    setup_logging("INFO")

    # uvicorn's own per-connection check for whether to log access lines
    assert access.hasHandlers() is False


def test_an_access_record_of_another_shape_keeps_its_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("INFO")
    access = logging.getLogger("uvicorn.access")
    access.setLevel(logging.INFO)  # as uvicorn's --log-level sets it

    access.info('%s - "WebSocket %s" %d', "127.0.0.1:5000", "/ws", 101)

    record = json.loads(capsys.readouterr().err)
    assert record["msg"] == '127.0.0.1:5000 - "WebSocket /ws" 101'


def test_log_context_fields_reach_records_from_any_logger(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("INFO")

    with log_context(checksum="ab12"):
        LOGGER.warning("ours")
        logging.getLogger("httpx2").warning("third party")  # a child of root, not of bioparser
        with log_context(job_id="j1"):
            LOGGER.warning("nested")
        LOGGER.warning("explicit wins", extra={"checksum": "override"})
    LOGGER.warning("after")

    ours, third_party, nested, explicit, after = map(
        json.loads, capsys.readouterr().err.splitlines()
    )
    assert ours["checksum"] == third_party["checksum"] == "ab12"
    assert (nested["checksum"], nested["job_id"]) == ("ab12", "j1")
    assert explicit["checksum"] == "override"
    assert "checksum" not in after


def test_error_fields_name_types_never_messages() -> None:
    try:
        try:
            raise ConnectionError("password=hunter2")
        except ConnectionError as inner:
            raise RuntimeError("password=hunter2") from inner
    except RuntimeError as exc:
        fields = error_fields(exc)

    assert fields == {"error": "RuntimeError", "cause": "ConnectionError"}


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://vllm:8000/v1", "http://vllm:8000/v1"),
        ("http://user:hunter2@vllm:8000/v1", "http://***@vllm:8000/v1"),
        ("redis://:hunter2@redis:6379/0", "redis://***@redis:6379/0"),
        ("http://[::1", "***"),  # unparseable: hidden, not echoed
        ("user:hunter2@vllm:8000/v1", "//***@vllm:8000/v1"),
        ("http://vllm:8000/v1?api_key=hunter2#top", "http://vllm:8000/v1"),
    ],
    ids=["no-userinfo", "user-password", "password-only", "malformed", "no-scheme", "query"],
)
def test_redact_url_hides_credentials(url: str, expected: str) -> None:
    assert redact_url(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        #  "pa?ss" came back as "http://user:pa", "pa/ss" unchanged
        ("http://user:pa?ss@vllm:8000/v1", "***"),
        ("http://user:pa/ss@vllm:8000/v1", "***"),
        ("http://user:pa#ss@vllm:8000/v1", "***"),
        ("redis://:pa/ss@redis:6379/0", "***"),
        ("http://user:1234/5678@vllm:8000/v1", "***"),  # parses as host "user", port 1234
        ("http://user:pa%2Fss@vllm:8000/v1", "http://***@vllm:8000/v1"),  # encoded: fine
        ("http://user:p@ss@vllm:8000/v1", "http://***@vllm:8000/v1"),  # "@" alone: fine
        ("http://vllm:8000/v1/a@b", "***"),  # cannot tell from the cases above
    ],
    ids=["query", "path", "fragment", "redis", "numeric", "encoded", "at-sign", "at-in-path"],
)
def test_redact_url_fails_closed_on_an_unencoded_delimiter_in_the_password(
    url: str, expected: str
) -> None:
    assert redact_url(url) == expected


def test_redact_url_returns_no_part_of_any_password() -> None:
    """Every password of 1 to 4 characters over a hostile alphabet: only the safe forms.

    Each is wrapped in "Z", which no template holds, so the output is either the
    URL redacted as intended or "***", and never holds a "Z".
    """
    alphabet = "a1/?#@:%[]"
    templates = {
        "http://user:Z{}Z@vllm:8000/v1": "http://***@vllm:8000/v1",
        "redis://:Z{}Z@redis:6379/0": "redis://***@redis:6379/0",
        "user:Z{}Z@vllm:8000/v1?k=v": "//***@vllm:8000/v1",
    }
    for length in range(1, 5):
        for chars in itertools.product(alphabet, repeat=length):
            password = "".join(chars)
            for template, redacted in templates.items():
                assert redact_url(template.format(password)) in {redacted, "***"}, password


def test_the_handler_follows_sys_stderr_after_it_is_replaced() -> None:
    setup_logging("INFO")  # sys.stderr is pytest's capture stream at this point

    with contextlib.redirect_stderr(io.StringIO()) as replaced:
        LOGGER.warning("after the swap")

    assert json.loads(replaced.getvalue())["msg"] == "after the swap"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, logging.INFO),
        ("debug", logging.DEBUG),
        ("Warning", logging.WARNING),
        #  these failed validation, which stops the server at import
        ("warn", logging.WARNING),
        ("WARN", logging.WARNING),
        ("30", logging.WARNING),
        ("fatal", logging.CRITICAL),
        (" info ", logging.INFO),
        ("25", 25),  # between INFO and WARNING: logging takes any positive level
    ],
    ids=["unset", "lower", "mixed", "warn", "WARN", "number", "fatal", "spaces", "custom"],
)
def test_log_level_comes_from_bioparser_log_level(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw: str | None, expected: int
) -> None:
    monkeypatch.chdir(tmp_path)  # no developer .env: ApiSettings reads ./.env
    if raw is None:
        monkeypatch.delenv("BIOPARSER_LOG_LEVEL", raising=False)
    else:
        monkeypatch.setenv("BIOPARSER_LOG_LEVEL", raw)

    assert config.ApiSettings().log_level == expected  # type: ignore[call-arg]


@pytest.mark.parametrize("raw", ["verbose", "NOTSET", "0", "-10", "1.5", ""])
def test_an_unknown_log_level_fails_at_startup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BIOPARSER_LOG_LEVEL", raw)

    with pytest.raises(ValidationError, match="log_level") as failure:
        config.ApiSettings()  # type: ignore[call-arg]

    assert "expected a logging level name" in str(failure.value)  # says what would work


@pytest.mark.parametrize(
    ("level", "expected"),
    [(logging.ERROR, logging.ERROR), (5, 5), ("Critical", logging.CRITICAL), ("10", 10)],
)
def test_parse_level_takes_names_and_numbers(level: int | str, expected: int) -> None:
    assert parse_level(level) == expected


@pytest.mark.parametrize(
    "level", [True, 0, -1, None, 2.0, "NOTSET", "verbose", "\u0663\u0660"]
)  # the last: "30" in Arabic-Indic digits, which int() would take
def test_parse_level_refuses_without_echoing_the_value(level: object) -> None:
    with pytest.raises(ValueError, match="expected a logging level name") as failure:
        parse_level(level)

    assert str(level) not in str(failure.value)


def test_a_bad_level_leaves_logging_as_it_was() -> None:
    setup_logging("INFO")

    with pytest.raises(ValueError):
        setup_logging("verbose")

    assert logging.getLogger("bioparser").level == logging.INFO
    assert len(_our_handlers()) == 1


def test_an_invalid_setting_at_startup_is_logged_as_one_json_record(tmp_path: Path) -> None:
    """Importing api modules does not require production env vars; startup fails fast with one JSON record."""
    env = os.environ | {
        "BIOPARSER_LOG_LEVEL": "verbose",
        "BIOPARSER_REDIS_URL": "redis://:canary-redis-pass@redis:99999/0",
    }
    # Clean import succeeds even with missing/invalid settings.
    import_result = subprocess.run(
        [sys.executable, "-c", "import bioparser.api.uploads, bioparser.api.app"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert import_result.returncode == 0, import_result.stderr

    # Entering lifespan validates settings, logs one redacted CRITICAL JSON record, and fails fast.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from fastapi.testclient import TestClient; from bioparser.api.app import app\n"
                "with TestClient(app): pass"
            ),
        ],
        cwd=tmp_path,  # no developer .env
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0  # still fails fast
    record = json.loads(result.stderr.splitlines()[0])
    assert (record["level"], record["msg"]) == ("CRITICAL", "invalid configuration")
    assert record["invalid_settings"] == [
        {"setting": "log_level", "type": "value_error"},
        {"setting": "redis_url", "type": "url_parsing"},
    ]
    assert "canary-redis-pass" not in result.stderr  # the traceback after it neither


def test_lifespan_sets_up_logging_once_across_restarts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BIOPARSER_LOG_LEVEL", "DEBUG")

    monkeypatch.setattr(
        config,
        "get_api_settings",
        lambda: config.ApiSettings(
            redis_url=AnyUrl("redis://localhost:6379/15"),
            database_url="postgresql://bioparser@127.0.0.1:1/bioparser",  # type: ignore[arg-type]
            artifact_storage_path=str(tmp_path / "artifacts"),
            parse_queue_name="parse_test",
        ),
    )

    # The lifespan overwrites these; registering them lets monkeypatch restore them.
    for name in ("parse_queue", "artifact_storage"):
        monkeypatch.setattr(app.state, name, None, raising=False)

    for _ in range(2):  # every TestClient context runs the lifespan again
        with TestClient(app):
            pass

    assert len(_our_handlers()) == 1
    assert logging.getLogger("bioparser").level == logging.DEBUG


def test_importing_the_app_sets_up_logging() -> None:
    """uvicorn's CLI imports the app before its first line, so that line is JSON too."""
    code = "import logging, bioparser.api.app; print([h.name for h in logging.root.handlers])"
    result = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    assert HANDLER_NAME in result.stdout
