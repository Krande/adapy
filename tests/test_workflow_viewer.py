"""CI builds the viewer bundle once per run, and no job tests another one.

A job that needs the viewer takes it from the run's ``viewer`` job. Two mistakes would go unseen: a job that
runs on the committed bundle, and a job skipped because ``viewer`` failed, which a required check counts as
passed. The scripts of the composite actions are taken from the YAML and run with bash.
"""

import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
if not (REPO / "pyproject.toml").is_file():
    pytest.skip("checks the repository's .github/ workflows", allow_module_level=True)

yaml = pytest.importorskip("yaml")

BUILD = "./.github/actions/viewer-build"
USE = "./.github/actions/viewer-bundle"
FRESH = "./.github/actions/viewer-from-sources"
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


# --- what is published ------------------------------------------------------------------------------

PUBLISH = "release-on-new-tag.yaml"
IMAGES = "publish-image.yaml"
ONLY_ON_A_TAG = "startsWith(github.ref, 'refs/tags/')"


def _workflow(name: str) -> dict:
    return yaml.safe_load((REPO / ".github" / "workflows" / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "workflow, builder, users", [(PUBLISH, "viewer", {"packages"}), (IMAGES, "viewer-bundle", {"docs"})]
)
def test_what_is_published_has_a_viewer_built_from_the_tag(workflow, builder, users):
    jobs = _jobs(workflow)
    assert [name for name, job in jobs.items() if FRESH in _uses(job)] == [builder]
    assert not any(BUILD in _uses(job) for job in jobs.values())
    assert {name for name, job in jobs.items() if USE in _uses(job)} == users
    for name in users:
        # Without `if` a failed build stops the job, and the run is red.
        assert _needs(jobs[name]) == [builder] and "if" not in jobs[name]
        # The macOS tests of a release upload `viewer-bundle`, maybe from a cache, in the same run.
        (use,) = [step for step in jobs[name]["steps"] if step.get("uses") == USE]
        assert use["with"] == {"artifact": "release-viewer"}


@pytest.mark.parametrize("workflow, builder", [(PUBLISH, "viewer"), (IMAGES, "viewer-bundle")])
def test_the_job_that_runs_npm_can_only_read(workflow, builder):
    job = _jobs(workflow)[builder]
    assert job["permissions"] == {"contents": "read"}
    assert "secrets." not in str(job) and "github.token" not in str(job)
    checkout, build = job["steps"]
    assert checkout["with"]["persist-credentials"] is False and "with" not in build


def test_one_job_of_a_release_can_write_and_it_runs_one_script():
    workflow = _workflow(PUBLISH)
    jobs = workflow["jobs"]
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow[True]) == {"workflow_dispatch", "push"}  # PyYAML reads `on` as True
    assert {name: job["permissions"] for name, job in jobs.items() if "permissions" in job} == {
        "macos": {"contents": "read", "issues": "write"},
        "viewer": {"contents": "read"},
        "packages": {"contents": "read"},
        "archive": {"contents": "write"},
    }
    archive = jobs["archive"]
    assert archive["if"] == ONLY_ON_A_TAG and "env" not in archive and "env" not in workflow
    assert [use.split("@")[0] for use in _uses(archive)] == ["actions/checkout", "actions/download-artifact", ""]
    assert archive["steps"][0]["with"] == {"persist-credentials": False}
    (run,) = [step for step in archive["steps"] if "run" in step]
    assert run["run"].startswith("python3 scripts/packaging/attach_archive.py ") and "${{" not in run["run"]
    assert run["env"]["SHA256"] == "${{ needs.packages.outputs.sha256 }}"
    # The token and the password are in the one step that needs each.
    assert str(workflow).count("github.token") == str(workflow).count("secrets.") == 1
    assert "secrets.PYPI_API_TOKEN" in str(jobs["pypi"]["steps"][-1])


def test_the_finished_packages_are_opened_before_any_is_handed_on():
    jobs = _jobs(PUBLISH)
    steps = jobs["packages"]["steps"]
    runs = [step.get("run", "") for step in steps]
    viewer = _uses(jobs["packages"]).index(USE)
    build = next(i for i, run in enumerate(runs) if "python -m build" in run)
    archive = next(i for i, run in enumerate(runs) if "release_packages.py archive" in run)
    check = next(i for i, run in enumerate(runs) if "release_packages.py check" in run)
    uploads = [i for i, use in enumerate(_uses(jobs["packages"])) if use.startswith("actions/upload-artifact@")]
    assert viewer < build < archive < check < min(uploads)
    assert not any("if" in steps[i] or "continue-on-error" in steps[i] for i in (viewer, build, archive, check))
    handed_on = {steps[i]["with"]["name"] for i in uploads}
    taken = {
        name: [s["with"]["name"] for s in jobs[name]["steps"] if "download-artifact" in s.get("uses", "")]
        for name in ("archive", "pypi")
    }
    assert taken == {"archive": ["release-archive"], "pypi": ["release-packages"]}
    assert handed_on == {"release-archive", "release-packages"}
    # Nothing is built where it is published.
    assert [use.split("@")[0] for use in _uses(jobs["pypi"])] == [
        "actions/download-artifact",
        "pypa/gh-action-pypi-publish",
    ]


RELEASE = "tag-on-pr-merge.yaml"


def _release() -> dict:
    return yaml.safe_load((REPO / ".github" / "workflows" / RELEASE).read_text(encoding="utf-8"))


def test_the_job_that_runs_npm_before_a_release_can_write_nothing():
    workflow = _release()
    assert workflow["permissions"] == {}
    builders = [name for name, job in workflow["jobs"].items() if FRESH in _uses(job) or "wbuild" in str(job)]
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
    steps = _steps(FRESH)
    assert not any(use.startswith("actions/cache") or use == BUILD for use in _uses({"steps": steps}))
    build = next(s for s in steps if "wbuild" in s.get("run", ""))
    check = next(s for s in steps if "check_bundle_provenance.py" in s.get("run", ""))
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert build["run"].index("rm -f") < build["run"].index("wbuild")
    assert "bundle_inputs.py check --built" in check["run"]
    assert steps.index(build) < steps.index(check) < steps.index(upload)
    assert not any("if" in step or "continue-on-error" in step for step in steps)


def test_a_release_s_viewer_has_an_artifact_name_of_its_own():
    """A called workflow shares the run's artifacts, and both uploads overwrite."""
    action = yaml.safe_load((REPO / FRESH / "action.yml").read_text(encoding="utf-8"))
    fresh = action["inputs"]["artifact"]["default"]
    cached = next(s for s in _steps(BUILD) if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert fresh != cached["with"]["name"] == _use_default()


def _use_default() -> str:
    return yaml.safe_load((REPO / USE / "action.yml").read_text(encoding="utf-8"))["inputs"]["artifact"]["default"]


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
    for action in (BUILD, USE, FRESH):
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
    assert download["with"] == {
        "name": "${{ inputs.artifact }}",
        "path": str(pathlib.PurePosixPath(BUNDLE).parent),
    }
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
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a script for GNU/Linux")
@pytest.mark.parametrize("state", ["tracked", "untracked", "ignored", "missing"])
def test_the_package_build_gets_the_viewer(checkout, tmp_path, state):
    for script in (
        "feedstock_build.sh",
        "localise_feedstock_recipe.py",
        "release_packages.py",
        "attach_archive.py",
        "check_bundle_provenance.py",
    ):
        shutil.copy(REPO / "scripts/packaging" / script, checkout / "scripts/packaging")
    _put(checkout, "pyproject.toml", '[project]\nversion = "1.0.1"\n')
    _put(checkout, "pixi.toml", 'ada-cpp = ">=2.1.0,<2.2"  # release-watch: adacpp\n')
    _put(checkout, ".gitignore", "junk\n")
    _put(checkout, "junk", "")
    git = ["git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "-c", "commit.gpgsign=false", "commit", "-qm", "start"], check=True)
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
    feedstock = tmp_path / "work/ada-py-feedstock"
    archive = feedstock / "adapy-source/adapy-1.0.1-with-viewer.tar.gz"
    with tarfile.open(archive) as tar:
        copied = {m.name.removeprefix("adapy-1.0.1/"): tar.extractfile(m).read() for m in tar if m.isreg()}
    assert copied[BUNDLE] == b"committed"
    assert STAMP in copied
    assert copied["src/frontend/src/App.tsx"] == b"export const A = 3;\n"
    assert "junk" not in copied
    # By address and checksum, as conda-forge takes the archive of a release.
    recipe = (feedstock / "recipe/recipe.yaml").read_text()
    assert "url: file:///home/feedstock_root/adapy-source/adapy-1.0.1-with-viewer.tar.gz\n" in recipe
    assert f"sha256: {hashlib.sha256(archive.read_bytes()).hexdigest()}\n" in recipe
    assert "    - ada-cpp >=2.1.0,<2.2\n" in recipe
