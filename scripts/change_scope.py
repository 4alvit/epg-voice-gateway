#!/usr/bin/env python3
"""Classify a complete Git diff for documentation-only and worker-profile scope.

The event payload supplies immutable revisions, never a (possibly truncated)
changed-files list. Unknown inputs and failures request the full pipeline. This
module neither fetches history nor changes the repository or contacts GitHub.
"""

import argparse
import json
import os
import re

# Subprocess calls below use argument vectors with shell=False.
import subprocess  # nosec B404
import sys
from pathlib import Path, PurePosixPath

REVISION = re.compile(r"[0-9a-f]{40}\Z")
DOCUMENT_NAMES = {
    "readme",
    "changelog",
    "contributing",
    "security",
    "releasing",
    "code_of_conduct",
}
# Even an explicit documentation exception cannot hide code, fixtures, CI,
# dependencies or build inputs behind a Markdown extension.
PROTECTED_PARTS = {
    "src",
    "source",
    "sources",
    "test",
    "tests",
    "testdata",
    "fixtures",
    "__tests__",
    "snapshots",
    "resources",
    "assets",
    "templates",
    "scripts",
    "script",
    "tools",
    "ci",
    "workflows",
    "actions",
    "hooks",
    "bin",
    "lib",
    "app",
    "apps",
    "build",
    "dist",
    "target",
    "config",
    "configs",
    "configuration",
    "dependencies",
    "deps",
    "packages",
    "package",
    "packaging",
    "node_modules",
    "gradle",
    "cmake",
    "docker",
    "deploy",
    "deployment",
    "migrations",
    "charts",
    "helm",
    "k8s",
    "vendor-bin",
}
MAX_DIFF_BYTES = 8 * 1024 * 1024
# Everything the qualified-provider job reads. Its provider is compiled from the
# upstream ref pinned in the workflow, so nothing else in the tree can change its
# answer. Entries are exact paths or one directory prefix ending in "/"; a path is
# deliberately never a glob. A rule that misses a new input is caught by
# tests/test_ci_workflow.py, which derives the list this job needs from the job
# and from scripts/worker_profile.py themselves.
WORKER_PROFILE_INPUTS = (
    ".github/workflows/checks.yml",
    "container/requirements-export.in",
    "container/requirements-export.txt",
    "deploy/alexa-worker-vpc/",
    "deploy/google-home-worker-vpc/",
    "pyproject.toml",
    "scripts/check_worker_plans.py",
    "scripts/worker_profile.py",
    "security/worker-profile/",
    "uv.lock",
)


def decision(run, reason):
    """Return the stable function/CLI output contract without exposing file data."""
    return {"run": run, "reason": reason}


def worker_decision(run, reason, worker_run, worker_reason):
    """Keep both classifications, so the gate can tell one skip kind from the other."""
    return {
        "run": run,
        "reason": reason,
        "worker_run": worker_run,
        "worker_reason": worker_reason,
    }


def literal_path(path):
    """Validate an exact path, never a glob or an escaping path expression."""
    if not isinstance(path, str) or not path or "\\" in path or "\0" in path:
        return False
    parsed = PurePosixPath(path)
    return (
        not parsed.is_absolute()
        and str(parsed) == path
        and bool(parsed.parts)
        and ".." not in parsed.parts
        and not any(character in path for character in "*?[")
    )


def document_name(path):
    """Validate a literal repository-relative Markdown/reStructuredText path."""
    return literal_path(path) and PurePosixPath(path).suffix.lower() in (".md", ".rst")


def documentation_path(path, explicit):
    """Keep protected locations non-exempt even when policy lists them explicitly."""
    if not document_name(path):
        return False
    parsed = PurePosixPath(path)
    parts = tuple(part.lower() for part in parsed.parts)
    if any(part.startswith(".") or part in PROTECTED_PARTS for part in parts[:-1]):
        return False
    if parts[-1].startswith("."):
        return False
    return (
        path in explicit
        or (len(parts) == 1 and parsed.stem.lower() in DOCUMENT_NAMES)
        or (len(parts) > 1 and parts[0] == "docs")
    )


def event_revisions(event_name, event):
    """Select cumulative PR, merge-queue or complete pushed-range revisions."""
    if not isinstance(event, dict):
        raise TypeError("Invalid event object")
    if event_name == "pull_request":
        pull = event["pull_request"]
        base, head = pull["base"]["sha"], pull["head"]["sha"]
        separator = "..."
    elif event_name == "merge_group":
        group = event["merge_group"]
        base, head = group["base_sha"], group["head_sha"]
        separator = ".."
    else:
        base, head = event["before"], event["after"]
        separator = ".."
    for revision in (base, head):
        if (
            not isinstance(revision, str)
            or not REVISION.fullmatch(revision)
            or revision == "0" * 40
        ):
            raise ValueError("Expected nonzero full commit SHA")
    return base, head, separator


def git(repo, operation, revision=""):
    """Execute only the three read operations, validating arguments at the sink."""
    directory = Path(repo).resolve(strict=True)
    if not directory.is_dir():
        raise ValueError("Expected a repository directory")
    if operation == "shallow" and not revision:
        arguments = ["git", "rev-parse", "--is-shallow-repository"]
    elif operation == "commit-type":
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Expected one exact object ID")
        arguments = ["git", "cat-file", "-t", "--", revision]
    elif operation == "diff":
        if not isinstance(revision, str) or not re.fullmatch(
            r"[0-9a-f]{40}\.{2,3}[0-9a-f]{40}", revision
        ):
            raise ValueError("Expected an exact two-commit range")
        arguments = [
            "git",
            "diff",
            "--raw",
            "--no-abbrev",
            "-z",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--no-relative",
            "--ignore-submodules=none",
            "--end-of-options",
            revision,
            "--",
        ]
    else:
        raise ValueError("Unsupported Git read operation")
    environment = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1")
    # Repository-controlled argv; no shell interpolation or external command text.
    return subprocess.run(  # nosec B603
        arguments,
        cwd=directory,
        check=True,
        capture_output=True,
        timeout=30,
        env=environment,
    ).stdout


def classify_record(header, raw_path, explicit, required):
    """Validate one raw record; report its path, or None when it is malformed."""
    fields = header.split()
    if len(fields) != 5 or not fields[0].startswith(b":"):
        return decision(True, "invalid-diff"), None
    before, after, old_hash, new_hash, status = fields
    if not all(
        REVISION.fullmatch(value.decode("ascii")) for value in (old_hash, new_hash)
    ):
        return decision(True, "invalid-diff"), None
    expected_modes = {
        b"A": (b"000000", b"100644"),
        b"D": (b"100644", b"000000"),
        b"M": (b"100644", b"100644"),
    }
    if expected_modes.get(status) != (before[1:], after):
        return decision(True, "non-regular-or-mode-change"), None
    path = raw_path.decode("utf-8")
    if path in required:
        return decision(True, "required-path-change"), path
    if not documentation_path(path, explicit):
        return decision(True, "non-documentation-change"), path
    return None, path


def classify_diff(raw, explicit, required):
    """Read NUL-delimited raw records, returning the first reason and every path.

    The path list is None unless every record was structurally valid, so a
    malformed diff can never be read as "no qualifying path was touched".
    """
    if not raw:
        return decision(True, "empty-diff"), None
    if len(raw) > MAX_DIFF_BYTES or not raw.endswith(b"\0"):
        return decision(True, "invalid-diff"), None
    records = raw[:-1].split(b"\0")
    if len(records) % 2:
        return decision(True, "invalid-diff"), None
    result, paths = None, []
    for position in range(0, len(records), 2):
        outcome, path = classify_record(
            records[position], records[position + 1], explicit, required
        )
        if path is None:
            # First reason wins, exactly as when the scan stopped at the first one.
            return (result or outcome), None
        paths.append(path)
        if result is None and outcome is not None:
            result = outcome
    return (result or decision(False, "documentation-only")), tuple(paths)


def worker_input_touched(paths, inputs=WORKER_PROFILE_INPUTS):
    """A path listed exactly, or living under a directory prefix, is an input."""
    return any(
        path == entry or (entry.endswith("/") and path.startswith(entry))
        for entry in inputs
        for path in paths
    )


# The function mirrors the workflow's event and two explicit policy lists.
# pylint: disable-next=too-many-arguments,too-many-return-statements
def classify(
    repo, event_name, event, documentation_paths=(), *, required_paths=(), force=False
):
    """Return {run, reason, worker_run, worker_reason}; uncertainty requests full CI.

    The qualified-provider job is held back only on a pull request whose complete
    diff touches none of its inputs, because a default-branch build is the
    evidence that the pinned provider still reproduces its qualified bytes.
    """
    if force:
        return worker_decision(True, "forced", True, "forced")
    if event_name not in ("pull_request", "merge_group", "push"):
        return worker_decision(True, "unsupported-event", True, "unsupported-event")
    if not isinstance(documentation_paths, (list, tuple)) or not all(
        document_name(path) for path in documentation_paths
    ):
        return worker_decision(
            True, "invalid-documentation-paths", True, "invalid-documentation-paths"
        )
    if not isinstance(required_paths, (list, tuple)) or not all(
        literal_path(path) for path in required_paths
    ):
        return worker_decision(
            True, "invalid-required-paths", True, "invalid-required-paths"
        )
    try:
        base, head, separator = event_revisions(event_name, event)
    except (KeyError, TypeError, ValueError):
        return worker_decision(True, "invalid-revisions", True, "invalid-revisions")
    try:
        if git(repo, "shallow").strip() != b"false":
            return worker_decision(True, "incomplete-history", True, "incomplete-history")
        for revision in (base, head):
            if git(repo, "commit-type", revision).strip() != b"commit":
                return worker_decision(
                    True, "invalid-revisions", True, "invalid-revisions"
                )
        raw = git(repo, "diff", f"{base}{separator}{head}")
        result, paths = classify_diff(
            raw, frozenset(documentation_paths), frozenset(required_paths)
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return worker_decision(True, "git-error", True, "git-error")
    if not result["run"]:
        return worker_decision(False, result["reason"], False, "documentation-only")
    if paths is None:
        return worker_decision(True, result["reason"], True, result["reason"])
    if event_name != "pull_request":
        return worker_decision(True, result["reason"], True, "no-pull-request-diff")
    if worker_input_touched(paths):
        return worker_decision(True, result["reason"], True, "worker-input-change")
    return worker_decision(True, result["reason"], False, "worker-inputs-unchanged")


def json_paths(value, repeated):
    """Combine exact CLI paths with a strict JSON array supplied by a workflow."""
    paths = json.loads(value)
    if not isinstance(paths, list):
        raise TypeError("Expected an array of exact paths")
    return repeated + paths


def from_arguments(args):
    """Interpret workflow arguments without making malformed inputs a skip."""
    if args.force or args.event_name not in ("pull_request", "merge_group", "push"):
        return classify(args.repo, args.event_name, None, force=args.force)
    try:
        documentation_paths = json_paths(
            args.documentation_paths_json, args.documentation_path
        )
    except (TypeError, ValueError):
        return worker_decision(
            True, "invalid-documentation-paths", True, "invalid-documentation-paths"
        )
    try:
        required_paths = json_paths(args.required_paths_json, args.require_path)
    except (TypeError, ValueError):
        return worker_decision(
            True, "invalid-required-paths", True, "invalid-required-paths"
        )
    try:
        # The runner selects its event file; CLI values cannot choose a file to read.
        event = json.loads(
            Path(os.environ.get("GITHUB_EVENT_PATH", "")).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return worker_decision(True, "invalid-event-file", True, "invalid-event-file")
    return classify(
        args.repo,
        args.event_name,
        event,
        documentation_paths,
        required_paths=required_paths,
    )


def main(argv=None):
    """Print JSON and append the four stable, single-line GitHub job outputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--event-name", default=os.environ.get("GITHUB_EVENT_NAME", ""))
    parser.add_argument("--documentation-path", action="append", default=[])
    parser.add_argument("--documentation-paths-json", default="[]")
    parser.add_argument("--require-path", action="append", default=[])
    parser.add_argument("--required-paths-json", default="[]")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    result = from_arguments(args)
    print(json.dumps(result, sort_keys=True))
    # GITHUB_OUTPUT is a runner-created append channel, never a CLI destination.
    output_path = os.environ.get("GITHUB_OUTPUT", "")
    if output_path:
        try:
            with open(output_path, "a", encoding="utf-8") as output:
                output.write(
                    f"run={str(result['run']).lower()}\nreason={result['reason']}\n"
                    f"worker_run={str(result['worker_run']).lower()}\n"
                    f"worker_reason={result['worker_reason']}\n"
                )
        except OSError:
            print("change-scope: cannot write GitHub outputs", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
