"""CI builds the viewer bundle once per run, and no job tests another one.

A job that needs the viewer takes it from the run's ``viewer`` job. Two mistakes would go unseen: a job that
runs on the committed bundle, and a job skipped because ``viewer`` failed, which a required check counts as
passed. The scripts of the composite actions are taken from the YAML and run with bash.
"""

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

BUILD = "./.github/actions/viewer-build"
USE = "./.github/actions/viewer-bundle"
BUNDLE = "src/ada/visit/rendering/resources/index.zip"
STAMP = f"{BUNDLE}.inputs"

#: What runs on the viewer. With the bundle deleted, every other job passes.
USERS = {
    "pr-tests.yml": {"test", "test-macos", "browser-shard", "conda-package", "docs-image"},
    "test.yml": {"test-core", "test-full"},
    "macos-tests.yml": {"test"},
    "ci-pages.yml": {"build"},
}


def _jobs(workflow: str) -> dict:
    return yaml.safe_load((REPO / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))["jobs"]


def _steps(action: str) -> list[dict]:
    return yaml.safe_load((REPO / action / "action.yml").read_text(encoding="utf-8"))["runs"]["steps"]


def _uses(job: dict) -> list[str]:
    return [step.get("uses", "") for step in job.get("steps", [])]


def _needs(job: dict) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


@pytest.mark.parametrize("workflow", USERS)
def test_one_job_builds_the_viewer(workflow):
    jobs = _jobs(workflow)
    assert [name for name, job in jobs.items() if BUILD in _uses(job)] == ["viewer"]
    # The name of the check, and nothing that could skip it.
    assert not {"name", "if", "needs"} & set(jobs["viewer"])
    assert not any("wbuild" in step.get("run", "") for job in jobs.values() for step in job.get("steps", []))


@pytest.mark.parametrize("workflow", USERS)
def test_the_jobs_that_need_the_viewer_take_it_from_the_run(workflow):
    jobs = _jobs(workflow)
    assert {name for name, job in jobs.items() if USE in _uses(job)} == USERS[workflow]
    assert {name for name, job in jobs.items() if "viewer" in _needs(job)} == USERS[workflow]


@pytest.mark.parametrize("workflow, name", [(w, n) for w in USERS for n in sorted(USERS[w])])
def test_a_failed_viewer_job_does_not_skip_them(workflow, name):
    job = _jobs(workflow)[name]
    # A status function in `if` replaces the implied success(), which skips the job when `viewer` failed.
    condition = job["if"].removeprefix("${{").removesuffix("}}").strip()
    assert condition == "!cancelled()" or condition.startswith("!cancelled() && ")
    assert "needs.viewer" not in condition

    # Before anything that could use the viewer; only the scope of the job may leave it out.
    steps = job["steps"]
    at = _uses(job).index(USE)
    assert not steps[at].get("continue-on-error")
    before = [step for step in steps[:at] if not step.get("uses", "").startswith("actions/checkout@")]
    if "if" in steps[at]:
        assert before == [next(step for step in steps if step.get("id") == "scope")]
        assert steps[at]["if"].startswith("steps.scope.outputs.")
        assert all(step.get("if", "").startswith(steps[at]["if"]) for step in steps[at + 1 :])
    else:
        assert [step.get("id") for step in before] in ([], ["started"])


def test_the_checks_of_a_pull_request_keep_their_names():
    names = {job.get("name", key) for key, job in _jobs("pr-tests.yml").items()}
    assert {
        "viewer",
        "test",
        "test (macos-latest)",
        "Browser tests (Playwright)",
        "Conda package (feedstock recipe)",
        "docs-image",
        "Viewer bundle is up to date",
    } <= names


def test_the_release_builds_from_no_cache():
    assert BUILD not in _uses(_jobs("release-on-new-tag.yaml")["pypi"])


RELEASE = "tag-on-pr-merge.yaml"


def _release() -> dict:
    return yaml.safe_load((REPO / ".github" / "workflows" / RELEASE).read_text(encoding="utf-8"))


def test_the_job_that_runs_npm_before_a_release_can_write_nothing():
    workflow = _release()
    assert workflow["permissions"] == {}
    builders = [name for name, job in workflow["jobs"].items() if "wbuild" in str(job)]
    assert builders == ["viewer"]
    for name, rights in (
        ("viewer", {"contents": "read", "pull-requests": "read"}),
        ("trial", {"contents": "read"}),
    ):
        job = workflow["jobs"][name]
        assert job["permissions"] == rights
        # The label is read with the token, in a step of its own ahead of everything the build brings in.
        asks = [i for i, step in enumerate(job["steps"]) if "github.token" in str(step)]
        assert asks == ([1] if name == "viewer" else [])
        assert "secrets." not in str(job) and "env" not in job and "env" not in workflow
        checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
        assert checkout["with"]["persist-credentials"] is False


def test_the_viewer_of_a_release_comes_from_no_cache_and_is_checked():
    steps = _release()["jobs"]["viewer"]["steps"]
    assert not any(use.startswith("actions/cache") or use == BUILD for use in _uses({"steps": steps}))
    build = next(s for s in steps if "wbuild" in s.get("run", ""))
    check = next(s for s in steps if "check_bundle_provenance.py" in s.get("run", ""))
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert build["run"].index("rm -f") < build["run"].index("wbuild")
    assert "bundle_inputs.py check --built" in check["run"]
    assert steps.index(build) < steps.index(check) < steps.index(upload)
    assert build["if"] == check["if"] == upload["if"]


def test_the_viewer_is_committed_before_the_tag_and_a_failure_stops_both():
    tag = _release()["jobs"]["tag"]
    assert _needs(tag) == ["viewer"]
    assert not any(function in tag["if"] for function in ("always(", "cancelled(", "failure("))
    assert not any("continue-on-error" in step for step in tag["steps"])
    commit = next(i for i, s in enumerate(tag["steps"]) if "release_viewer.py commit" in s.get("run", ""))
    deputy = next(i for i, u in enumerate(_uses(tag)) if u.startswith("Krande/deputy@"))
    assert commit < deputy and "if" not in tag["steps"][deputy]


def test_one_decision_whether_main_gets_a_viewer():
    jobs = _release()["jobs"]
    viewer, tag = jobs["viewer"], jobs["tag"]
    decide = viewer["steps"][1]
    assert "release_viewer.py decide" in decide["run"] and "if" not in decide
    assert viewer["outputs"] == {
        "built": f"${{{{ steps.{decide['id']}.outputs.build }}}}",
        "skip": f"${{{{ steps.{decide['id']}.outputs.skip }}}}",
    }
    # Everything after it, but for the word on a failure, runs for a build only.
    assert {step["if"] for step in viewer["steps"][2:]} == {
        f"steps.{decide['id']}.outputs.build == 'true'",
        "failure()",
    }
    # Without an answer the viewer is committed; one of the two steps always runs before deputy.
    runs = [step.get("run", "") for step in tag["steps"]]
    commit = next(i for i, run in enumerate(runs) if "release_viewer.py commit" in run)
    guard = next(i for i, run in enumerate(runs) if "release_viewer.py guard" in run)
    deputy = next(i for i, use in enumerate(_uses(tag)) if use.startswith("Krande/deputy@"))
    assert commit < guard < deputy
    assert tag["steps"][commit]["if"] == "needs.viewer.outputs.skip != 'true'"
    assert tag["steps"][guard]["if"] == "needs.viewer.outputs.skip == 'true'"


def test_a_trial_always_builds():
    decide = _release()["jobs"]["viewer"]["steps"][1]["run"]
    assert decide.endswith("decide ${{ (github.event_name == 'pull_request' || inputs.dry_run) && '--trial' || '' }}")


def test_a_trial_neither_pushes_nor_releases():
    jobs = _release()["jobs"]
    assert "pull_request" not in jobs["tag"]["if"] and "!inputs.dry_run" in jobs["tag"]["if"]
    trial = jobs["trial"]
    assert not any("--push" in step.get("run", "") for step in trial["steps"])
    deputy = [step for step in trial["steps"] if step.get("uses", "").startswith("Krande/deputy@")]
    assert [step["with"]["args"] for step in deputy] == ["--help"]
    assert {step["uses"] for step in deputy} <= set(_uses(jobs["tag"]))


def test_a_waiting_release_is_not_thrown_out_by_the_commits_of_a_running_one():
    workflow = _release()
    assert workflow["concurrency"]["queue"] == "max"
    assert workflow["concurrency"]["cancel-in-progress"] is False
    script = (REPO / "scripts/packaging/release_viewer.py").read_text(encoding="utf-8")
    assert 'AUTHOR = "adapy-bundle-bot"' in script
    for author in ("semantic-release", "adapy-bundle-bot"):
        assert f"github.event.head_commit.author.name != '{author}'" in workflow["jobs"]["viewer"]["if"]


def test_the_builds_are_checked_strictly():
    # Without --built a branch passes with a viewer of other sources.
    for action in (BUILD, USE):
        checks = [s["run"] for s in _steps(action) if "bundle_inputs.py check" in s.get("run", "")]
        assert checks and all("bundle_inputs.py check --built" in run for run in checks)


def test_a_cached_bundle_is_found_by_its_inputs_only_and_checked_like_a_built_one():
    steps = _steps(BUILD)
    restore = next(s for s in steps if s.get("uses", "").startswith("actions/cache/restore@"))
    save = next(s for s in steps if s.get("uses", "").startswith("actions/cache/save@"))
    assert set(restore["with"]) == {"path", "key"}
    assert restore["with"] == save["with"]
    assert restore["with"]["key"] == "viewer-bundle-${{ steps.inputs.outputs.hash }}"

    check = next(s for s in steps if "bundle_inputs.py check" in s.get("run", ""))
    assert "if" not in check and "check_bundle_provenance.py" in check["run"]
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert steps.index(check) < steps.index(save) < steps.index(upload)
    assert upload["with"]["path"].split() == restore["with"]["path"].split() == [BUNDLE, STAMP]


# --- the scripts of the actions ------------------------------------------------------------------

_needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or not all(shutil.which(t) for t in ("bash", "git", "python3")),
    reason="needs a POSIX shell, git and python3",
)


def _run(script: str, cwd: pathlib.Path, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=cwd,
        env={**os.environ, "RUNNER_OS": "Linux", **env},
        capture_output=True,
        text=True,
    )


def _put(root: pathlib.Path, path: str, text: str):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


@pytest.fixture
def checkout(tmp_path):
    """A checkout with a committed, up-to-date bundle."""
    root = tmp_path / "checkout"
    _put(root, "deploy/Dockerfile.viewer", "ARG ADACPP_BASE_IMAGE=example/base:1\nARG ADACPP_RENDER_REF=abc\n")
    _put(root, "src/frontend/src/App.tsx", "export const A = 1;\n")
    _put(root, BUNDLE, "committed")
    (root / "scripts/packaging").mkdir(parents=True)
    shutil.copy(REPO / "scripts/packaging/bundle_inputs.py", root / "scripts/packaging")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    _stamp(root)
    return root


def _stamp(root: pathlib.Path):
    subprocess.run([sys.executable, "scripts/packaging/bundle_inputs.py", "write"], cwd=root, check=True)


@_needs_bash
@pytest.mark.parametrize("downloaded", ["good", "missing", "no stamp", "stale", "changed"])
def test_only_the_viewer_of_the_checkout_is_accepted(checkout, downloaded):
    # What the `viewer` job uploaded: another build of the same inputs, with its stamp.
    if downloaded == "stale":
        _put(checkout, "src/frontend/src/App.tsx", "export const A = 2;\n")
    _put(checkout, BUNDLE, "built")
    _stamp(checkout)
    artifact = {path: (checkout / path).read_text() for path in (BUNDLE, STAMP)}
    if downloaded == "stale":
        _put(checkout, "src/frontend/src/App.tsx", "export const A = 1;\n")
    elif downloaded == "changed":
        artifact[BUNDLE] += "!"
    elif downloaded == "no stamp":
        del artifact[STAMP]
    elif downloaded == "missing":
        artifact = {}

    remove, download, check = _steps(USE)
    assert _run(remove["run"], checkout).returncode == 0
    assert not (checkout / BUNDLE).exists() and not (checkout / STAMP).exists()
    assert download["with"] == {"name": "viewer-bundle", "path": str(pathlib.PurePosixPath(BUNDLE).parent)}
    for path, text in artifact.items():
        _put(checkout, path, text)
    result = _run(check["run"], checkout)

    assert (result.returncode == 0) == (downloaded == "good"), result.stdout + result.stderr


@_needs_bash
def test_the_build_starts_without_the_committed_bundle(checkout, tmp_path):
    stamped = next(line for line in (checkout / STAMP).read_text().splitlines() if line.startswith("inputs-sha256 "))
    output = tmp_path / "output"

    result = _run(_steps(BUILD)[0]["run"], checkout, GITHUB_OUTPUT=str(output))

    assert result.returncode == 0, result.stderr
    assert output.read_text() == f"hash={stamped.split()[1]}\n"
    assert not (checkout / BUNDLE).exists() and not (checkout / STAMP).exists()


# --- the package build gets the viewer, whatever git makes of it ------------------------------------


def _feedstock(tmp_path: pathlib.Path) -> str:
    """A git repository with what feedstock_build.sh reads and runs of the real feedstock; its url."""
    root = tmp_path / "feedstock"
    _put(root, ".scripts/run_docker_build.sh", 'docker run -v "${FEEDSTOCK_ROOT}":/home/feedstock_root:rw image\n')
    _put(
        root,
        "recipe/recipe.yaml",
        'context:\n  version: "1.0.0"\n\nsource:\n  url: https://x/y\n\nrequirements:\n  run:\n    - ada-cpp\n',
    )
    _put(root, "build-locally.py", "")
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "feedstock"], check=True)
    return root.as_uri()


@_needs_bash
@pytest.mark.skipif(
    not sys.platform.startswith("linux") or shutil.which("rsync") is None, reason="needs GNU/Linux and rsync"
)
@pytest.mark.parametrize("state", ["tracked", "untracked", "ignored", "missing"])
def test_the_package_build_gets_the_viewer(checkout, tmp_path, state):
    for script in ("feedstock_build.sh", "localise_feedstock_recipe.py"):
        shutil.copy(REPO / "scripts/packaging" / script, checkout / "scripts/packaging")
    _put(checkout, "pyproject.toml", '[project]\nversion = "1.0.1"\n')
    _put(checkout, "pixi.toml", 'ada-cpp = ">=2.1.0,<2.2"  # release-watch: adacpp\n')
    _put(checkout, ".gitignore", "junk\n")
    _put(checkout, "junk", "")
    if state in ("untracked", "ignored"):
        subprocess.run(["git", "-C", str(checkout), "rm", "-q", "--cached", BUNDLE], check=True)
    if state == "ignored":
        _put(checkout, f"{pathlib.PurePosixPath(BUNDLE).parent}/.gitignore", "*\n")
    if state == "missing":
        (checkout / BUNDLE).unlink()
    _put(checkout, "src/frontend/src/App.tsx", "export const A = 3;\n")  # the working tree, not the index
    env = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"url.{_feedstock(tmp_path)}.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/conda-forge/ada-py-feedstock.git",
    }

    result = _run('scripts/packaging/feedstock_build.sh "$WORK"', checkout, WORK=str(tmp_path / "work"), **env)

    if state == "missing":
        assert result.returncode != 0 and "wbuild" in result.stderr
        return
    assert result.returncode == 0, result.stdout + result.stderr
    copied = tmp_path / "work/ada-py-feedstock/adapy-src"
    assert (copied / BUNDLE).read_text() == "committed"
    assert (copied / STAMP).is_file()
    assert (copied / "src/frontend/src/App.tsx").read_text() == "export const A = 3;\n"
    assert not (copied / "junk").exists()
    # rattler-build leaves out ignored files on its own.
    recipe = (copied.parent / "recipe/recipe.yaml").read_text()
    assert "use_gitignore: false" in recipe
    assert "    - ada-cpp >=2.1.0,<2.2\n" in recipe
