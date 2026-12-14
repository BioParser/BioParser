"""Migration coverage. The upgrade test needs BIOPARSER_TEST_DATABASE_URL."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from bioparser.db.engine import sync_database_url
from bioparser.db.migrate import alembic_config, main

# nullable, data type, maximum length
_COLUMNS = {
    "job_id": ("NO", "uuid", None),
    "schema_version": ("NO", "integer", None),
    "status": ("NO", "text", None),
    "parser": ("NO", "text", None),
    "extractor": ("NO", "text", None),
    "document_checksum": ("NO", "character varying", 64),
    "parse_result_ref": ("YES", "character varying", 512),
    "extract_result_ref": ("YES", "character varying", 512),
    "error_code": ("YES", "text", None),
    "failed_stage": ("YES", "text", None),
    "waiting_for": ("YES", "text", None),
    "waiting_since": ("YES", "timestamp with time zone", None),
    "cancelled_stage": ("YES", "text", None),
    "parsing_claims": ("NO", "integer", None),
    "extracting_claims": ("NO", "integer", None),
    "parsing_started_at": ("YES", "timestamp with time zone", None),
    "parsed_at": ("YES", "timestamp with time zone", None),
    "extracting_started_at": ("YES", "timestamp with time zone", None),
    "finished_at": ("YES", "timestamp with time zone", None),
    "created_at": ("NO", "timestamp with time zone", None),
    "updated_at": ("NO", "timestamp with time zone", None),
    "deleted_at": ("YES", "timestamp with time zone", None),
}
_CHECKS = {
    "jobs_status_check",
    "jobs_parse_result_ref_check",
    "jobs_extract_result_ref_check",
    "jobs_parsing_claims_check",
    "jobs_extracting_claims_check",
    "jobs_deleted_at_check",
    "jobs_failed_stage_check",
    "jobs_waiting_check",
    "jobs_cancelled_stage_check",
    "jobs_parsing_started_at_check",
    "jobs_parsed_at_check",
    "jobs_extracting_started_at_check",
    "jobs_finished_at_check",
}
_DOCUMENTS_COLUMNS = {
    "checksum": ("NO", "character varying", 64),
    "display_name": ("YES", "text", None),
    "title": ("YES", "text", None),
    "size_bytes": ("NO", "bigint", None),
    "created_at": ("NO", "timestamp with time zone", None),
}
_DOCUMENTS_CHECKS = {
    "documents_checksum_hex_check",
    "documents_size_bytes_check",
}


def test_migrations_have_one_head() -> None:
    scripts = ScriptDirectory.from_config(alembic_config("postgresql://localhost/bioparser"))
    assert len(scripts.get_heads()) == 1


def test_sync_url_selects_psycopg() -> None:
    url = "postgresql://bioparser:s3cret@postgres:5432/bioparser"
    assert sync_database_url(url) == "postgresql+psycopg://bioparser:s3cret@postgres:5432/bioparser"


def test_sync_url_keeps_an_existing_driver() -> None:
    url = "postgresql+psycopg://bioparser@postgres/bioparser"
    assert sync_database_url(url) == url


def test_sync_url_rejects_another_scheme() -> None:
    with pytest.raises(ValueError, match="postgresql"):
        sync_database_url("redis://localhost/0")


def test_main_requires_a_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BIOPARSER_DATABASE_URL", raising=False)
    with pytest.raises(SystemExit, match="BIOPARSER_DATABASE_URL is required"):
        main()


def test_main_reports_success(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(
        "BIOPARSER_DATABASE_URL", "postgresql://bioparser:super-secret@postgres/bioparser"
    )
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "app-secret")
    monkeypatch.setattr("bioparser.db.migrate.bootstrap", lambda url, password: None)
    monkeypatch.setattr("bioparser.db.migrate.upgrade", lambda url: None)
    main()
    assert capsys.readouterr().out.strip() == "migrated to head"


def test_main_hides_the_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bioparser.db.migrate.bootstrap", lambda url, password: None)
    monkeypatch.setenv(
        "BIOPARSER_DATABASE_URL", "postgresql://bioparser:s3cret@postgres:5432/bioparser"
    )
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "app-secret")

    def fail(url: str) -> None:
        raise RuntimeError(f"could not connect to {url}")

    monkeypatch.setattr("bioparser.db.migrate.upgrade", fail)
    with pytest.raises(SystemExit, match="database migration failed") as raised:
        main()
    assert "s3cret" not in str(raised.value)


def test_main_requires_an_app_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "BIOPARSER_DATABASE_URL", "postgresql://bioparser:super-secret@postgres/bioparser"
    )
    monkeypatch.delenv("POSTGRES_APP_PASSWORD", raising=False)
    monkeypatch.setattr(
        "bioparser.db.migrate.bootstrap", lambda url, password: pytest.fail("bootstrapped")
    )
    monkeypatch.setattr("bioparser.db.migrate.upgrade", lambda url: pytest.fail("upgraded"))
    with pytest.raises(SystemExit, match="POSTGRES_APP_PASSWORD is required"):
        main()


def test_main_reads_both_passwords_from_docker_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The Compose way: the URL holds no password, and each password is a Docker secret."""
    (tmp_path / "bioparser_database_password").write_text("login-secret\n", encoding="utf-8")
    (tmp_path / "postgres_app_password").write_text("app-secret\n", encoding="utf-8")
    monkeypatch.setattr("bioparser.db.migrate.SECRETS_DIR", tmp_path)
    monkeypatch.setenv("BIOPARSER_DATABASE_URL", "postgresql://bioparser@postgres:5432/bioparser")
    monkeypatch.delenv("BIOPARSER_DATABASE_PASSWORD", raising=False)
    monkeypatch.delenv("POSTGRES_APP_PASSWORD", raising=False)
    calls: list[tuple[str | None, str]] = []
    monkeypatch.setattr("bioparser.db.migrate.upgrade", lambda url: None)
    monkeypatch.setattr(
        "bioparser.db.migrate.bootstrap",
        lambda url, password: calls.append((make_url(url).password, password)),
    )

    main()

    assert calls == [("login-secret", "app-secret")]


def test_main_hides_a_login_password_from_a_docker_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "bioparser_database_password").write_text("pa@ss/secret", encoding="utf-8")
    monkeypatch.setattr("bioparser.db.migrate.SECRETS_DIR", tmp_path)
    monkeypatch.setenv("BIOPARSER_DATABASE_URL", "postgresql://bioparser@postgres:5432/bioparser")
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "app-secret")
    monkeypatch.setattr("bioparser.db.migrate.bootstrap", lambda url, password: None)

    def fail(url: str) -> None:
        raise RuntimeError(f"could not connect to {url}")

    monkeypatch.setattr("bioparser.db.migrate.upgrade", fail)
    with pytest.raises(SystemExit, match="database migration failed") as raised:
        main()
    assert "pa@ss/secret" not in str(raised.value)
    assert "pa%40ss%2Fsecret" not in str(raised.value)


def test_main_rejects_the_same_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "BIOPARSER_DATABASE_URL", "postgresql://bioparser:same-secret@postgres/bioparser"
    )
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "same-secret")
    monkeypatch.setattr(
        "bioparser.db.migrate.bootstrap", lambda url, password: pytest.fail("bootstrapped")
    )
    with pytest.raises(SystemExit, match="must differ"):
        main()


def test_main_accepts_a_url_without_a_password(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "postgresql://bioparser@postgres/bioparser"
    monkeypatch.setenv("BIOPARSER_DATABASE_URL", url)
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "app-secret")
    calls: list[str] = []
    monkeypatch.setattr(
        "bioparser.db.migrate.bootstrap", lambda url, password: calls.append(password)
    )
    monkeypatch.setattr("bioparser.db.migrate.upgrade", lambda url: None)
    main()
    assert calls == ["app-secret"]


def test_main_upgrades_before_creating_the_role(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    url = "postgresql://bioparser:super-secret@postgres/bioparser"
    monkeypatch.setenv("BIOPARSER_DATABASE_URL", url)
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "app-secret")

    def record_upgrade(url: str) -> None:
        calls.append(("upgrade", url))

    def record_bootstrap(url: str, password: str) -> None:
        calls.append(("bootstrap", f"{url} {password}"))

    monkeypatch.setattr("bioparser.db.migrate.upgrade", record_upgrade)
    monkeypatch.setattr("bioparser.db.migrate.bootstrap", record_bootstrap)
    main()
    assert calls == [
        ("upgrade", url),
        ("bootstrap", f"{url} app-secret"),
    ]


def test_main_hides_the_app_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "BIOPARSER_DATABASE_URL", "postgresql://bioparser:super-secret@postgres:5432/bioparser"
    )
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "s3cret")

    def fail(url: str, password: str) -> None:
        raise RuntimeError(f"rejected {password} from {url}")

    monkeypatch.setattr("bioparser.db.migrate.upgrade", lambda url: None)
    monkeypatch.setattr("bioparser.db.migrate.bootstrap", fail)
    with pytest.raises(SystemExit, match="database migration failed") as raised:
        main()
    message = str(raised.value)
    assert "s3cret" not in message
    assert "super-secret" not in message


def test_main_hides_a_quoted_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "BIOPARSER_DATABASE_URL", "postgresql://bioparser:super-secret@postgres:5432/bioparser"
    )
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "pa'ss")

    def fail(url: str, password: str) -> None:
        quoted = password.replace("'", "''")
        raise RuntimeError(f"rejected {password} as {quoted} from {url}")

    monkeypatch.setattr("bioparser.db.migrate.upgrade", lambda url: None)
    monkeypatch.setattr("bioparser.db.migrate.bootstrap", fail)
    with pytest.raises(SystemExit, match="database migration failed") as raised:
        main()
    message = str(raised.value)
    assert "pa'ss" not in message
    assert "pa''ss" not in message
    assert "pa%27ss" not in message
    assert "super-secret" not in message


def test_main_hides_a_percent_encoded_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bioparser.db.migrate.bootstrap", lambda url, password: None)
    monkeypatch.setenv(
        "BIOPARSER_DATABASE_URL", "postgresql://bioparser:s%2Fcret@postgres:5432/bioparser"
    )
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "app-secret")

    def fail(url: str) -> None:
        raise RuntimeError(f"rejected s/cret and s%2Fcret from {url}")

    monkeypatch.setattr("bioparser.db.migrate.upgrade", fail)
    with pytest.raises(SystemExit, match="database migration failed") as raised:
        main()
    assert "s/cret" not in str(raised.value)
    assert "s%2Fcret" not in str(raised.value)


@pytest.mark.integration
def test_jobs_migration_upgrades_an_empty_database(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = os.environ.get("BIOPARSER_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("BIOPARSER_TEST_DATABASE_URL is not set")

    admin_url = make_url(sync_database_url(raw)).set(database="postgres")
    name = f"migrate_{uuid4().hex}"
    _create_database(admin_url.render_as_string(hide_password=False), name)
    target = make_url(sync_database_url(raw)).set(database=name).set(drivername="postgresql")
    monkeypatch.setenv("BIOPARSER_DATABASE_URL", target.render_as_string(hide_password=False))
    app_password = "app-password"
    if make_url(target).password == app_password:
        app_password = "app-password-2"
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", app_password)
    try:
        main()
        _assert_jobs_table(admin_url.render_as_string(hide_password=False), name)
        main()
        _assert_jobs_table(admin_url.render_as_string(hide_password=False), name)
        command.downgrade(alembic_config(os.environ["BIOPARSER_DATABASE_URL"]), "base")
        assert _columns(admin_url.render_as_string(hide_password=False), name) == {}
        main()
        _assert_jobs_table(admin_url.render_as_string(hide_password=False), name)
    finally:
        _drop_database(admin_url.render_as_string(hide_password=False), name)


@pytest.mark.integration
@pytest.mark.parametrize("starting_revision", ["20261123_170000", "20261124_210800"])
def test_document_title_migration_preserves_existing_documents(starting_revision: str) -> None:
    raw = os.environ.get("BIOPARSER_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("BIOPARSER_TEST_DATABASE_URL is not set")

    admin_url = make_url(sync_database_url(raw)).set(database="postgres")
    admin = admin_url.render_as_string(hide_password=False)
    name = f"migrate_{uuid4().hex}"
    _create_database(admin, name)
    target = admin_url.set(database=name).render_as_string(hide_password=False)
    engine = create_engine(target)
    config = alembic_config(target)
    checksum = "a" * 64
    try:
        command.upgrade(config, starting_revision)
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO documents (checksum, display_name, size_bytes) "
                    "VALUES (:checksum, 'paper.pdf', 123)"
                ),
                {"checksum": checksum},
            )

        command.upgrade(config, "head")
        _assert_jobs_table(admin, name)
        with engine.begin() as connection:
            row = connection.execute(
                text("SELECT checksum, display_name, size_bytes, title FROM documents")
            ).one()
            assert tuple(row) == (checksum, "paper.pdf", 123, None)
            connection.execute(
                text("UPDATE documents SET title = :title WHERE checksum = :checksum"),
                {"title": "Darwin's paper", "checksum": checksum},
            )
            assert connection.scalar(text("SELECT title FROM documents")) == "Darwin's paper"
    finally:
        engine.dispose()
        _drop_database(admin, name)


def _create_database(admin_url: str, name: str) -> None:
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine.dispose()


def _drop_database(admin_url: str, name: str) -> None:
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.execute(
            text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :name"),
            {"name": name},
        )
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    engine.dispose()


def _assert_jobs_table(admin_url: str, name: str) -> None:
    assert _columns(admin_url, name, table_name="jobs") == _COLUMNS
    assert _check_names(admin_url, name, table_name="jobs") == _CHECKS
    assert _foreign_key_names(admin_url, name) == {"jobs_document_checksum_fkey"}
    assert "jobs_document_checksum_idx" in _index_names(admin_url, name)
    assert "jobs_active_created_at_idx" in _index_names(admin_url, name)
    assert _trigger_names(admin_url, name) == {"jobs_set_updated_at"}
    assert _columns(admin_url, name, table_name="documents") == _DOCUMENTS_COLUMNS
    assert _check_names(admin_url, name, table_name="documents") == _DOCUMENTS_CHECKS
    assert "documents_created_at_idx" in _index_names(admin_url, name, table_name="documents")


def _columns(
    admin_url: str, name: str, table_name: str = "jobs"
) -> dict[str, tuple[str, str, int | None]]:
    url = make_url(admin_url).set(database=name)
    engine = create_engine(url)
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT column_name, is_nullable, data_type, character_maximum_length "
                "FROM information_schema.columns "
                f"WHERE table_schema = 'public' AND table_name = '{table_name}'"
            )
        )
        found = {
            str(column): (str(nullable), str(data_type), length)
            for column, nullable, data_type, length in rows
        }
    engine.dispose()
    return found


def _check_names(admin_url: str, name: str, table_name: str = "jobs") -> set[str]:
    url = make_url(admin_url).set(database=name)
    engine = create_engine(url)
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT conname FROM pg_constraint "
                f"WHERE conrelid = 'public.{table_name}'::regclass AND contype = 'c'"
            )
        )
        found = {str(constraint) for (constraint,) in rows}
    engine.dispose()
    return found


def _foreign_key_names(admin_url: str, name: str) -> set[str]:
    url = make_url(admin_url).set(database=name)
    engine = create_engine(url)
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = 'public.jobs'::regclass AND contype = 'f'"
            )
        )
        found = {str(constraint) for (constraint,) in rows}
    engine.dispose()
    return found


def _index_names(admin_url: str, name: str, table_name: str = "jobs") -> set[str]:
    url = make_url(admin_url).set(database=name)
    engine = create_engine(url)
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                f"SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND tablename = '{table_name}'"
            )
        )
        found = {str(index) for (index,) in rows}
    engine.dispose()
    return found


def _trigger_names(admin_url: str, name: str) -> set[str]:
    url = make_url(admin_url).set(database=name)
    engine = create_engine(url)
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT tgname FROM pg_trigger WHERE tgrelid = 'public.jobs'::regclass AND NOT tgisinternal"
            )
        )
        found = {str(trigger) for (trigger,) in rows}
    engine.dispose()
    return found


@pytest.mark.integration
def test_downgrading_the_cancel_revision_fails_cancelled_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An older app cannot read `cancelled`, so the downgrade turns those jobs into failed ones."""
    raw = os.environ.get("BIOPARSER_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("BIOPARSER_TEST_DATABASE_URL is not set")

    admin_url = make_url(sync_database_url(raw)).set(database="postgres")
    admin = admin_url.render_as_string(hide_password=False)
    name = f"migrate_{uuid4().hex}"
    _create_database(admin, name)
    target = make_url(sync_database_url(raw)).set(database=name).set(drivername="postgresql")
    target_url = target.render_as_string(hide_password=False)
    monkeypatch.setenv("BIOPARSER_DATABASE_URL", target_url)
    monkeypatch.setenv("POSTGRES_APP_PASSWORD", "app-password-3")
    parsed, queued = uuid4(), uuid4()
    try:
        main()
        engine = create_engine(target_url)
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO documents (checksum, display_name, size_bytes) "
                    "VALUES (:checksum, NULL, 0)"
                ),
                {"checksum": "ab" * 32},
            )
            connection.execute(
                text(
                    "INSERT INTO jobs (job_id, schema_version, status, parser, extractor, "
                    "document_checksum, parse_result_ref, cancelled_stage) VALUES "
                    "(:parsed, 2, 'cancelled', 'default', 'default', :checksum, 'parse-ref', "
                    "'parsed'), "
                    "(:queued, 2, 'cancelled', 'default', 'default', :checksum, NULL, 'queued')"
                ),
                {"parsed": parsed, "queued": queued, "checksum": "ab" * 32},
            )
        command.downgrade(alembic_config(target_url), "20261201_120000")
        with engine.connect() as connection:
            rows = connection.execute(
                text("SELECT job_id, status, error_code, failed_stage FROM jobs")
            ).all()
        engine.dispose()

        assert {(row.job_id, row.status, row.error_code, row.failed_stage) for row in rows} == {
            (parsed, "failed", "internal_error", "parsed"),
            (queued, "failed", "internal_error", "queued"),
        }
        assert "cancelled_stage" not in _columns(admin, name)
    finally:
        _drop_database(admin, name)


@pytest.mark.integration
def test_the_stage_times_revision_keeps_existing_jobs_without_times() -> None:
    """Existing jobs have no stage times after the upgrade, and the downgrade drops them."""
    raw = os.environ.get("BIOPARSER_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("BIOPARSER_TEST_DATABASE_URL is not set")

    admin_url = make_url(sync_database_url(raw)).set(database="postgres")
    admin = admin_url.render_as_string(hide_password=False)
    name = f"migrate_{uuid4().hex}"
    _create_database(admin, name)
    target = admin_url.set(database=name).render_as_string(hide_password=False)
    engine = create_engine(target)
    config = alembic_config(target)
    done, queued = uuid4(), uuid4()
    try:
        command.upgrade(config, "20261203_120000")
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO documents (checksum, display_name, size_bytes) "
                    "VALUES (:checksum, NULL, 0)"
                ),
                {"checksum": "cd" * 32},
            )
            connection.execute(
                text(
                    "INSERT INTO jobs (job_id, schema_version, status, parser, extractor, "
                    "document_checksum, parse_result_ref, extract_result_ref) VALUES "
                    "(:done, 2, 'done', 'default', 'default', :checksum, 'p', 'e'), "
                    "(:queued, 2, 'queued', 'default', 'default', :checksum, NULL, NULL)"
                ),
                {"done": done, "queued": queued, "checksum": "cd" * 32},
            )

        command.upgrade(config, "head")
        with engine.begin() as connection:
            rows = connection.execute(
                text(
                    "SELECT parsing_started_at, parsed_at, extracting_started_at, finished_at "
                    "FROM jobs"
                )
            ).all()
            assert [tuple(row) for row in rows] == [(None, None, None, None)] * 2
        with pytest.raises(IntegrityError, match="jobs_finished_at_check"), engine.begin() as c:
            c.execute(
                text("UPDATE jobs SET finished_at = now() WHERE job_id = :id"), {"id": queued}
            )

        command.downgrade(config, "20261203_120000")
        assert "finished_at" not in _columns(admin, name)
        assert "jobs_finished_at_check" not in _check_names(admin, name)
    finally:
        engine.dispose()
        _drop_database(admin, name)
