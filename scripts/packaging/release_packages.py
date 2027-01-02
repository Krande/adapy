"""Make the source archive that holds the built viewer, and check the finished packages before they are published.

    python scripts/packaging/release_packages.py archive --out DIR             # the sources of HEAD
    python scripts/packaging/release_packages.py archive --out DIR --worktree  # the sources as they lie here
    python scripts/packaging/release_packages.py check --dist DIR --archive FILE

``archive`` writes ``adapy-<version>-with-viewer.tar.gz`` and its checksum beside it. It holds what GitHub's own
archive of a tag holds, below the same folder ``adapy-<version>``, but the viewer (``index.zip`` and its stamp) is
the one in the checkout, just built, whatever git has. conda-forge builds from it. The same sources and viewer
give the same bytes: sorted names, the commit's time, no owner. With ``--worktree`` changed and new files count
too, those git ignores don't.

``check`` opens the wheel and the sdist in ``--dist`` and the archive, and fails unless each holds the viewer of
this checkout's commit: the stamp fits the sources, the zip is the stamped one, the page names the commit, and
the WebGPU renderer is inside. Of the archive every other file is compared with the commit too. A package
without a viewer builds and installs without a word, so this looks into the files that will be published.

Standard library and git only.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import pathlib
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from collections import Counter
from collections.abc import Callable, Iterator

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import bundle_inputs  # noqa: E402
import check_bundle_provenance  # noqa: E402
from attach_archive import archive_name  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[2]
VIEWER = (bundle_inputs.BUNDLE, bundle_inputs.STAMP)
IN_WHEEL = bundle_inputs.BUNDLE.removeprefix("src/")
#: What setup.py puts beside a viewer that is older than its sources.
NOTE = ".outdated"
BUILD = "pixi run -e frontend wbuild"
SHA_IN_PAGE = re.compile(rb'window\.FRONTEND_SHA = "([^"]*)"')


def _git(root: pathlib.Path, *args: str, env: dict[str, str] | None = None) -> bytes:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, env=env)
    if done.returncode != 0:
        raise SystemExit(f"::error::git {' '.join(args)} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def version(root: pathlib.Path) -> str:
    return tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def _worktree_tar(root: pathlib.Path) -> bytes:
    """Everything here that git doesn't ignore, without a change to the checkout's own index or objects."""
    with tempfile.TemporaryDirectory() as tmp:
        where = _git(root, "rev-parse", "--path-format=absolute", "--git-path", "objects", "--git-path", "index")
        objects, index = where.decode().splitlines()
        # From the checkout's own index, or a tracked file that an ignore rule matches would be left out.
        # With its time, by which git knows that a file changed in the same second must be read again.
        shutil.copy2(index, pathlib.Path(tmp) / "index")
        env = {
            **os.environ,
            "GIT_INDEX_FILE": str(pathlib.Path(tmp) / "index"),
            "GIT_OBJECT_DIRECTORY": tmp,
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects,
        }
        _git(root, "add", "--all", env=env)
        return _tar_of(root, _git(root, "write-tree", env=env).decode().strip(), env)


def _tar_of(root: pathlib.Path, tree: str, env: dict[str, str] | None = None) -> bytes:
    # The files as git stores them, whatever line endings this machine's checkouts get.
    return _git(root, "-c", "core.autocrlf=false", "-c", "core.eol=lf", "archive", "--format=tar", tree, env=env)


def make_archive(root: pathlib.Path, out: pathlib.Path, worktree: bool) -> pathlib.Path:
    missing = [name for name in VIEWER if not (root / name).is_file()]
    if missing:
        raise SystemExit(f"::error::{' and '.join(missing)} missing: build the viewer with `{BUILD}`")
    when = int(_git(root, "log", "-1", "--format=%ct"))
    sources = tarfile.open(fileobj=io.BytesIO(_worktree_tar(root) if worktree else _tar_of(root, "HEAD")))
    members: dict[str, tuple[tarfile.TarInfo, bytes | None]] = {}
    for member in sources:
        data = sources.extractfile(member).read() if member.isreg() else None
        members[member.name] = (member, data)
    for name in VIEWER:
        members[name] = (tarfile.TarInfo(name), (root / name).read_bytes())

    of = version(root)
    out.mkdir(parents=True, exist_ok=True)
    path = out / archive_name(of)
    with (
        open(path, "wb") as file,
        gzip.GzipFile(filename="", mode="wb", fileobj=file, compresslevel=6, mtime=when) as zipped,
        tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        for name in sorted(members):
            source, data = members[name]
            entry = tarfile.TarInfo(f"adapy-{of}/{name}")
            entry.type, entry.linkname, entry.mtime = source.type, source.linkname, when
            entry.mode = 0o755 if source.isdir() or source.mode & 0o100 else 0o644
            entry.size = len(data) if data is not None else 0
            tar.addfile(entry, io.BytesIO(data) if data is not None else None)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(f"{path.name}.sha256").write_text(f"{digest}  {path.name}\n", encoding="utf-8", newline="\n")
    print(f"{path.name}: {path.stat().st_size} bytes, sha256 {digest}")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as file:
            file.write(f"name={path.name}\nsha256={digest}\n")
    return path


# What is wrong with a package, one fault after the other: when a broken file ends the look with an exception, those
# found until then are kept (see `check`).


def _viewer_faults(viewer: bytes, stamped: str, commit: str) -> Iterator[str]:
    """What is wrong with an index.zip taken out of a package."""
    if not stamped:
        yield "its viewer can't be compared, as the checkout's stamp names none"
    elif hashlib.sha256(viewer).hexdigest() != stamped:
        yield "its viewer is not the one that was built and stamped"
        return
    try:
        with zipfile.ZipFile(io.BytesIO(viewer)) as zipped:
            if zipped.namelist() != ["index.html"]:
                yield f"its viewer should hold index.html alone, and holds {zipped.namelist()[:5]}"
                return
            page = zipped.read("index.html")
    except Exception as exc:  # noqa: BLE001 - a damaged zip raises errors of many kinds
        yield f"its viewer can't be read: {exc!r}"
        return
    named = [sha.decode(errors="replace") for sha in SHA_IN_PAGE.findall(page)]
    if len(named) != 1 or len(named[0]) < 7 or not commit.startswith(named[0]):
        yield f"its viewer was built from {' and '.join(named) or 'an unnamed commit'}, not from {commit[:12]}"
    if check_bundle_provenance.RENDERER_MARKER not in page:
        yield "its viewer has no WebGPU renderer"


def _in_package(
    names: list[str], read: Callable[[str], bytes], viewer_at: str, stamped: str, commit: str
) -> Iterator[str]:
    """``names``: the files as the package lists them. Of two with one name, the later is what gets installed."""
    count = Counter(posixpath.normpath(name) for name in names)
    if doubled := sorted(name for name, times in count.items() if times > 1):
        yield f"{len(doubled)} of its files are in it more than once: {', '.join(doubled[:5])}"
    if viewer_at + NOTE in count:
        yield "it says that its viewer is older than its sources"
    if not count[viewer_at]:
        yield "it has no viewer"
    elif count[viewer_at] > 1:
        yield "it has more than one viewer"
    else:
        yield from _viewer_faults(read(viewer_at), stamped, commit)


def _wheel_faults(path: pathlib.Path, stamped: str, commit: str) -> Iterator[str]:
    with zipfile.ZipFile(path) as wheel:
        names = [entry.filename for entry in wheel.infolist() if not entry.is_dir()]
        yield from _in_package(names, wheel.read, IN_WHEEL, stamped, commit)


def _sdist_faults(path: pathlib.Path, stamped: str, commit: str) -> Iterator[str]:
    viewer_at = f"{path.name.removesuffix('.tar.gz')}/{bundle_inputs.BUNDLE}"
    with tarfile.open(path) as sdist:
        names = [member.name for member in sdist if not member.isdir()]
        yield from _in_package(names, lambda n: sdist.extractfile(n).read(), viewer_at, stamped, commit)


def _blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _archive_faults(root: pathlib.Path, path: pathlib.Path, stamped: str, commit: str) -> Iterator[str]:
    top = f"adapy-{version(root)}/"
    have = {}
    with tarfile.open(path) as archive:
        members = [member for member in archive if not member.isdir()]
        names = [member.name for member in members]
        if outside := [name for name in names if not name.startswith(top)]:
            yield f"it has files outside {top}: {outside[:5]}"
        viewer_at = top + bundle_inputs.BUNDLE
        yield from _in_package(names, lambda n: archive.extractfile(n).read(), viewer_at, stamped, commit)
        for member in members:
            if member.issym():
                blob = _blob(member.linkname.encode())
            else:  # git's archives have no other kinds
                blob = _blob(archive.extractfile(member).read()) if member.isreg() else "not a file"
            have[member.name.removeprefix(top)] = blob
    wanted = {}
    for line in _git(root, "ls-tree", "-r", "-z", commit).decode().split("\0"):
        if line:
            meta, name = line.split("\t", 1)
            wanted[name] = meta.split(" ")[2]
    apart = {bundle_inputs.BUNDLE}
    stamp = root / bundle_inputs.STAMP
    if stamp.is_file():
        wanted[bundle_inputs.STAMP] = _blob(stamp.read_bytes())
    else:  # a fault of the checkout
        apart.add(bundle_inputs.STAMP)
    differ = sorted(n for n in (set(wanted) | set(have)) - apart if wanted.get(n) != have.get(n))
    if differ:
        yield f"{len(differ)} of its files are not those of {commit[:12]}: {', '.join(differ[:5])}"


def _stamped_viewer(root: pathlib.Path, faults: list[tuple[str, str]]) -> str:
    """The hash of the viewer that the checkout's stamp names, "" when it names none."""
    stamp = root / bundle_inputs.STAMP
    if not stamp.is_file():
        faults.append(("the checkout", f"{bundle_inputs.STAMP} is missing: build the viewer with `{BUILD}`"))
        return ""
    try:
        if bundle_inputs.check(root) != 0:
            faults.append(("the checkout", "its viewer is not the viewer of its sources"))
        return bundle_inputs.parse(stamp.read_text(encoding="utf-8"))[1]
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - the packages are still looked at
        faults.append(("the checkout", f"its viewer can't be checked: {exc!r}"))
        return ""


def check(root: pathlib.Path, dist: pathlib.Path, archive: pathlib.Path) -> int:
    commit = _git(root, "rev-parse", "HEAD").decode().strip()
    of = version(root)
    faults: list[tuple[str, str]] = []
    changed = _git(root, "status", "--porcelain", "--untracked-files=no", "--", ".", *(f":!{n}" for n in VIEWER))
    if changed:
        faults.append(("the checkout", f"it has changes that are not in {commit[:12]}:\n{changed.decode()}"))
    stamped = _stamped_viewer(root, faults)

    found = sorted(path.name + "/" * path.is_dir() for path in dist.iterdir()) if dist.is_dir() else []
    wheel, sdist = f"ada_py-{of}-py3-none-any.whl", f"ada_py-{of}.tar.gz"
    if found != sorted((wheel, sdist)):
        faults.append((str(dist), f"expected {wheel} and {sdist}, found {found or 'nothing'}"))
    if archive.name != archive_name(of) or not archive.is_file():
        faults.append((str(archive), f"expected {archive_name(of)}"))
    for path, look in (
        (dist / wheel, lambda p: _wheel_faults(p, stamped, commit)),
        (dist / sdist, lambda p: _sdist_faults(p, stamped, commit)),
        (archive, lambda p: _archive_faults(root, p, stamped, commit)),
    ):
        if path.is_file():
            own = []
            try:
                for fault in look(path):
                    own.append(fault)
            except Exception as exc:  # noqa: BLE001 - whatever is wrong with the file, the others are looked at
                own.append(f"it can't be read: {exc!r}")
            faults += [(path.name, fault) for fault in own]
            if not own:
                print(f"{path.name}: has the viewer {stamped[:12]} of {commit[:12]}, with the WebGPU renderer")
    if not faults:
        return 0
    for where, fault in faults:
        print(f"::error::{where}: {fault}")
    print(
        "::error::Nothing was published. 'Re-run all jobs' builds the viewer and the packages again. If they fail "
        "again, the fault is in the tagged sources: correct it on main and make a new release; leave the tag as it is."
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", type=pathlib.Path, default=REPO, help="the checkout (default: this one)")
    sub = ap.add_subparsers(dest="command", required=True)
    arc = sub.add_parser("archive", help="write the sources with the built viewer, and the checksum")
    arc.add_argument("--out", type=pathlib.Path, required=True, help="the folder to write to")
    arc.add_argument("--worktree", action="store_true", help="changed and new files too, not the commit")
    che = sub.add_parser("check", help="look into the finished wheel, sdist and archive")
    che.add_argument("--dist", type=pathlib.Path, required=True, help="the folder with the wheel and the sdist")
    che.add_argument("--archive", type=pathlib.Path, required=True)
    args = ap.parse_args(argv)
    if args.command == "archive":
        make_archive(args.root, args.out, args.worktree)
        return 0
    return check(args.root, args.dist, args.archive)


if __name__ == "__main__":
    raise SystemExit(main())
