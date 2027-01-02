"""What setup.py does about the viewer: none, no package; one older than src/frontend, a note about it."""

from __future__ import annotations

import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import zipfile

import pytest

_REPO = pathlib.Path(__file__).parents[3]
_FILES = ("setup.py", "scripts/packaging/bundle_inputs.py")

pytestmark = [
    pytest.mark.skipif(
        not all((_REPO / name).is_file() for name in _FILES), reason="no repo tree (sdist/wheel test env)"
    ),
    pytest.mark.skipif(importlib.util.find_spec("setuptools") is None, reason="needs setuptools"),
]

RESOURCES = "ada/visit/rendering/resources"
WITHOUT_VIEWER = "ADA_BUILD_WITHOUT_VIEWER"
NOTE = f"{RESOURCES}/index.zip.outdated"
APP = "src/frontend/src/App.tsx"
PYPROJECT = """
[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"
[project]
name = "ada-py"
version = "1.0.0"
[tool.setuptools.packages.find]
where = ["src"]
include = ["ada*"]
[tool.setuptools.package-data]
ada = ["visit/rendering/resources/index.zip"]
"""


def _put(root: pathlib.Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(text.encode())


@pytest.fixture
def tree(tmp_path):
    """Sources whose viewer fits, without git, as in a source archive."""
    root = tmp_path / "tree"
    for name in _FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(_REPO / name, root / name)
    _put(root, "pyproject.toml", PYPROJECT)
    _put(root, "deploy/Dockerfile.viewer", "ARG ADACPP_BASE_IMAGE=example/base:1\nARG ADACPP_RENDER_REF=abc\n")
    for package in ("ada", "ada/visit", "ada/visit/rendering"):
        _put(root, f"src/{package}/__init__.py", "")
    _put(root, APP, "export const A = 1;\n")
    _put(root, f"src/{RESOURCES}/index.zip", "viewer 1")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run([sys.executable, str(root / _FILES[1]), "write"], check=True, capture_output=True)
    (root / ".git").rename(tmp_path / "git")
    return root


def _run_build(root: pathlib.Path, kind: str, **env: str) -> tuple[pathlib.Path, subprocess.CompletedProcess]:
    """What pip runs for a source folder."""
    out = root.parent / f"dist-{len(list(root.parent.glob('dist-*')))}"
    out.mkdir()
    code = f"import sys, setuptools.build_meta as b; b.build_{kind}(sys.argv[1])"
    clean = {k: v for k, v in os.environ.items() if k != WITHOUT_VIEWER}
    command = [sys.executable, "-c", code, str(out)]
    return out, subprocess.run(command, cwd=root, env={**clean, **env}, capture_output=True, text=True)


def _build(root: pathlib.Path, kind: str, **env: str) -> tuple[pathlib.Path, str]:
    """The file it made and the output."""
    out, done = _run_build(root, kind, **env)
    assert done.returncode == 0, done.stdout + done.stderr
    return next(out.iterdir()), done.stdout


def _note(wheel: pathlib.Path) -> str | None:
    with zipfile.ZipFile(wheel) as z:
        assert f"{RESOURCES}/index.zip" in z.namelist()
        return z.read(NOTE).decode() if NOTE in z.namelist() else None


def test_a_wheel_says_when_its_viewer_is_old_and_only_then(tree):
    assert _note(_build(tree, "wheel")[0]) is None

    _put(tree, APP, "export const A = 2;\n")
    wheel, output = _build(tree, "wheel")
    assert _note(wheel) == "1 of the files it is built from changed since"
    assert "older than src/frontend" in output

    # build/lib of the last build is still there.
    _put(tree, APP, "export const A = 1;\n")
    assert _note(_build(tree, "wheel")[0]) is None
    # The sources themselves get no note.
    assert not (tree / "src" / NOTE).exists()


@pytest.mark.parametrize("stale", [True, False])
def test_an_sdist_hands_the_note_on_to_its_wheel(tree, tmp_path, stale):
    if stale:
        _put(tree, APP, "export const A = 2;\n")
    sdist, _ = _build(tree, "sdist")
    with tarfile.open(sdist) as tar:
        tar.extractall(tmp_path / "unpacked", filter="data")
    source = tmp_path / "unpacked/ada_py-1.0.0"
    assert not (source / "src/frontend").exists()
    note = _note(_build(source, "wheel")[0])
    assert note == ("1 of the files it is built from changed since" if stale else None)


@pytest.mark.parametrize("fault", ["no pins", "stamp"])
def test_a_comparison_that_fails_does_not_fail_the_build(tree, fault):
    if fault == "no pins":
        (tree / "deploy/Dockerfile.viewer").unlink()
    else:
        (tree / f"src/{RESOURCES}/index.zip.inputs").write_bytes(b"\xff\xfe")
    wheel, output = _build(tree, "wheel")
    with zipfile.ZipFile(wheel) as z:
        assert NOTE not in z.namelist()
    assert "can't tell" in output


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
def test_without_a_viewer_there_is_no_package(tree, kind):
    (tree / f"src/{RESOURCES}/index.zip").unlink()

    for env in ({}, {WITHOUT_VIEWER: ""}, {WITHOUT_VIEWER: "0"}):
        out, done = _run_build(tree, kind, **env)
        assert done.returncode != 0 and not list(out.iterdir())
        said = [line for line in done.stderr.splitlines() if "index.zip is missing" in line]
        assert len(said) == 1
        assert "`pixi run -e frontend wbuild`" in said[0] and f"{WITHOUT_VIEWER}=1" in said[0]


def test_a_package_without_a_viewer_can_be_asked_for(tree, tmp_path):
    (tree / f"src/{RESOURCES}/index.zip").unlink()
    allowed = {WITHOUT_VIEWER: "1"}
    wheel, output = _build(tree, "wheel", **allowed)
    assert "has no viewer" in output
    with zipfile.ZipFile(wheel) as z:
        names = z.namelist()
    assert "ada/visit/rendering/__init__.py" in names and not any("index.zip" in name for name in names)

    sdist, _ = _build(tree, "sdist", **allowed)
    with tarfile.open(sdist) as tar:
        tar.extractall(tmp_path / "unpacked", filter="data")
    # Its wheel has to be allowed again.
    assert _run_build(tmp_path / "unpacked/ada_py-1.0.0", "wheel")[1].returncode != 0


def test_an_editable_install_needs_no_viewer(tree):
    (tree / f"src/{RESOURCES}/index.zip").unlink()
    wheel, _ = _build(tree, "editable")
    assert wheel.suffix == ".whl"


def _viewer_files(wheel: pathlib.Path) -> dict[str, bytes]:
    with zipfile.ZipFile(wheel) as z:
        return {n.rsplit("/", 1)[1]: z.read(n) for n in z.namelist() if "index.zip" in n}


def test_a_package_without_a_viewer_has_none_of_an_earlier_build(tree):
    _put(tree, APP, "export const A = 2;\n")
    assert set(_viewer_files(_build(tree, "wheel")[0])) == {"index.zip", "index.zip.outdated"}
    _put(tree, f"build/lib/{RESOURCES}/index.zip.inputs", "left by another build")
    (tree / f"src/{RESOURCES}/index.zip").unlink()

    wheel, output = _build(tree, "wheel", **{WITHOUT_VIEWER: "1"})

    assert "has no viewer" in output
    assert _viewer_files(wheel) == {}


def test_a_viewer_older_than_the_one_of_an_earlier_build_is_packed(tree):
    assert _viewer_files(_build(tree, "wheel")[0]) == {"index.zip": b"viewer 1"}
    _put(tree, f"build/lib/{RESOURCES}/index.zip.inputs", "left by another build")
    _put(tree, f"src/{RESOURCES}/index.zip", "viewer 2")
    os.utime(tree / f"src/{RESOURCES}/index.zip", (1_000_000_000, 1_000_000_000))

    assert _viewer_files(_build(tree, "wheel")[0]) == {"index.zip": b"viewer 2"}
