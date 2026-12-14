"""Tests for Conventional Commits release configuration, workflows, and release.sh."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE_CONFIG = ROOT / ".github" / "release.yml"
PR_TITLE_WORKFLOW = ROOT / ".github" / "workflows" / "pr-title.yml"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
RELEASE_SCRIPT = ROOT / ".github" / "scripts" / "release.sh"

_SHA_PIN = re.compile(r"^[^@]+@[0-9a-f]{40}$")


def test_release_yml_maps_all_conventional_commit_types() -> None:
    config = yaml.safe_load(RELEASE_CONFIG.read_text(encoding="utf-8"))
    changelog = config["changelog"]
    assert "skip release notes" in changelog["exclude"]["labels"]

    categories = changelog["categories"]
    all_labels = {label for category in categories for label in category["labels"]}
    expected_labels = {
        "breaking change",
        "security",
        "dependencies",
        "type: feat",
        "type: fix",
        "type: perf",
        "type: revert",
        "type: docs",
        "type: refactor",
        "type: test",
        "type: build",
        "type: ci",
        "type: chore",
        "type: style",
        "*",
    }
    assert expected_labels.issubset(all_labels)

    # Dependencies must precede Build and CI because Dependabot PRs also receive build/ci types.
    titles = [category["title"] for category in categories]
    deps_index = next(i for i, c in enumerate(categories) if "dependencies" in c["labels"])
    build_index = next(i for i, c in enumerate(categories) if "type: build" in c["labels"])
    assert deps_index < build_index, f"Expected Dependencies before Build/CI: {titles}"
    assert categories[-1]["labels"] == ["*"]


@pytest.mark.parametrize("workflow_path", [PR_TITLE_WORKFLOW, RELEASE_WORKFLOW])
def test_release_workflows_follow_security_conventions(workflow_path: Path) -> None:
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    assert workflow["permissions"] == {}
    assert "concurrency" in workflow
    for job in workflow["jobs"].values():
        assert "timeout-minutes" in job
        for step in job["steps"]:
            if uses := step.get("uses"):
                assert _SHA_PIN.fullmatch(uses), f"Unpinned action in {workflow_path}: {uses}"
                if uses.startswith("actions/checkout@"):
                    assert step.get("with", {}).get("persist-credentials") is False


def test_pr_title_workflow_does_not_use_pull_request_target() -> None:
    workflow = yaml.safe_load(PR_TITLE_WORKFLOW.read_text(encoding="utf-8"))
    on_block = workflow.get("on", workflow.get(True))
    assert "pull_request" in on_block
    assert "pull_request_target" not in on_block


def _write_repo_files(
    repo: Path,
    *,
    py_version: str,
    init_version: str | None = None,
    npm_version: str | None = None,
    openapi_version: str | None = None,
) -> None:
    init_ver = py_version if init_version is None else init_version
    npm_ver = (
        re.sub(r"(a|b|rc)(\d+)$", r"-\1.\2", py_version) if npm_version is None else npm_version
    )
    api_ver = py_version if openapi_version is None else openapi_version

    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "bioparser"\nversion = "{py_version}"\n',
        encoding="utf-8",
    )
    pkg = repo / "src" / "bioparser"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(f'__version__ = "{init_ver}"\n', encoding="utf-8")

    frontend = repo / "frontend"
    frontend.mkdir(parents=True, exist_ok=True)
    (frontend / "package.json").write_text(
        json.dumps({"name": "frontend", "version": npm_ver}) + "\n",
        encoding="utf-8",
    )
    (frontend / "openapi.json").write_text(
        json.dumps({"openapi": "3.1.0", "info": {"title": "BioParser", "version": api_ver}}) + "\n",
        encoding="utf-8",
    )


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_temp_repo(tmp_path: Path, version: str = "1.0.0") -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True
    )
    work = tmp_path / "work"
    subprocess.run(["git", "clone", str(origin), str(work)], check=True, capture_output=True)
    _git(work, "config", "user.name", "Release Tester")
    _git(work, "config", "user.email", "tester@example.test")
    _write_repo_files(work, py_version=version)
    _git(work, "add", ".")
    _git(work, "commit", "-m", f"chore(release): {version}")
    _git(work, "push", "-u", "origin", "main")
    return work, origin


def _make_gh_stub(
    bin_dir: Path,
    *,
    tag_type: str = "commit",
    tag_message: str = "",
    view_mode: str = "not_found",
) -> Path:
    log_path = bin_dir / "gh_args.json"
    gh_path = bin_dir / "gh"
    script = f"""#!{sys.executable}
import json, os, sys

args = sys.argv[1:]
if args[:1] == ["api"]:
    endpoint = args[1]
    if "/git/ref/tags/" in endpoint:
        print(json.dumps({{"object": {{"type": {tag_type!r}, "sha": "deadbeef"}}}}))
        sys.exit(0)
    if "/git/tags/" in endpoint:
        print({tag_message!r})
        sys.exit(0)
if args[:2] == ["release", "view"]:
    mode = {view_mode!r}
    if mode == "exists":
        print(json.dumps({{"tagName": args[2]}}))
        sys.exit(0)
    if mode == "network_error":
        print("HTTP 502: bad gateway", file=sys.stderr)
        sys.exit(1)
    print("release not found", file=sys.stderr)
    sys.exit(1)
if args[:2] == ["release", "create"]:
    with open({str(log_path)!r}, "w", encoding="utf-8") as fh:
        json.dump(args, fh)
    sys.exit(0)
print(f"unexpected gh invocation: {{args}}", file=sys.stderr)
sys.exit(2)
"""
    gh_path.write_text(script, encoding="utf-8")
    gh_path.chmod(gh_path.stat().st_mode | stat.S_IEXEC)
    return log_path


def _run_release_script(repo: Path, bin_dir: Path, tag: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env["GH_TOKEN"] = "stub-token"
    env["GH_REPO"] = "BioParser/BioParser"
    env["DEFAULT_BRANCH"] = "main"
    return subprocess.run(
        ["bash", str(RELEASE_SCRIPT), tag],
        cwd=repo,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="release.sh is a POSIX shell script")
def test_release_script_publishes_first_release_with_stripped_signed_summary(
    tmp_path: Path,
) -> None:
    work, _ = _init_temp_repo(tmp_path, version="1.0.0")
    _git(work, "tag", "-a", "v1.0.0", "-m", "v1.0.0")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    signed_message = (
        "v1.0.0\n\n"
        "## Highlights\n\n"
        "First stable release.\n"
        "-----BEGIN PGP SIGNATURE-----\n"
        "fake-signature\n"
        "-----END PGP SIGNATURE-----\n"
    )
    log_path = _make_gh_stub(bin_dir, tag_type="tag", tag_message=signed_message)

    proc = _run_release_script(work, bin_dir, "v1.0.0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    args = json.loads(log_path.read_text(encoding="utf-8"))
    assert args[:6] == ["release", "create", "v1.0.0", "--verify-tag", "--title", "v1.0.0"]
    assert "--generate-notes" in args
    assert "--prerelease" not in args
    assert "--latest=false" not in args
    assert "--notes-start-tag" not in args
    notes_idx = args.index("--notes") + 1
    assert "## Highlights" in args[notes_idx]
    assert "BEGIN PGP SIGNATURE" not in args[notes_idx]


@pytest.mark.skipif(sys.platform == "win32", reason="release.sh is a POSIX shell script")
def test_release_script_handles_prerelease_and_skips_it_for_final(tmp_path: Path) -> None:
    work, _ = _init_temp_repo(tmp_path, version="1.0.0")
    _git(work, "tag", "-a", "v1.0.0", "-m", "v1.0.0")

    _write_repo_files(work, py_version="1.1.0rc1")
    _git(work, "commit", "-am", "chore(release): 1.1.0rc1")
    _git(work, "push", "origin", "main")
    _git(work, "tag", "-a", "v1.1.0rc1", "-m", "v1.1.0rc1")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_path = _make_gh_stub(bin_dir)

    proc_rc = _run_release_script(work, bin_dir, "v1.1.0rc1")
    assert proc_rc.returncode == 0, proc_rc.stdout + proc_rc.stderr
    rc_args = json.loads(log_path.read_text(encoding="utf-8"))
    assert "--prerelease" in rc_args
    assert rc_args[rc_args.index("--notes-start-tag") + 1] == "v1.0.0"

    _write_repo_files(work, py_version="1.1.0")
    _git(work, "commit", "-am", "chore(release): 1.1.0")
    _git(work, "push", "origin", "main")
    _git(work, "tag", "-a", "v1.1.0", "-m", "v1.1.0")

    proc_final = _run_release_script(work, bin_dir, "v1.1.0")
    assert proc_final.returncode == 0, proc_final.stdout + proc_final.stderr
    final_args = json.loads(log_path.read_text(encoding="utf-8"))
    assert "--prerelease" not in final_args
    assert final_args[final_args.index("--notes-start-tag") + 1] == "v1.0.0"


@pytest.mark.skipif(sys.platform == "win32", reason="release.sh is a POSIX shell script")
@pytest.mark.parametrize(
    ("bad_kwargs", "expected_error"),
    [
        ({"py_version": "0.9.0"}, "pyproject.toml"),
        ({"py_version": "1.0.0", "init_version": "0.1.0"}, "__init__.py"),
        ({"py_version": "1.0.0", "npm_version": "0.0.0"}, "frontend/package.json"),
        ({"py_version": "1.0.0", "openapi_version": "0.1.0"}, "frontend/openapi.json"),
    ],
)
def test_release_script_rejects_version_mismatch(
    tmp_path: Path, bad_kwargs: dict[str, str], expected_error: str
) -> None:
    work, _ = _init_temp_repo(tmp_path, version="1.0.0")
    _write_repo_files(work, **bad_kwargs)
    _git(work, "commit", "-am", "chore: drift")
    _git(work, "push", "origin", "main")
    _git(work, "tag", "-a", "v1.0.0", "-m", "v1.0.0")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _make_gh_stub(bin_dir)

    proc = _run_release_script(work, bin_dir, "v1.0.0")
    assert proc.returncode != 0
    assert expected_error in proc.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="release.sh is a POSIX shell script")
def test_release_script_rejects_bad_tag_and_non_main_commit(tmp_path: Path) -> None:
    work, _ = _init_temp_repo(tmp_path, version="1.0.0")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _make_gh_stub(bin_dir)

    proc_bad = _run_release_script(work, bin_dir, "v1.0")
    assert proc_bad.returncode != 0
    assert "does not have the form" in proc_bad.stdout

    _git(work, "checkout", "-b", "side")
    (work / "note.txt").write_text("off-main\n", encoding="utf-8")
    _git(work, "add", "note.txt")
    _git(work, "commit", "-m", "chore: side branch")
    _git(work, "tag", "-a", "v1.0.0", "-m", "v1.0.0")

    proc_side = _run_release_script(work, bin_dir, "v1.0.0")
    assert proc_side.returncode != 0
    assert "is not on main" in proc_side.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="release.sh is a POSIX shell script")
def test_release_script_is_idempotent_and_propagates_api_errors(tmp_path: Path) -> None:
    work, _ = _init_temp_repo(tmp_path, version="1.0.0")
    _git(work, "tag", "-a", "v1.0.0", "-m", "v1.0.0")

    bin_exists = tmp_path / "bin_exists"
    bin_exists.mkdir()
    log_exists = _make_gh_stub(bin_exists, view_mode="exists")
    proc_exists = _run_release_script(work, bin_exists, "v1.0.0")
    assert proc_exists.returncode == 0
    assert not log_exists.exists()

    bin_err = tmp_path / "bin_err"
    bin_err.mkdir()
    _make_gh_stub(bin_err, view_mode="network_error")
    proc_err = _run_release_script(work, bin_err, "v1.0.0")
    assert proc_err.returncode != 0
    assert "cannot read the release" in proc_err.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="release.sh is a POSIX shell script")
def test_release_script_marks_older_patch_release_not_latest(tmp_path: Path) -> None:
    work, _ = _init_temp_repo(tmp_path, version="1.0.1")
    _git(work, "tag", "-a", "v1.0.1", "-m", "v1.0.1")
    _write_repo_files(work, py_version="1.1.0")
    _git(work, "commit", "-am", "chore(release): 1.1.0")
    _git(work, "push", "origin", "main")
    _git(work, "tag", "-a", "v1.1.0", "-m", "v1.1.0")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_path = _make_gh_stub(bin_dir)

    proc = _run_release_script(work, bin_dir, "v1.0.1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    args = json.loads(log_path.read_text(encoding="utf-8"))
    assert "--latest=false" in args
