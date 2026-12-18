"""Prove the qualified-provider skip is decided from a diff, never assumed."""

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("change_scope", ROOT / "scripts/change_scope.py")
scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scope)

FILES = {
    "README.md": "# project\n",
    "docs/GUIDE.md": "# guide\n",
    "src/app.py": "value = 1\n",
    "scripts/worker_profile.py": "print(1)\n",
    "security/worker-profile/profile.json": "{}\n",
    "deploy/google-home-worker-vpc/terraform/versions.tf": "",
}


def git_output(directory, *arguments):
    return subprocess.run(
        ["git", *arguments], cwd=directory, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(directory, path, body):
    base = git_output(directory, "rev-parse", "HEAD")
    target = directory / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body)
    git_output(directory, "add", "-A")
    git_output(directory, "commit", "--quiet", "-m", f"change {path}")
    return base, git_output(directory, "rev-parse", "HEAD")


@pytest.fixture
def repository(tmp_path):
    directory = tmp_path / "repository"
    directory.mkdir()
    for arguments in (
        ("init", "--quiet"),
        ("config", "user.email", "ci@example.invalid"),
        ("config", "user.name", "CI"),
        ("config", "commit.gpgsign", "false"),
    ):
        git_output(directory, *arguments)
    for path, body in FILES.items():
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    git_output(directory, "add", "-A")
    git_output(directory, "commit", "--quiet", "-m", "base")
    return directory


def classify(directory, event_name, event):
    return scope.classify(
        str(directory), event_name, event, required_paths=("README.md",)
    )


@pytest.mark.parametrize(
    "path, body, worker_run, worker_reason",
    [
        ("src/app.py", "value = 2\n", False, "worker-inputs-unchanged"),
        ("tests/test_app.py", "def test_app():\n    pass\n", False, "worker-inputs-unchanged"),
        ("scripts/worker_profile.py", "print(2)\n", True, "worker-input-change"),
        ("security/worker-profile/profile.json", '{"a": 1}\n', True, "worker-input-change"),
        (
            "deploy/google-home-worker-vpc/terraform/versions.tf",
            "x = 1\n",
            True,
            "worker-input-change",
        ),
        ("uv.lock", "# lock\n", True, "worker-input-change"),
        (".github/workflows/checks.yml", "name: Checks\n", True, "worker-input-change"),
    ],
)
def test_pull_request_holds_the_provider_only_when_its_inputs_move(
    repository, path, body, worker_run, worker_reason
):
    base, head = commit(repository, path, body)
    event = {"pull_request": {"base": {"sha": base}, "head": {"sha": head}}}
    result = classify(repository, "pull_request", event)
    assert result["run"] is True
    assert result["worker_run"] is worker_run
    assert result["worker_reason"] == worker_reason


def test_documentation_only_remains_its_own_distinguishable_skip(repository):
    base, head = commit(repository, "docs/GUIDE.md", "# rewritten\n")
    event = {"pull_request": {"base": {"sha": base}, "head": {"sha": head}}}
    assert classify(repository, "pull_request", event) == {
        "run": False,
        "reason": "documentation-only",
        "worker_run": False,
        "worker_reason": "documentation-only",
    }


@pytest.mark.parametrize("path", ["src/app.py", "scripts/worker_profile.py"])
def test_default_branch_build_is_never_skipped(repository, path):
    base, head = commit(repository, path, "changed\n")
    result = classify(repository, "push", {"before": base, "after": head})
    assert result["run"] is True
    assert result["worker_run"] is True
    assert result["worker_reason"] == "no-pull-request-diff"


def test_a_required_document_still_builds_the_provider(repository):
    base, head = commit(repository, "README.md", "# renamed\n")
    event = {"pull_request": {"base": {"sha": base}, "head": {"sha": head}}}
    result = classify(repository, "pull_request", event)
    assert result["reason"] == "required-path-change"
    assert result["worker_run"] is False


def test_an_unreadable_diff_never_reads_as_unchanged_inputs(repository):
    base = git_output(repository, "rev-parse", "HEAD")
    os.chmod(repository / "src/app.py", 0o755)
    git_output(repository, "add", "-A")
    git_output(repository, "commit", "--quiet", "-m", "mode change")
    head = git_output(repository, "rev-parse", "HEAD")
    event = {"pull_request": {"base": {"sha": base}, "head": {"sha": head}}}
    result = classify(repository, "pull_request", event)
    assert result["run"] is True
    assert result["worker_run"] is True
    assert result["worker_reason"] == "non-regular-or-mode-change"


def test_a_prefix_entry_never_matches_a_sibling_directory():
    assert scope.worker_input_touched(["security/worker-profile/profile.json"]) is True
    assert scope.worker_input_touched(["security/worker-profile-other/x"]) is False
    assert scope.worker_input_touched(["scripts/worker_profile.py.bak"]) is False
    assert scope.worker_input_touched([]) is False


def test_the_declared_inputs_are_literal_paths_or_one_directory_prefix():
    for entry in scope.WORKER_PROFILE_INPUTS:
        assert scope.literal_path(entry.removesuffix("/"))
        assert "*" not in entry and "?" not in entry
