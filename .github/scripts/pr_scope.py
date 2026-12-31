#!/usr/bin/env python3
"""Has a job of pr-tests.yml something to do for this pull request?

    BASE_SHA=<base commit> pr_scope.py JOB      writes run=true or run=false to $GITHUB_OUTPUT

Each job lists what can NOT change its answer (``Scope.ignored``), less what it reads in there all the same
(``Scope.read``). Everything else runs it: a path no list knows, a diff that fails, a diff that is empty, and any
change of the workflow, its actions or this script. For conda-package it also writes tests=<files> when nothing
but tests of the package can matter to it: those run without building it. A list may only name what the job's tests and builds do not
read; tests/test_workflow_scope_paths.py checks the lists against the tests.

Entries ending in ``/`` are folders, the others are files; ``src/ada/*.py`` is every Python file below src/ada.
Standard library only: it runs on the runner's own Python. The checkout may be shallow.
"""

from __future__ import annotations

import ast
import os
import pathlib
import re
import subprocess
import sys
from typing import NamedTuple

#: What decides and runs the jobs: a change here runs them all.
MACHINERY = (".github/workflows/pr-tests.yml", ".github/actions/", ".github/scripts/")

#: Read by people, or by other workflows. LICENSE, NOTICE and README.md are not here: the package ships them.
PROSE = ("CHANGELOG.md", "CODE_OF_CONDUCT.md", "CONTRIBUTING.md", "docs/", "deputy.toml", ".github/", ".forgejo/")

#: Scripts no job but `test` runs or reads.
TOOLS = ("scripts/diagnostics/", "scripts/docs/", "scripts/profiling/", "scripts/simulation/", "scripts/viewer/")

#: What deploys the images, apart from the viewer's own files.
DEPLOY = (
    "deploy/Dockerfile.docs",
    "deploy/Dockerfile.docs-fast",
    "deploy/Dockerfile.worker",
    "deploy/Dockerfile.worker-fast",
    "deploy/docker-compose.dev.yml",
    "deploy/helm/",
    "deploy/nginx-docs.conf",
    "deploy/remote-workers.md",
    "deploy/worker-trust.md",
)

#: The viewer's worker script. Tests of its Python and the Pyodide checks run it as it is.
PYODIDE_WORKER = "src/frontend/src/utils/pyodide/pyodide_worker.js"


class Scope(NamedTuple):
    ignored: tuple[str, ...]
    read: tuple[str, ...] = ()


JOBS = {
    "browser-shard": Scope(
        ignored=(*PROSE, *TOOLS, *DEPLOY, "examples/", "verification/", "tests/"),
        read=("tests/__init__.py", "tests/conftest.py", "tests/ifcgeom_probe.py", "tests/full/"),
    ),
    "test-fem": Scope(
        ignored=(*PROSE, *TOOLS, "deploy/", "examples/", "src/frontend/", "tests/comms/", "tests/core/", "tests/full/"),
        # Cases both sides classify; the theory the solved models are held to.
        read=("src/frontend/src/__tests__/topo/fixtures/", "tests/core/__init__.py", "tests/core/fem/"),
    ),
    "test-xkernel": Scope(
        ignored=(*PROSE, *TOOLS, "deploy/", "examples/", "src/frontend/", "tests/comms/", "tests/fem/", "tests/full/"),
        read=("src/frontend/src/utils/nativeConvert/",),
    ),
    "test-rest": Scope(
        ignored=(*PROSE, *TOOLS, *DEPLOY, "examples/", "src/frontend/", "tests/fem/", "tests/full/"),
        read=(
            "src/frontend/src/services/compute/executionPolicyModel.ts",
            "src/frontend/src/services/conversion/index.ts",
            "src/frontend/src/utils/partition/algorithmTrace.ts",
        ),
    ),
    "frontend-tests": Scope(
        ignored=(
            *PROSE,
            "deploy/",
            "examples/",
            "files/",
            "scripts/",
            "src/ada/",
            "src/ada_cli/",
            "tests/",
            "verification/",
            "pixi.lock",
            "pixi.toml",
            "pyproject.toml",
            "setup.py",
            "zensical.toml",
        ),
        read=("tests/core/assets/vectors/",),
    ),
    "wasm-parity": Scope(
        ignored=(*PROSE, *TOOLS, *DEPLOY, "examples/", "src/frontend/", "tests/", "verification/", "zensical.toml"),
        read=(
            PYODIDE_WORKER,
            "tests/__init__.py",
            "tests/conftest.py",
            "tests/ifcgeom_probe.py",
            "tests/core/__init__.py",
            "tests/core/cadit/__init__.py",
            "tests/core/cadit/test_genie_curved_shell_glb.py",
            "tests/core/fem/__init__.py",
            "tests/core/fem/results/__init__.py",
            "tests/core/fem/results/lazy_cases/",
            "tests/core/visit/",
        ),
    ),
    # The packaged tests are tests/ less what the recipe ignores, beside files/ alone. Python sources run
    # nothing here: `test` runs the same tests on them, and new files of other kinds are what a package misses.
    # When only tests are left, those run beside the files the recipe ships, and nothing is built
    # (package_tests_alone).
    "conda-package": Scope(
        ignored=(
            *PROSE,
            *TOOLS,
            *DEPLOY,
            "examples/",
            "src/ada/*.py",
            "src/ada_cli/*.py",
            "tests/comms/rest/",
            "tests/examples/",
            "tests/fem/",
            "tests/full/frontend/",
            "verification/",
            "zensical.toml",
        ),
    ),
    "viewer-image": Scope(
        ignored=(
            *PROSE,
            *TOOLS,
            *DEPLOY,
            "examples/",
            "files/",
            "scripts/codegen/",
            "scripts/testing/",
            "src/ada_cli/",
            "tests/",
            "verification/",
            "zensical.toml",
        ),
    ),
    "docs-image": Scope(
        ignored=(
            *PROSE,
            *TOOLS,
            *DEPLOY,
            "examples/",
            "files/",
            "scripts/codegen/",
            "scripts/testing/",
            "tests/",
        ),
        read=(
            "deploy/Dockerfile.docs",
            "deploy/nginx-docs.conf",
            "docs/",
            "examples/mesh_overrides.py",
            "examples/penetration_detail.py",
            "scripts/docs/",
        ),
    ),
}

#: A test file whose name can go through an environment variable and be split at blanks.
TEST_FILE = re.compile(r"tests/(?:[A-Za-z0-9_-]+/)*test_[A-Za-z0-9_]+\.py")
#: With more files than this, building the package takes no longer.
MANY_TESTS = 200

#: For macOS: what decides by its path, and what decides by a changed line that names the platform.
MACOS_PATHS = re.compile(r"(pixi\.toml|pixi\.lock|pyproject\.toml|setup\.py)$|\.github/|scripts/packaging/")
MACOS_CODE = [f"{folder}/*.{ending}" for folder in ("src", "tests", "scripts") for ending in ("py", "sh")]
MACOS_LINE = re.compile(rb"darwin|macos|osx|sys\.platform|platform\.system", re.IGNORECASE)


def _matches(path: str, entries: tuple[str, ...]) -> bool:
    for entry in entries:
        folder, star, ending = entry.partition("*")
        if star:
            if path.startswith(folder) and path.endswith(ending):
                return True
        elif path == entry or (entry.endswith("/") and path.startswith(entry)):
            return True
    return False


def matters(job: str, path: str) -> bool:
    """Can a change of ``path`` change what ``job`` finds?"""
    scope = JOBS[job]
    return _matches(path, MACHINERY) or _matches(path, scope.read) or not _matches(path, scope.ignored)


def decide(job: str, paths: list[str]) -> tuple[bool, str]:
    if not paths:
        return True, "git lists no changed file: running."
    for path in paths:
        if matters(job, path):
            return True, f"{path!r} can matter to {job}: running."
    return False, f"None of the {len(paths)} changed files can matter to {job}: nothing to do."


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE, timeout=300).stdout


def _git_diff(*args: str) -> bytes:
    return _git("diff", "--no-renames", *args)


def fetch_history(base: str) -> None:
    """Give a shallow checkout the commits up to the base, for the merge base. git fetches the few trees and files
    the diff needs when it needs them: a second or two, where a checkout of the whole history takes twenty."""
    if _git("rev-parse", "--is-shallow-repository").strip() == b"true":
        head = _git("rev-parse", "HEAD").decode().strip()
        _git("fetch", "--quiet", "--no-tags", "--unshallow", "--filter=tree:0", "origin", head, base)


def changed_paths(base: str) -> list[str]:
    """What the pull request changes: a renamed file is its old and its new path, and no path is quoted."""
    out = _git_diff("--name-only", "-z", f"{base}...HEAD", "--")
    return [os.fsdecode(path) for path in out.split(b"\0") if path]


class Change(NamedTuple):
    status: str  #: git's letter: A(dded), M(odified), D(eleted), T(ype changed) ...
    mode: str  #: of the new file; 100644 and 100755 are files, 120000 is a link
    path: str


def changes(base: str) -> list[Change]:
    """The changed paths, with what happened to them. A renamed file is a deleted and an added one."""
    fields = [os.fsdecode(field) for field in _git_diff("--raw", "-z", f"{base}...HEAD", "--").split(b"\0")]
    found = []
    for head, path in zip(fields[::2], fields[1::2]):
        _, mode, _, _, status = head.split(" ")
        found.append(Change(status, mode, path))
    return found


def _imports(source: str, modules: set[str]) -> bool:
    """Does this code import one of the modules, by its last name?"""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [getattr(node, "module", None) or "", *(alias.name for alias in node.names)]
            if modules.intersection(part for name in names for part in name.split(".")):
                return True
    return False


def imported_by_others(paths: list[str], root: pathlib.Path) -> bool:
    """Is a changed test file also a helper of a test that didn't change?"""
    modules = {pathlib.PurePosixPath(path).stem for path in paths}
    for file in (root / "tests").rglob("*.py"):
        if file.relative_to(root).as_posix() not in paths:
            source = file.read_text(encoding="utf-8-sig")
            if any(module in source for module in modules) and _imports(source, modules):
                return True
    return False


def package_tests_alone(changed: list[Change], root: pathlib.Path) -> list[str]:
    """The changed test files when they are all there is to run for the package, else nothing: build it.

    What the job ignores anyway (Python sources, docs) does not count here either. Each other file must be a new or
    modified test_*.py among the tests the package runs. A fixture, a conftest.py, a helper, a file that isn't Python,
    and one that is gone can each break a test that did not change.
    """
    changed = [change for change in changed if matters("conda-package", change.path)]
    paths = [change.path for change in changed]
    for status, mode, path in changed:
        if status not in ("A", "M") or not mode.startswith("100"):
            return []
        if not TEST_FILE.fullmatch(path):
            return []
    if len(paths) > MANY_TESTS or imported_by_others(paths, root):
        return []
    return paths


def decide_macos(paths: list[str], diff: bytes) -> tuple[bool, str]:
    """macOS runners are scarce: only the environment, CI, packaging and code that names the platform."""
    if not paths:
        return True, "git lists no changed file: running macOS."
    for path in paths:
        if MACOS_PATHS.match(path):
            return True, f"{path!r} is environment, CI or packaging: running macOS."
    body = False
    for line in diff.split(b"\n"):
        # Added and removed lines only, without the file headers (they hold paths).
        if line.startswith((b"diff ", b"@@")):
            body = line.startswith(b"@@")
        elif body and line[:1] in (b"+", b"-") and MACOS_LINE.search(line):
            return True, "A changed line names the platform: running macOS."
    return False, "Nothing platform-dependent changed: macOS is left to macos-tests.yml."


def main(argv: list[str]) -> int:
    (job,) = argv
    if job != "test-macos" and job not in JOBS:
        raise SystemExit(f"{job!r} has no list in {__file__}")
    base = os.environ.get("BASE_SHA", "")
    tests: list[str] = []
    try:
        fetch_history(base)
        paths = changed_paths(base)
        if job == "test-macos":
            run, why = decide_macos(paths, _git_diff("-U0", f"{base}...HEAD", "--", *MACOS_CODE))
        else:
            run, why = decide(job, paths)
        if job == "conda-package" and run:
            tests = package_tests_alone(changes(base), pathlib.Path.cwd())
            if tests:
                why = f"Only tests can matter to the package ({len(tests)} files): running those, without building it."
    except (OSError, ValueError, SyntaxError, subprocess.SubprocessError) as error:
        # Not "nothing changed": without a list of files nobody knows.
        run, why = True, f"The changed files are not known ({error}): running."
    print(why)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"run={'true' if run else 'false'}\n")
        if tests:
            output.write(f"tests={' '.join(tests)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
