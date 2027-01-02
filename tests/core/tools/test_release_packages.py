"""The archive a release carries for conda-forge, and the look into the finished packages before they are published."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import zipfile

import pytest

_PACKAGING = pathlib.Path(__file__).parents[3] / "scripts" / "packaging"
if not (_PACKAGING / "release_packages.py").is_file():
    pytest.skip("no repo tree (sdist/wheel test env)", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("release_packages", _PACKAGING / "release_packages.py")
release_packages = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_packages)

RESOURCES = "src/ada/visit/rendering/resources"
BUNDLE = f"{RESOURCES}/index.zip"
STAMP = f"{BUNDLE}.inputs"
APP = "src/frontend/src/App.tsx"
ARCHIVE = "adapy-1.2.3-with-viewer.tar.gz"
WHEEL = "ada_py-1.2.3-py3-none-any.whl"
SDIST = "ada_py-1.2.3.tar.gz"


def _git(root: pathlib.Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", "-C", str(root), *identity, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _put(root: pathlib.Path, rel: str, data: bytes | str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(data.encode() if isinstance(data, str) else data)


def _viewer(sha: str, renderer: bool = True, text: str = "") -> bytes:
    page = f'<script>window.UNIQUE_VERSION_ID = 1; window.FRONTEND_SHA = "{sha}";</script>{text}'
    if renderer:
        page += '<script>window.ADACPP_RENDER_INLINE = {js: "", wasm: ""};</script>'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr(zipfile.ZipInfo("index.html"), page)
    return buffer.getvalue()


def _stamp(root: pathlib.Path) -> None:
    script = _PACKAGING / "bundle_inputs.py"
    subprocess.run([sys.executable, str(script), "write", "--root", str(root)], check=True, capture_output=True)


def _build_viewer(root: pathlib.Path, **how) -> None:
    _put(root, BUNDLE, _viewer(how.pop("sha", _git(root, "rev-parse", "--short", "HEAD")), **how))
    _stamp(root)


@pytest.fixture
def checkout(tmp_path):
    """A release commit that holds an older viewer, and the one built from it in its place."""
    root = tmp_path / "checkout"
    _put(root, "pyproject.toml", '[project]\nversion = "1.2.3"\n')
    _put(root, "deploy/Dockerfile.viewer", "ARG ADACPP_BASE_IMAGE=example/base:1\nARG ADACPP_RENDER_REF=abc\n")
    _put(root, APP, "export const A = 1;\n")
    _put(root, "scripts/run.sh", "#!/bin/sh\n")
    _put(root, ".gitignore", "*.log\nkept.txt\n")
    _put(root, "kept.txt", "tracked, though a rule ignores it\n")
    _put(root, BUNDLE, _viewer("0000000"))
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", "-A", "-f")
    _stamp(root)
    _git(root, "add", "-A", "-f")
    _git(root, "update-index", "--chmod=+x", "scripts/run.sh")
    _git(root, "commit", "-qm", "1.2.3")
    _git(root, "checkout", "-q", "--", ".")  # the executable bit
    _build_viewer(root)
    return root


def _archive(root: pathlib.Path, out: pathlib.Path, *args: str) -> pathlib.Path:
    assert release_packages.main(["--root", str(root), "archive", "--out", str(out), *args]) == 0
    return out / ARCHIVE


def _files(archive: pathlib.Path) -> dict[str, bytes]:
    with tarfile.open(archive) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar if m.isreg()}


# --- the archive ------------------------------------------------------------------------------------


@pytest.mark.parametrize("args", [(), ("--worktree",)])
def test_it_is_the_archive_of_the_commit_with_the_built_viewer(checkout, tmp_path, args, monkeypatch, capsys):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    index = (checkout / ".git/index").read_bytes()

    archive = _archive(checkout, tmp_path / "out", *args)

    plain = io.BytesIO(
        subprocess.check_output(["git", "-C", str(checkout), "archive", "--prefix=adapy-1.2.3/", "HEAD"])
    )
    with tarfile.open(fileobj=plain) as git, tarfile.open(archive) as own:
        theirs, ours = git.getmembers(), own.getmembers()
        assert [m.name for m in ours] == sorted(m.name for m in theirs if m.name != "adapy-1.2.3")
        when = int(_git(checkout, "log", "-1", "--format=%ct"))
        assert {(m.mtime, m.uid, m.gid, m.uname, m.gname) for m in ours} == {(when, 0, 0, "", "")}
        assert [m.name for m in ours if m.isreg() and m.mode & 0o111] == ["adapy-1.2.3/scripts/run.sh"]
        for member in theirs:
            name = member.name.removeprefix("adapy-1.2.3/")
            if member.isreg():
                built = (checkout / name).read_bytes()
                assert own.extractfile(member.name).read() == built
                assert (git.extractfile(member).read() != built) == (name in (BUNDLE, STAMP))

    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert archive.with_name(f"{ARCHIVE}.sha256").read_bytes() == f"{digest}  {ARCHIVE}\n".encode()
    assert output.read_text() == f"name={ARCHIVE}\nsha256={digest}\n"
    assert digest in capsys.readouterr().out
    # The checkout is as it was.
    assert (checkout / ".git/index").read_bytes() == index


def test_the_same_sources_give_the_same_bytes_anywhere(checkout, tmp_path):
    first = _archive(checkout, tmp_path / "first").read_bytes()
    other = tmp_path / "elsewhere"
    subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=false", str(checkout), str(other)], check=True)
    for name in (BUNDLE, STAMP):
        shutil.copy(checkout / name, other / name)
    os.utime(other / APP, (1, 1))
    (other / "left.log").write_text("ignored")

    assert _archive(other, tmp_path / "second").read_bytes() == first
    assert _archive(other, tmp_path / "third", "--worktree").read_bytes() == first


def test_the_archive_of_a_commit_has_no_change_of_the_checkout_and_that_of_the_worktree_has(checkout, tmp_path):
    _put(checkout, APP, "export const A = 2;\n")
    _put(checkout, "new.py", "x = 1\n")
    _put(checkout, "left.log", "ignored")

    commit, worktree = _files(_archive(checkout, tmp_path / "a")), _files(
        _archive(checkout, tmp_path / "b", "--worktree")
    )

    assert commit[f"adapy-1.2.3/{APP}"] == b"export const A = 1;\n" and "adapy-1.2.3/new.py" not in commit
    assert worktree[f"adapy-1.2.3/{APP}"] == b"export const A = 2;\n" and "adapy-1.2.3/new.py" in worktree
    assert "adapy-1.2.3/left.log" not in {**commit, **worktree}


@pytest.mark.parametrize("gone", [BUNDLE, STAMP])
def test_without_a_viewer_there_is_no_archive(checkout, tmp_path, gone):
    (checkout / gone).unlink()
    with pytest.raises(SystemExit, match="pixi run -e frontend wbuild"):
        _archive(checkout, tmp_path / "out")
    assert not (tmp_path / "out").exists()


# --- the finished packages --------------------------------------------------------------------------


def _packages(root: pathlib.Path, out: pathlib.Path, viewer: bytes | None = None, extra: str = "") -> pathlib.Path:
    """A wheel and an sdist with this viewer, else the checkout's."""
    viewer = (root / BUNDLE).read_bytes() if viewer is None else viewer
    files = {BUNDLE: viewer} if viewer else {}
    if extra:
        files[extra] = b"x"
    out.mkdir()
    with zipfile.ZipFile(out / WHEEL, "w") as wheel:
        wheel.writestr("ada/__init__.py", "")
        for name, data in files.items():
            wheel.writestr(name.removeprefix("src/"), data)
    with tarfile.open(out / SDIST, "w:gz") as sdist:
        for name, data in {"pyproject.toml": b"", **files}.items():
            entry = tarfile.TarInfo(f"ada_py-1.2.3/{name}")
            entry.size = len(data)
            sdist.addfile(entry, io.BytesIO(data))
    return out


def _check(root: pathlib.Path, dist: pathlib.Path, archive: pathlib.Path) -> int:
    return release_packages.main(["--root", str(root), "check", "--dist", str(dist), "--archive", str(archive)])


def _faults(capsys) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith("::error::")]


def test_packages_with_the_viewer_of_the_commit_pass(checkout, tmp_path, capsys):
    dist, archive = _packages(checkout, tmp_path / "dist"), _archive(checkout, tmp_path / "out")
    (checkout / "left.log").write_text("what a build leaves behind")
    assert _check(checkout, dist, archive) == 0
    assert capsys.readouterr().out.count("with the WebGPU renderer") == 3


@pytest.mark.parametrize(
    "fault, said",
    [
        ("committed viewer", "is not the one that was built"),
        ("no viewer", "it has no viewer"),
        ("note", "older than its sources"),
    ],
)
def test_a_package_with_another_viewer_is_refused(checkout, tmp_path, capsys, fault, said):
    archive = _archive(checkout, tmp_path / "out")
    how = {
        "committed viewer": {"viewer": _viewer("0000000")},
        "no viewer": {"viewer": b""},
        "note": {"extra": f"{BUNDLE}.outdated"},
    }[fault]
    dist = _packages(checkout, tmp_path / "dist", **how)

    assert _check(checkout, dist, archive) == 1

    *faults, what_to_do = _faults(capsys)
    assert [fault.split(": ")[0] for fault in faults] == [f"::error::{WHEEL}", f"::error::{SDIST}"]
    assert all(said in fault for fault in faults)
    assert "Nothing was published" in what_to_do and "Re-run all jobs" in what_to_do


@pytest.mark.parametrize(
    "how, said",
    [
        ({"renderer": False}, "has no WebGPU renderer"),
        ({"sha": "0000000"}, "was built from 0000000"),
        ({"sha": "dirty"}, "-dirty, not from"),
        ({"sha": ""}, "not from"),
    ],
)
def test_a_stamped_viewer_of_another_kind_is_refused(checkout, tmp_path, capsys, how, said):
    """Its stamp fits, as the build writes it for whatever it built."""
    if how.get("sha") == "dirty":
        how = {"sha": _git(checkout, "rev-parse", "--short", "HEAD") + "-dirty"}
    _build_viewer(checkout, **how)
    dist, archive = _packages(checkout, tmp_path / "dist"), _archive(checkout, tmp_path / "out")
    assert _check(checkout, dist, archive) == 1
    *faults, _ = _faults(capsys)
    assert len(faults) == 3 and all(said in fault for fault in faults)


def test_a_viewer_of_other_sources_is_refused(checkout, tmp_path, capsys):
    _put(checkout, APP, "export const A = 2;\n")
    _stamp(checkout)
    _put(checkout, APP, "export const A = 1;\n")
    dist, archive = _packages(checkout, tmp_path / "dist"), _archive(checkout, tmp_path / "out")
    assert _check(checkout, dist, archive) == 1
    assert any("not the viewer of its sources" in fault for fault in _faults(capsys))


def test_packages_of_a_changed_checkout_are_refused(checkout, tmp_path, capsys):
    _put(checkout, "scripts/run.sh", "#!/bin/sh\nfalse\n")
    dist = _packages(checkout, tmp_path / "dist")
    archive = _archive(checkout, tmp_path / "out", "--worktree")
    assert _check(checkout, dist, archive) == 1
    faults = _faults(capsys)
    assert any("has changes" in fault for fault in faults)
    assert any(ARCHIVE in fault and "scripts/run.sh" in fault for fault in faults)


@pytest.mark.parametrize("gone", [WHEEL, SDIST, ARCHIVE])
def test_a_package_that_is_missing_is_a_fault(checkout, tmp_path, capsys, gone):
    dist, archive = _packages(checkout, tmp_path / "dist"), _archive(checkout, tmp_path / "out")
    (archive if gone == ARCHIVE else dist / gone).unlink()
    assert _check(checkout, dist, archive) == 1
    assert any(f"expected {gone}" in fault or f"and {gone}" in fault for fault in _faults(capsys))


@pytest.mark.parametrize("change", ["left out", "added"])
def test_an_archive_that_is_not_the_commit_is_refused(checkout, tmp_path, capsys, change):
    dist, archive = _packages(checkout, tmp_path / "dist"), _archive(checkout, tmp_path / "out")
    files = _files(archive)
    if change == "added":
        files["adapy-1.2.3/more.py"] = b""
    else:
        del files[f"adapy-1.2.3/{APP}"]
    with gzip.open(archive, "wb") as zipped, tarfile.open(fileobj=zipped, mode="w") as tar:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))
    assert _check(checkout, dist, archive) == 1
    assert any("1 of its files are not those of" in fault for fault in _faults(capsys))


def _again(package: pathlib.Path, name: str, data: bytes) -> None:
    """Another entry of a name the package has already; it comes first, so that the good one is found."""
    if package.suffix == ".whl":
        with zipfile.ZipFile(package) as old:
            entries = [(name, data), *((n, old.read(n)) for n in old.namelist())]
        with zipfile.ZipFile(package, "w") as new:
            for n, content in entries:
                new.writestr(n, content)
        return
    with tarfile.open(package) as old:
        entries = [(name, data), *((m.name, old.extractfile(m).read()) for m in old if m.isreg())]
    with tarfile.open(package, "w:gz") as new:
        for n, content in entries:
            entry = tarfile.TarInfo(n)
            entry.size = len(content)
            new.addfile(entry, io.BytesIO(content))


@pytest.mark.filterwarnings("ignore:Duplicate name")
@pytest.mark.parametrize("what", ["viewer", "other file"])
@pytest.mark.parametrize(
    "package, top, other",
    [
        (WHEEL, "", "ada/__init__.py"),
        (SDIST, "ada_py-1.2.3/", "ada_py-1.2.3/pyproject.toml"),
        (ARCHIVE, "adapy-1.2.3/", "adapy-1.2.3/pyproject.toml"),
    ],
)
def test_a_file_that_is_in_a_package_twice_is_a_fault(checkout, tmp_path, capsys, package, top, other, what):
    dist, archive = _packages(checkout, tmp_path / "dist"), _archive(checkout, tmp_path / "out")
    viewer = BUNDLE if top else BUNDLE.removeprefix("src/")
    name = top + viewer if what == "viewer" else other
    _again(archive if package == ARCHIVE else dist / package, name, b"something else")

    assert _check(checkout, dist, archive) == 1

    *faults, _ = _faults(capsys)
    assert all(fault.startswith(f"::error::{package}: ") for fault in faults)
    assert any(f"more than once: {name}" in fault for fault in faults)
    assert any("more than one viewer" in fault for fault in faults) == (what == "viewer")


@pytest.mark.parametrize("stamp", [None, b"\xff\xfe", b""], ids=["missing", "not text", "empty"])
def test_a_missing_or_broken_stamp_is_a_fault_beside_the_others(checkout, tmp_path, capsys, stamp):
    dist = _packages(checkout, tmp_path / "dist", viewer=_viewer("0000000", renderer=False))
    archive = _archive(checkout, tmp_path / "out")
    _put(checkout, "scripts/run.sh", "#!/bin/sh\nfalse\n")
    if stamp is None:
        (checkout / STAMP).unlink()
    else:
        (checkout / STAMP).write_bytes(stamp)

    assert _check(checkout, dist, archive) == 1

    faults = _faults(capsys)
    assert any("the checkout: it has changes" in fault for fault in faults)
    assert sum("the checkout: " in fault for fault in faults) == 2
    for package in (WHEEL, SDIST):
        assert any(f"{package}: its viewer has no WebGPU renderer" in fault for fault in faults)
    assert any(fault.startswith(f"::error::{ARCHIVE}: ") for fault in faults)
    assert "Nothing was published" in faults[-1]


@pytest.mark.parametrize("package", [WHEEL, SDIST, ARCHIVE])
@pytest.mark.parametrize("damage", ["not a package", "cut off"])
def test_a_package_that_cannot_be_read_is_a_fault_and_the_others_are_looked_at(
    checkout, tmp_path, capsys, package, damage
):
    dist, archive = _packages(checkout, tmp_path / "dist"), _archive(checkout, tmp_path / "out")
    path = archive if package == ARCHIVE else dist / package
    data = path.read_bytes()
    path.write_bytes(b"no package" if damage == "not a package" else data[: len(data) // 2])

    assert _check(checkout, dist, archive) == 1

    out = capsys.readouterr().out
    faults = [line for line in out.splitlines() if line.startswith("::error::")]
    assert len(faults) == 2 and faults[0].startswith(f"::error::{package}: it can't be read: ")
    assert out.count("with the WebGPU renderer") == 2


@pytest.mark.parametrize("member", [None, "page.html"], ids=["no zip", "no index.html"])
def test_a_stamped_viewer_that_is_no_viewer_is_a_fault_of_each_package(checkout, tmp_path, capsys, member):
    viewer = io.BytesIO(b"no zip")
    if member:
        with zipfile.ZipFile(viewer, "w") as z:
            z.writestr(member, "")
    _put(checkout, BUNDLE, viewer.getvalue())
    _stamp(checkout)
    dist, archive = _packages(checkout, tmp_path / "dist"), _archive(checkout, tmp_path / "out")

    assert _check(checkout, dist, archive) == 1

    *faults, _ = _faults(capsys)
    assert [fault.split(": ")[0] for fault in faults] == [f"::error::{name}" for name in (WHEEL, SDIST, ARCHIVE)]
    assert all(("index.html alone" if member else "can't be read") in fault for fault in faults)


def test_a_folder_in_place_of_a_package_is_a_fault(checkout, tmp_path, capsys):
    dist, archive = _packages(checkout, tmp_path / "dist"), _archive(checkout, tmp_path / "out")
    (dist / WHEEL).unlink()
    (dist / WHEEL).mkdir()
    assert _check(checkout, dist, archive) == 1
    assert any(f"{WHEEL}/" in fault for fault in _faults(capsys))
