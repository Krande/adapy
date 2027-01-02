"""macOS in CI: a pull request runs it only when needed; a release always does.

Branch protection requires a check named ``test (macos-latest)``, so pr-tests.yml must keep a job of that
name, skipped when not needed. The script that decides is .github/scripts/pr_scope.py; those that report and re-run
are taken from the YAML and run with bash, with a stub ``gh``.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
if not (REPO / "pyproject.toml").is_file():
    pytest.skip("checks the repository's .github/ workflows", allow_module_level=True)

yaml = pytest.importorskip("yaml")

CHECK = "test (macos-latest)"


def _load(workflow: str) -> dict:
    return yaml.safe_load((REPO / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))


PR = _load("pr-tests.yml")["jobs"]
MACOS = _load("macos-tests.yml")["jobs"]
RELEASE = _load("release-on-new-tag.yaml")["jobs"]
RETRY = _load("macos-retry.yml")


def _needs_bash(*tools: str):
    missing = [t for t in ("bash", *tools) if shutil.which(t) is None]
    return pytest.mark.skipif(sys.platform == "win32" or bool(missing), reason=f"needs a POSIX shell and {tools}")


def _bash(script: str, cwd: pathlib.Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
    )


def test_pull_requests_have_the_required_check():
    assert PR["test-macos"]["name"] == CHECK
    for name, job in PR.items():
        matrix = job.get("strategy", {}).get("matrix", {})
        runners = matrix.get("os", []) + [e.get("os", "") for e in matrix.get("include", [])]
        assert not any("macos" in runner for runner in runners), f"matrix of {name}"
    assert [job.get("name") for job in PR.values()].count(CHECK) == 1


def test_macos_is_skipped_only_when_the_scope_says_so():
    job = PR["test-macos"]
    assert job["needs"] == ["macos-scope", "viewer"]
    assert job["if"] == "${{ !cancelled() && needs.macos-scope.outputs.run != 'false' }}"
    assert job["runs-on"] == "macos-latest"


def test_both_macos_jobs_run_the_same_steps():
    started, *steps = MACOS["test"]["steps"]
    assert started["id"] == "started"
    pr_steps = [dict(s) for s in PR["test-macos"]["steps"]]
    assert pr_steps[0].pop("with") == {"ref": "${{ github.event.pull_request.head.sha || github.ref }}"}
    assert steps == pr_steps
    assert MACOS["test"]["name"] == CHECK
    assert MACOS["test"]["defaults"] == PR["test-macos"]["defaults"]


def test_publishing_waits_for_macos():
    calling = [name for name, job in RELEASE.items() if job.get("uses") == "./.github/workflows/macos-tests.yml"]
    assert calling == ["macos"]
    assert RELEASE["pypi"]["needs"] == ["macos", "packages"]
    # No status function, which would publish after a failure too.
    assert RELEASE["pypi"]["if"] == "startsWith(github.ref, 'refs/tags/')"


def test_the_source_archive_does_not_wait_for_macos():
    waits, seen = ["archive"], set()
    while waits:
        name = waits.pop()
        seen.add(name)
        needs = RELEASE[name].get("needs", [])
        waits += [needs] if isinstance(needs, str) else needs
    assert seen == {"archive", "packages", "viewer"}


def test_retry_watches_both_workflows():
    # PyYAML reads the key `on` as True.
    watched = RETRY[True]["workflow_run"]["workflows"]
    assert set(watched) == {_load(f)["name"] for f in ("macos-tests.yml", "release-on-new-tag.yaml")}


# --- the scope script -----------------------------------------------------------------------------


def _git(cwd: pathlib.Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _write(root: pathlib.Path, path: str, text: str):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    "path, text, expected",
    [
        ("docs/index.md", "About macOS.\n", "false"),
        ("src/pkg/mod.py", "x = 2\n", "false"),
        ("tests/test_macos_names.py", "x = 2\n", "false"),  # only the file name says it
        ("pixi.lock", "version: 2\n", "true"),
        (".github/workflows/some.yml", "name: some\n", "true"),
        ("src/pkg/mod.py", "import sys\nis_mac = sys.platform\n", "true"),
        ("scripts/run.sh", 'test "$(uname)" = Darwin\n', "true"),
        (None, None, "true"),  # the base commit is unknown, so git diff fails
    ],
)
def test_scope_script(tmp_path, path, text, expected):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _write(repo, "src/pkg/mod.py", "x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    if path is None:
        base = "0" * 40
    else:
        _write(repo, path, text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "change")

    output = tmp_path / "output"
    env = {**os.environ, "BASE_SHA": base, "GITHUB_OUTPUT": str(output)}
    script = [sys.executable, str(REPO / ".github" / "scripts" / "pr_scope.py"), "test-macos"]
    result = subprocess.run(script, cwd=repo, env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert output.read_text().split() == [f"run={expected}"], result.stdout


# --- report and retry, against a stub gh ----------------------------------------------------------

_STUB_GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$GH_LOG"
[ "$1 $2" != "${GH_FAIL:-}" ] || exit 1
[ "$1" = api ] || exit 0
filter=
previous=
for arg; do
  [ "$previous" != --jq ] || filter="$arg"
  previous="$arg"
done
# Like gh: print what the API answers, through the --jq filter if there is one.
if [ -n "$filter" ]; then
  jq -r "$filter" <<< "${GH_API_OUTPUT:-[]}"
else
  printf '%s' "${GH_API_OUTPUT:-}"
fi
"""


def _run_with_gh(script: str, tmp_path: pathlib.Path, env: dict):
    """Run the script with the stub gh; return the result and the gh commands (first two words)."""
    gh = tmp_path / "gh"
    gh.write_text(_STUB_GH, encoding="utf-8")
    gh.chmod(0o755)
    log = tmp_path / "gh.log"
    log.write_text("")
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "GH_LOG": str(log), "REPO": "o/r", **env}
    result = _bash(script, tmp_path, env)
    logged = log.read_text()
    calls = [" ".join(line.split()[:2]) for line in logged.splitlines() if line.startswith(("api ", "issue ", "run "))]
    return result, calls, logged


def _issues(*numbered_refs: tuple[int, str]) -> str:
    """What the API lists: (number, ref) of the open issues."""
    return json.dumps([{"number": n, "title": f"macOS tests have not passed on {ref}"} for n, ref in numbered_refs])


def _report(tmp_path, ref: str, result: str, issues: str, started="true", attempt="1", **env):
    """Run the report script for a ref; return the result, the gh issue commands and everything gh was given."""
    env |= {"RESULT": result, "STARTED": started, "RUN_ATTEMPT": attempt, "GH_API_OUTPUT": issues}
    env |= {"REF": ref, "REF_NAME": ref.split("/", 2)[2], "SHA": "abc", "RUN_URL": "https://example.com/run"}
    proc, calls, logged = _run_with_gh(MACOS["report"]["steps"][0]["run"], tmp_path, env)
    assert proc.returncode == 0, proc.stderr
    issue_calls = [line for line in logged.splitlines() if line.startswith("issue ")]
    return proc, issue_calls, logged


MAIN = "refs/heads/main"
TAG = "refs/tags/v1.2.3"


@_needs_bash("jq")
@pytest.mark.parametrize(
    "result, started, attempt, existing, expected",
    [
        ("success", "true", "1", True, "issue close 7"),
        ("success", "true", "1", False, None),
        ("failure", "true", "1", False, "issue create"),
        ("cancelled", "true", "1", True, "issue comment 7"),  # timed out
        ("cancelled", "", "1", False, None),  # no runner: left to the re-run
        ("cancelled", "", "2", False, "issue create"),
        ("failure", "", "3", True, "issue comment 7"),
    ],
)
def test_report(tmp_path, result, started, attempt, existing, expected):
    issues = _issues((5, "main"), *([(7, "v1.2.3")] if existing else []))

    proc, calls, logged = _report(tmp_path, TAG, result, issues, started=started, attempt=attempt)

    if expected is None:
        assert calls == []
        assert ("::warning::" in proc.stdout) == (result != "success")
        return
    assert len(calls) == 1 and calls[0].startswith(f"{expected} "), calls
    if result != "success":
        assert "v1.2.3 is not on PyPI" in logged
        assert "closes itself once a re-run passes" in logged
        assert ("nothing was tested" in logged) == (not started)


@_needs_bash("jq")
def test_a_pass_on_main_leaves_the_issue_of_a_tag(tmp_path):
    _, calls, _ = _report(tmp_path, MAIN, "success", _issues((7, "v1.2.3")))
    assert calls == []

    _, calls, _ = _report(tmp_path, MAIN, "success", _issues((7, "v1.2.3"), (5, "main")))
    assert len(calls) == 1 and calls[0].startswith("issue close 5 "), calls


@_needs_bash("jq")
def test_report_on_main_names_the_ref_in_the_title(tmp_path):
    _, calls, logged = _report(tmp_path, MAIN, "failure", _issues((7, "v1.2.3")))

    assert calls[0].startswith("issue create --repo o/r --title macOS tests have not passed on main ")
    assert "closes itself" not in logged


@_needs_bash("jq")
@pytest.mark.parametrize("failing", ["api --method", "issue close"])
def test_report_of_a_pass_never_fails(tmp_path, failing):
    proc, _, _ = _report(tmp_path, MAIN, "success", _issues((5, "main")), GH_FAIL=failing)

    assert "::warning::" in proc.stdout


@_needs_bash("jq")
@pytest.mark.parametrize(
    "name, steps, conclusion, reruns",
    [
        (CHECK, [], "cancelled", True),
        (f"macos / {CHECK}", [], "cancelled", True),
        (CHECK, [{"name": "Runs Tests"}], "failure", False),
        (CHECK, [{"name": "Runs Tests"}], "success", False),
        ("Publish to PyPI", [], "skipped", False),
    ],
)
def test_retry(tmp_path, name, steps, conclusion, reruns):
    jobs = {"jobs": [{"name": name, "steps": steps, "conclusion": conclusion}]}
    env = {"RUN_ID": "42", "GH_API_OUTPUT": json.dumps(jobs)}

    proc, calls, logged = _run_with_gh(RETRY["jobs"]["retry"]["steps"][0]["run"], tmp_path, env)

    assert proc.returncode == 0, proc.stderr
    assert ("run rerun 42 --repo o/r" in logged.splitlines()) == reruns


@_needs_bash("jq")
def test_retry_fails_when_the_rerun_fails(tmp_path):
    jobs = {"jobs": [{"name": CHECK, "steps": [], "conclusion": "cancelled"}]}
    env = {"RUN_ID": "42", "GH_API_OUTPUT": json.dumps(jobs), "GH_FAIL": "run rerun"}

    proc, _, _ = _run_with_gh(RETRY["jobs"]["retry"]["steps"][0]["run"], tmp_path, env)

    assert proc.returncode != 0
