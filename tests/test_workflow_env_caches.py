"""main saves the environment caches the Windows and macOS test jobs restore.

A cache is found by the pixi version and the environments (among others), so an entry in env-caches.yml
that differs from the job in pr-tests.yml or macos-tests.yml is never found: nothing fails, every run just
installs from scratch again.
"""

import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
if not (REPO / "pyproject.toml").is_file():
    pytest.skip("checks the repository's .github/ workflows", allow_module_level=True)

yaml = pytest.importorskip("yaml")

READERS = ("pr-tests.yml", "macos-tests.yml")


def _installs(workflow: str):
    """(runner, step inputs) of every setup-pixi step, one per runner and matrix entry."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))["jobs"]
    for job in jobs.values():
        matrix = job.get("strategy", {}).get("matrix", {})
        entries = matrix.get("include") or [{"os": os} for os in matrix.get("os", [job["runs-on"]])]
        for step in job.get("steps", []):
            if not step.get("uses", "").startswith("prefix-dev/setup-pixi@"):
                continue
            if step["with"].get("run-install") is False:  # pixi alone: no environment, so no cache
                continue
            for entry in entries:
                inputs = dict(step["with"])
                if inputs["environments"] == "${{ matrix.environments }}":
                    inputs["environments"] = entry["environments"]
                yield entry.get("os", job["runs-on"]), step["uses"], inputs


def _key(install):
    runner, action, inputs = install
    return runner, action, inputs["pixi-version"], " ".join(inputs["environments"].split())


def test_main_saves_what_the_windows_and_macos_jobs_restore():
    wanted = {_key(i) for w in READERS for i in _installs(w) if not i[0].startswith("ubuntu")}
    assert wanted
    assert {_key(i) for i in _installs("env-caches.yml")} == wanted


def test_test_workflows_only_read_caches():
    assert all(inputs.get("cache-write") is False for w in READERS for _, _, inputs in _installs(w))
