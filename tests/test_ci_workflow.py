"""Exercise the actual CI gate so skipped or cancelled suites cannot pass."""

import ast
import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/checks.yml"
RESULTS = ("success", "failure", "cancelled", "skipped", "")


@pytest.mark.parametrize("python_result", RESULTS)
@pytest.mark.parametrize("node_result", RESULTS)
@pytest.mark.parametrize("container_result", RESULTS)
@pytest.mark.parametrize("worker_result", RESULTS)
@pytest.mark.parametrize("public", ["true", "false"])
def test_ci_gate_requires_all_applicable_suites(python_result, node_result, container_result, worker_result, public):
    gate = yaml.safe_load(WORKFLOW.read_text())["jobs"]["python"]
    assert set(gate["needs"]) == {"scope", "python_checks", "node_checks", "container", "worker_profile"}
    assert gate["if"].startswith("always() &&")
    gate_steps = [step for step in gate["steps"] if step.get("name") == "Verify required checks"]
    assert len(gate_steps) == 1
    step = gate_steps[0]
    assert step["env"] == {
        "SCOPE_RESULT": "${{ needs.scope.result }}",
        "SCOPE_RUN": "${{ needs.scope.outputs.run }}",
        "SCOPE_REASON": "${{ needs.scope.outputs.reason }}",
        "SCOPE_WORKER_RUN": "${{ needs.scope.outputs.worker_run }}",
        "SCOPE_WORKER_REASON": "${{ needs.scope.outputs.worker_reason }}",
        "PYTHON_RESULT": "${{ needs.python_checks.result }}",
        "NODE_RESULT": "${{ needs.node_checks.result }}",
        "CONTAINER_RESULT": "${{ needs.container.result }}",
        "WORKER_RESULT": "${{ needs.worker_profile.result }}",
        "PUBLIC_REPOSITORY": "${{ github.event.repository.private != true }}",
    }
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        env={**os.environ, "SCOPE_RESULT": "success", "SCOPE_RUN": "true", "SCOPE_REASON": "non-documentation-change", "SCOPE_WORKER_RUN": "true",
             "SCOPE_WORKER_REASON": "worker-input-change", "PYTHON_RESULT": python_result, "NODE_RESULT": node_result,
             "CONTAINER_RESULT": container_result, "WORKER_RESULT": worker_result, "PUBLIC_REPOSITORY": public},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is (
        python_result == node_result == "success"
        and (public == "false" or container_result == worker_result == "success")
    )


def _workflow_expression(expression, context):
    """Evaluate the small expression grammar used by the actual workflow."""
    for key, value in sorted(context.items(), key=lambda item: -len(item[0])):
        expression = expression.replace(key, repr(value))
    expression = expression.removeprefix("${{").removesuffix("}}")
    expression = expression.replace("&&", " and ").replace("||", " or ")
    expression = expression.replace("true", "True")

    def evaluate(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.BoolOp):
            result = evaluate(node.values[0])
            for value in node.values[1:]:
                if (isinstance(node.op, ast.And) and result) or (
                    isinstance(node.op, ast.Or) and not result
                ):
                    result = evaluate(value)
            return result
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            left, right = evaluate(node.left), evaluate(node.comparators[0])
            if isinstance(node.ops[0], ast.Eq):
                return left == right
            if isinstance(node.ops[0], ast.NotEq):
                return left != right
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "always" and not node.args:
                return True
            if node.func.id == "fromJSON" and len(node.args) == 1:
                return json.loads(evaluate(node.args[0]))
            if node.func.id == "contains" and len(node.args) == 2:
                return evaluate(node.args[1]) in evaluate(node.args[0])
            if node.func.id == "format" and len(node.args) == 2:
                return evaluate(node.args[0]).format(evaluate(node.args[1]))
        raise AssertionError(f"Unrecognized workflow expression: {ast.dump(node)}")

    return evaluate(ast.parse(expression.strip(), mode="eval").body)


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize("event", ["push", "pull_request"])
@pytest.mark.parametrize("same_repository", [True, False])
def test_public_forks_never_select_private_runner(private, event, same_repository):
    workflow = yaml.safe_load(WORKFLOW.read_text())
    context = {
        "needs.scope.outputs.run": "true",
        "needs.scope.outputs.reason": "non-documentation-change",
        "needs.scope.outputs.worker_run": "true",
        "github.event.repository.private": private,
        "github.event_name": event,
        "github.event.pull_request.head.repo.full_name": (
            "example/project" if same_repository else "external/fork"
        ),
        "github.repository": "example/project",
        "vars.CI_RUNNER_MODE": "github",
        "vars.CI_RUNNER_LABELS": '["reserved-public-ci"]',
        "github.ref": "refs/heads/main",
        "github.event.repository.default_branch": "main",
    }
    permitted = not private or event != "pull_request" or same_repository
    for name, job in workflow["jobs"].items():
        if name in ("container", "worker_profile"):
            assert _workflow_expression(job["if"], context) is (not private)
            assert _workflow_expression(job["runs-on"], context) == ["ubuntu-latest"]
            continue
        assert _workflow_expression(job["if"], context) is permitted
        labels = _workflow_expression(job["runs-on"], context)
        if private:
            assert labels == ["self-hosted", "Linux", "X64", "epg-voice-gateway"]
        else:
            assert labels == ["ubuntu-latest"]
        for step in job["steps"]:
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False
    assert workflow["permissions"] == {"contents": "read"}
    assert "pull_request_target" not in workflow.get(True, workflow.get("on", {}))


@pytest.mark.parametrize("mode", ["", "github", "unknown", "self-hosted", "k3s"])
@pytest.mark.parametrize("labels", ["", '["reserved-public-ci"]'])
@pytest.mark.parametrize("event, same_repository, ref, trusted", [
    ("pull_request", True, "refs/pull/1/merge", True),
    ("pull_request", False, "refs/pull/1/merge", False),
    ("push", True, "refs/heads/trunk", True),
    ("push", True, "refs/heads/feature", False),
    ("schedule", True, "refs/heads/trunk", True),
    ("workflow_dispatch", True, "refs/heads/trunk", True),
    ("workflow_dispatch", True, "refs/heads/feature", False),
    ("pull_request_target", True, "refs/heads/trunk", False),
])
def test_public_reserve_requires_opt_in_and_trusted_event(mode, labels, event, same_repository, ref, trusted):
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    context = {
        "vars.CI_RUNNER_MODE": mode,
        "vars.CI_RUNNER_LABELS": labels,
        "github.event_name": event,
        "github.event.pull_request.head.repo.full_name": "example/project" if same_repository else "external/fork",
        "github.repository": "example/project",
        "github.ref": ref,
        "github.event.repository.default_branch": "trunk",
    }
    expected = json.loads(labels or "[]") if mode in ("self-hosted", "k3s") and trusted else ["ubuntu-latest"]
    for name in ("container", "worker_profile"):
        assert _workflow_expression(jobs[name]["runs-on"], context) == expected


@pytest.mark.parametrize("private, expected", [(True, 30), (False, 20), (None, 20)])
def test_python_timeout_reserves_private_runner_cleanup(private, expected):
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    actual = _workflow_expression(
        jobs["python_checks"]["timeout-minutes"],
        {"github.event.repository.private": private},
    )
    assert actual == expected
    assert jobs["node_checks"]["timeout-minutes"] == 20
    assert jobs["python"]["timeout-minutes"] == 5


def test_ci_and_container_use_the_same_uv_exporter():
    root = WORKFLOW.parents[2]
    pins = [
        line.removesuffix("\\").strip()
        for line in (root / "container/requirements-export.txt").read_text().splitlines()
        if line.startswith("uv==")
    ]
    assert len(pins) == 1
    expected = pins[0].removeprefix("uv==").strip()
    assert expected
    assert f"uv=={expected}" in (root / "container/requirements-export.in").read_text().splitlines()
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    exporters = [
        step["with"]
        for job in jobs.values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
    ]
    assert exporters
    assert all(
        exporter.get("version-file") == "container/requirements-export.txt"
        for exporter in exporters
    )
    assert all("version" not in exporter for exporter in exporters)


def test_container_build_lock_preserves_declared_backends():
    root = WORKFLOW.parents[2]
    declared = {
        re.split(r"[<>=!~\[]", line, maxsplit=1)[0].strip().lower()
        for line in (root / "container/requirements-build.in").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    locked = {
        line.split("==", maxsplit=1)[0].lower()
        for line in (root / "container/requirements-build.txt").read_text().splitlines()
        if "==" in line and not line.lstrip().startswith("#")
    }
    assert declared <= locked, f"Build lock omitted declared backends: {declared - locked}"


def test_only_superseded_pull_request_checks_share_cancellation_scope():
    concurrency = yaml.safe_load(WORKFLOW.read_text())["concurrency"]

    def settings(event, run_id, number=None):
        context = {"github.workflow": "Checks", "github.event_name": event,
                   "github.event.pull_request.number": number, "github.run_id": run_id}
        group = re.sub(r"\$\{\{.*?\}\}",
                       lambda match: str(_workflow_expression(match.group(), context)),
                       concurrency["group"])
        return group, _workflow_expression(concurrency["cancel-in-progress"], context)

    first, cancel = settings("pull_request", 100, 61)
    assert cancel is True
    assert first == settings("pull_request", 101, 61)[0]
    assert first != settings("pull_request", 101, 62)[0]
    for event in ("push", "workflow_dispatch"):
        group, cancel = settings(event, 100)
        assert cancel is False
        assert group != first
        assert group != settings(event, 101)[0]


@pytest.mark.parametrize("scope_result", RESULTS)
@pytest.mark.parametrize("scope_run,reason", [("false", "documentation-only"), ("false", ""), ("", "documentation-only")])
@pytest.mark.parametrize("child_result", RESULTS)
def test_docs_gate_requires_proven_classification_and_exact_skips(scope_result, scope_run, reason, child_result):
    gate = yaml.safe_load(WORKFLOW.read_text())["jobs"]["python"]
    step = next(step for step in gate["steps"] if step.get("name") == "Verify required checks")
    result = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        env={**os.environ, "SCOPE_RESULT": scope_result, "SCOPE_RUN": scope_run, "SCOPE_REASON": reason,
             "SCOPE_WORKER_RUN": "false", "SCOPE_WORKER_REASON": "documentation-only",
             "PYTHON_RESULT": child_result, "NODE_RESULT": child_result, "CONTAINER_RESULT": child_result,
             "WORKER_RESULT": child_result, "PUBLIC_REPOSITORY": "true"}, capture_output=True)
    assert (result.returncode == 0) is (scope_result == "success" and scope_run == "false" and reason == "documentation-only" and child_result == "skipped")


def test_all_expensive_jobs_require_scope_and_preserve_readme_build_input():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    for name in ("python_checks", "node_checks", "container", "worker_profile"):
        job = workflow["jobs"][name]
        assert job["needs"] == "scope"
        assert "needs.scope.outputs.run != 'false'" in job["if"]
        assert "needs.scope.outputs.reason != 'documentation-only'" in job["if"]
    assert "needs.scope.outputs.worker_run != 'false'" in workflow["jobs"]["worker_profile"]["if"]
    scope = workflow["jobs"]["scope"]
    assert scope["steps"][-1]["run"] == 'python3 scripts/change_scope.py --require-path README.md --documentation-paths-json \'["GOVERNANCE.md", "ROADMAP.md"]\''


def _gate_environment(**overrides):
    environment = {
        "SCOPE_RESULT": "success",
        "SCOPE_RUN": "true",
        "SCOPE_REASON": "non-documentation-change",
        "SCOPE_WORKER_RUN": "true",
        "SCOPE_WORKER_REASON": "worker-input-change",
        "PYTHON_RESULT": "success",
        "NODE_RESULT": "success",
        "CONTAINER_RESULT": "success",
        "WORKER_RESULT": "success",
        "PUBLIC_REPOSITORY": "true",
    }
    environment.update(overrides)
    return {**os.environ, **environment}


def _run_gate(environment):
    step = next(
        step
        for step in yaml.safe_load(WORKFLOW.read_text())["jobs"]["python"]["steps"]
        if step.get("name") == "Verify required checks"
    )
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("worker_result", RESULTS)
def test_a_provider_that_was_required_to_run_must_succeed(worker_result):
    result = _run_gate(_gate_environment(WORKER_RESULT=worker_result))
    assert (result.returncode == 0) is (worker_result == "success")
    if worker_result != "success":
        assert "Worker=" in result.stderr


@pytest.mark.parametrize("worker_result", RESULTS)
@pytest.mark.parametrize("reason", ["worker-inputs-unchanged", ""])
def test_only_the_proven_unchanged_inputs_skip_is_accepted(worker_result, reason):
    result = _run_gate(
        _gate_environment(
            SCOPE_WORKER_RUN="false",
            SCOPE_WORKER_REASON=reason,
            WORKER_RESULT=worker_result,
        )
    )
    expected = reason == "worker-inputs-unchanged" and worker_result == "skipped"
    assert (result.returncode == 0) is expected
    if expected:
        assert "required result skipped (worker-inputs-unchanged)" in result.stdout


@pytest.mark.parametrize("worker_run", ["", "yes", "TRUE"])
def test_an_unrecognized_provider_classification_reddens_the_gate(worker_run):
    result = _run_gate(_gate_environment(SCOPE_WORKER_RUN=worker_run))
    assert result.returncode != 0
    assert "Invalid qualified-provider classification" in result.stderr


def test_the_documentation_skip_cannot_be_reused_as_an_inputs_skip():
    result = _run_gate(
        _gate_environment(
            SCOPE_RUN="true",
            SCOPE_REASON="non-documentation-change",
            SCOPE_WORKER_RUN="false",
            SCOPE_WORKER_REASON="documentation-only",
            WORKER_RESULT="skipped",
        )
    )
    assert result.returncode != 0


def test_declared_provider_inputs_cover_every_path_the_job_reads():
    root = WORKFLOW.parents[2]
    spec = importlib.util.spec_from_file_location(
        "change_scope", root / "scripts/change_scope.py"
    )
    scope = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scope)
    covered = scope.WORKER_PROFILE_INPUTS

    def declared(path):
        return any(
            path == entry or (entry.endswith("/") and path.startswith(entry))
            for entry in covered
        )

    source = (root / "scripts/worker_profile.py").read_text()
    assert declared("security/worker-profile/profile.json"), "the pin directory is an input"
    for script in re.findall(r'ROOT / "scripts/([^"]+)"', source):
        assert declared(f"scripts/{script}"), f"{script} is read but not declared"
    for module in re.findall(r'for module in \(([^)]*)\)', source)[0].split(","):
        name = module.strip().strip('"')
        assert declared(f"deploy/{name}/relay.mjs"), f"deploy/{name} is read but not declared"

    job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["worker_profile"]
    assert declared(".github/workflows/checks.yml"), "the job's own definition is an input"
    assert any("uv sync --locked" in step.get("run", "") for step in job["steps"])
    for name in ("pyproject.toml", "uv.lock"):
        assert declared(name), f"{name} resolves the job's environment but is not declared"
    for step in job["steps"]:
        version_file = (step.get("with") or {}).get("version-file")
        if version_file:
            assert declared(version_file), f"{version_file} pins uv but is not declared"
