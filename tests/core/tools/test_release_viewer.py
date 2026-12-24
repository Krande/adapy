"""The viewer of a release is committed to main before the tag, or nothing is.

Runs scripts/packaging/release_viewer.py against a bare repository in place of the one on GitHub.
"""

from __future__ import annotations

import io
import pathlib
import shutil
import subprocess
import sys
import tarfile

import pytest

_PACKAGING = pathlib.Path(__file__).parents[3] / "scripts" / "packaging"

pytestmark = pytest.mark.skipif(
    not (_PACKAGING / "release_viewer.py").is_file(), reason="no repo tree (sdist/wheel test env)"
)

BUNDLE = "src/ada/visit/rendering/resources/index.zip"
STAMP = f"{BUNDLE}.inputs"
APP = "src/frontend/src/App.tsx"


def _git(root: pathlib.Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", "-C", str(root), *identity, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _put(root: pathlib.Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(text.encode())


def _inputs(root: pathlib.Path, *args: str) -> int:
    script = root / "scripts/packaging/bundle_inputs.py"
    return subprocess.run([sys.executable, str(script), *args], capture_output=True).returncode


def _merge(root: pathlib.Path, rel: str, text: str) -> None:
    """Something lands on main."""
    _git(root, "pull", "-q", "--ff-only", "origin", "main")
    _put(root, rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", f"change {rel}")
    _git(root, "push", "-q", "origin", "HEAD:refs/heads/main")


@pytest.fixture
def github(tmp_path):
    path = tmp_path / "github.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True)
    return path


@pytest.fixture
def others(tmp_path, github):
    """Somebody else's clone. main starts with an up-to-date bundle."""
    root = tmp_path / "others"
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    _git(root, "remote", "add", "origin", str(github))
    _put(root, "deploy/Dockerfile.viewer", "ARG ADACPP_BASE_IMAGE=example/base:1\nARG ADACPP_RENDER_REF=abc\n")
    _put(root, ".gitattributes", "*.zip -text\n")
    _put(root, APP, "export const A = 1;\n")
    _put(root, BUNDLE, "viewer 1")
    for name in ("bundle_inputs.py", "release_viewer.py"):
        _put(root, f"scripts/packaging/{name}", (_PACKAGING / name).read_text(encoding="utf-8"))
    _git(root, "add", "-A")
    assert _inputs(root, "write") == 0
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    _git(root, "push", "-q", "origin", "main")
    return root


def _build(tmp_path: pathlib.Path, github: pathlib.Path) -> pathlib.Path:
    """What the `viewer` job hands on: a build of main's tip and its stamp."""
    root = tmp_path / "build"
    subprocess.run(["git", "clone", "-q", str(github), str(root)], check=True)
    _put(root, BUNDLE, f"viewer of {(root / APP).read_text()}")
    assert _inputs(root, "write") == 0
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    for name in (BUNDLE, STAMP):
        shutil.copy(root / name, artifact)
    return artifact


def _checkout(tmp_path: pathlib.Path, github: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "tag-job"
    subprocess.run(["git", "clone", "-q", str(github), str(root)], check=True)
    return root


def _run(root: pathlib.Path, artifact: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    script = root / "scripts/packaging/release_viewer.py"
    return subprocess.run(
        [sys.executable, str(script), "commit", "--bundle", str(artifact), *args], capture_output=True, text=True
    )


def _main(github: pathlib.Path) -> str:
    return _git(github, "rev-parse", "main")


def test_an_up_to_date_viewer_is_left_alone(tmp_path, github, others):
    _merge(others, "README.md", "no viewer change\n")
    before = _main(github)
    root = _checkout(tmp_path, github)

    result = _run(root, tmp_path / "none", "--push")

    assert result.returncode == 0, result.stderr
    assert _main(github) == before == _git(root, "rev-parse", "HEAD")


def test_a_stale_viewer_is_committed_and_the_tag_holds_the_new_one(tmp_path, github, others):
    _merge(others, APP, "export const A = 2;\n")
    merge = _main(github)
    artifact = _build(tmp_path, github)
    root = _checkout(tmp_path, github)

    result = _run(root, artifact, "--push")

    assert result.returncode == 0, result.stderr
    tip = _main(github)
    assert tip == _git(root, "rev-parse", "HEAD")
    assert _git(root, "rev-parse", "HEAD~1") == merge
    assert _git(root, "show", "--name-only", "--format=%an|%B", "HEAD").split("\n") == [
        "adapy-bundle-bot|chore: rebuild the viewer bundle",
        "",
        "",
        BUNDLE,
        STAMP,
    ]
    assert _git(root, "status", "--porcelain") == ""

    # What a download of the tag's sources holds.
    _git(github, "tag", "v1.0.1", tip)
    archive = subprocess.run(["git", "-C", str(github), "archive", "v1.0.1"], capture_output=True, check=True).stdout
    source = tmp_path / "source"
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(source, filter="data")
    assert (source / BUNDLE).read_text() == "viewer of export const A = 2;\n"
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    _git(source, "add", "-A")
    assert _inputs(source, "check", "--built") == 0

    # The run started again, after the tag failed for example.
    assert _run(root, artifact, "--push").returncode == 0
    assert _main(github) == tip


@pytest.mark.parametrize("artifact_is", ["missing", "without a stamp", "changed"])
def test_a_viewer_that_fails_its_check_is_not_committed(tmp_path, github, others, artifact_is):
    _merge(others, APP, "export const A = 2;\n")
    before = _main(github)
    artifact = _build(tmp_path, github)
    if artifact_is == "missing":
        shutil.rmtree(artifact)
    elif artifact_is == "without a stamp":
        (artifact / "index.zip.inputs").unlink()
    else:
        (artifact / "index.zip").write_text("another viewer")
    root = _checkout(tmp_path, github)

    result = _run(root, artifact, "--push")

    assert result.returncode != 0
    assert _main(github) == before == _git(root, "rev-parse", "HEAD")


def test_main_moved_without_a_viewer_change(tmp_path, github, others):
    _merge(others, APP, "export const A = 2;\n")
    artifact = _build(tmp_path, github)
    root = _checkout(tmp_path, github)
    _merge(others, "README.md", "in between\n")
    between = _main(github)

    result = _run(root, artifact, "--push")

    assert result.returncode == 0, result.stderr
    assert _git(github, "rev-parse", "main~1") == between
    assert _inputs(root, "check", "--built") == 0


@pytest.mark.parametrize("built", [True, False])
def test_main_moved_with_a_viewer_change(tmp_path, github, others, built):
    if built:
        _merge(others, APP, "export const A = 2;\n")
        artifact = _build(tmp_path, github)
    else:  # it was up to date, so there is no artifact
        artifact = tmp_path / "none"
    root = _checkout(tmp_path, github)
    _merge(others, APP, "export const A = 3;\n")
    before = _main(github)

    result = _run(root, artifact, "--push")

    assert result.returncode != 0
    assert "Re-run all jobs" in result.stderr
    assert _main(github) == before


@pytest.mark.skipif(sys.platform == "win32", reason="a git hook in sh")
@pytest.mark.parametrize("change", ["README.md", APP])
def test_main_moves_at_the_moment_of_the_push(tmp_path, github, others, change):
    _merge(others, APP, "export const A = 2;\n")
    artifact = _build(tmp_path, github)
    root = _checkout(tmp_path, github)
    _put(others, change, "just now\n")
    _git(others, "pull", "-q", "--ff-only", "origin", "main")
    _git(others, "add", "-A")
    _git(others, "commit", "-qm", "just now")
    now = _git(others, "rev-parse", "HEAD")
    # Runs after the fetch and before the push; once.
    hook = root / ".git/hooks/pre-push"
    hook.write_text(f'#!/bin/sh\nrm "$0"\nexec git -C "{others}" push -q origin HEAD:refs/heads/main\n')
    hook.chmod(0o755)

    result = _run(root, artifact, "--push")

    assert not hook.exists()
    if change == APP:
        assert result.returncode != 0
        assert _main(github) == now
    else:
        assert result.returncode == 0, result.stderr
        assert _git(github, "rev-parse", "main~1") == now


@pytest.mark.skipif(sys.platform == "win32", reason="a git hook in sh")
def test_a_refused_push_is_an_error(tmp_path, github, others):
    _merge(others, APP, "export const A = 2;\n")
    before = _main(github)
    artifact = _build(tmp_path, github)
    root = _checkout(tmp_path, github)
    hook = github / "hooks/pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho no right to push >&2\nexit 1\n")
    hook.chmod(0o755)

    result = _run(root, artifact, "--push")

    assert result.returncode != 0
    assert "did not take the viewer bundle" in result.stderr
    assert _main(github) == before


@pytest.mark.parametrize("stale", [True, False])
def test_a_trial_commits_here_and_pushes_nothing(tmp_path, github, others, stale):
    if stale:
        _merge(others, APP, "export const A = 2;\n")
    before = _main(github)
    artifact = _build(tmp_path, github)
    root = _checkout(tmp_path, github)
    _git(root, "checkout", "-q", "--detach")

    result = _run(root, artifact)

    assert result.returncode == 0, result.stderr
    assert _main(github) == before == _git(root, "rev-parse", "HEAD~1")
    assert _inputs(root, "check", "--built") == 0


def test_nothing_is_pushed_from_another_branch_or_a_changed_checkout(tmp_path, github, others):
    root = _checkout(tmp_path, github)
    _put(root, APP, "work in progress\n")
    assert _run(root, tmp_path / "none", "--push").returncode != 0
    assert (root / APP).read_text() == "work in progress\n"
    _git(root, "stash", "-q")
    _git(root, "checkout", "-q", "-b", "topic")
    assert _run(root, tmp_path / "none", "--push").returncode != 0
