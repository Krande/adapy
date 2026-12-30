"""Which jobs of a pull request have something to do: .github/scripts/pr_scope.py and its lists.

A job that wrongly finds nothing to do is green without having tested anything. So a path on a list must exist (a
moved file would leave its job behind), no test may read a file its job's list calls irrelevant, and whatever the
script can't judge runs the job.
"""

import ast
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]

# Skipped at module level, before anything reads the workflow: the conda package's test run ships
# tests/ without .github/, and collection fails before any mark is read. Keyed on pyproject.toml, not
# on the workflow, so a checkout with a missing pr-tests.yml still fails loudly.
if not (REPO / "pyproject.toml").is_file():
    pytest.skip(
        "checks the repository's .github/ workflows; a packaged test run has no checkout",
        allow_module_level=True,
    )

yaml = pytest.importorskip("yaml")

SCRIPT = REPO / ".github" / "scripts" / "pr_scope.py"
_spec = importlib.util.spec_from_file_location("pr_scope", SCRIPT)
pr_scope = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr_scope)

JOBS = yaml.safe_load((REPO / ".github" / "workflows" / "pr-tests.yml").read_text(encoding="utf-8"))["jobs"]
ACTION = "./.github/actions/pr-scope"
FRONTEND = "src/frontend/src/App.tsx"
PYTHON = "src/ada/api/beams/base_bm.py"


# --- the workflow asks the script -----------------------------------------------------------------


def _scope_steps(job: dict) -> list[dict]:
    return [step for step in job.get("steps", []) if step.get("uses") == ACTION]


def test_every_list_has_its_job_and_every_scope_its_list():
    asked = {name: step["with"]["job"] for name, job in JOBS.items() for step in _scope_steps(job)}
    assert asked == {"macos-scope": "test-macos", **{name: name for name in pr_scope.JOBS}}
    # One decision, in one place.
    assert not any("git diff" in step.get("run", "") for job in JOBS.values() for step in job.get("steps", []))


@pytest.mark.parametrize("name", pr_scope.JOBS)
def test_the_decision_is_made_in_the_job_and_a_missing_answer_runs_it(name):
    checkout, scope, *work = JOBS[name]["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    # A job skipped as a whole counts as passed; the steps are what may be left out.
    assert JOBS[name].get("if") in (None, "${{ !cancelled() }}")
    assert scope["id"] == "scope" and "if" not in scope and "continue-on-error" not in scope
    runs = "steps.scope.outputs.run != 'false'"
    if name == "conda-package":
        *work, setup, tests, build = work
        # One of the two ways runs, and the build when the answer is missing.
        assert setup["if"] == tests["if"] == f"{runs} && steps.scope.outputs.tests != ''"
        assert build["if"] == f"{runs} && steps.scope.outputs.tests == ''"
        # File names of a pull request reach the script through the environment, never through a shell line.
        assert tests["env"] == {"FEEDSTOCK_TESTS": "${{ steps.scope.outputs.tests }}"}
        assert tests["run"] == build["run"] and "${{" not in tests["run"]
    assert work and all(step.get("if") == runs for step in work)


# --- the lists ------------------------------------------------------------------------------------


def _entries() -> list[str]:
    named = {e for scope in pr_scope.JOBS.values() for e in (*scope.ignored, *scope.read)}
    return sorted(named | set(pr_scope.MACHINERY))


@pytest.mark.parametrize("entry", _entries())
def test_a_listed_path_exists(entry):
    folder, star, ending = entry.partition("*")
    path = REPO / folder
    if star:
        assert next(path.rglob(f"*{ending}"), None), f"nothing matches {entry}"
    else:
        assert path.is_dir() if entry.endswith("/") else path.is_file(), f"{entry} is on a list but does not exist"


@pytest.mark.parametrize("job", pr_scope.JOBS)
def test_an_exception_is_one(job):
    scope = pr_scope.JOBS[job]
    for entry in scope.read:
        assert pr_scope._matches(entry, scope.ignored), f"{job}: {entry} is not ignored in the first place"


#: The tests each job runs. frontend-tests, viewer-image and docs-image run none of tests/.
TESTS = {
    "browser-shard": ["tests/full/frontend"],
    "test-fem": ["tests/fem"],
    "test-xkernel": ["tests/core/cad"],
    "test-rest": ["tests/comms/rest"],
    "wasm-parity": [
        "tests/core/cadit/test_genie_curved_shell_glb.py",
        "tests/core/visit/test_glb_export_parity.py",
        "tests/core/fem/results/lazy_cases/test_browser_lazy_bake.py",
    ],
}


def _strings(node: ast.AST) -> list[str]:
    """The constant parts of ``root / "src" / "frontend/x.ts"``, or of a lone string."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _strings(node.left) + _strings(node.right)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    return []


def _named_paths(source: str) -> set[str]:
    """Files and folders of the repository that a test names in a string or a path expression, or imports."""
    tree = ast.parse(source)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.BinOp, ast.Constant)):
            found.add("/".join(_strings(node)))
        elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("tests."):
            module = node.module.replace(".", "/")
            found |= {f"{module}.py", *(f"{module}/{alias.name}.py" for alias in node.names)}
    named = set()
    for path in found:
        if "/" in path and "\n" not in path and len(path) < 300 and not path.startswith(("/", ".")):
            if (REPO / path).is_file():
                named.add(path)
            elif (REPO / path).is_dir():
                named.add(path.rstrip("/") + "/")
    return named


def _test_files(job: str) -> list[pathlib.Path]:
    return [f for p in TESTS[job] for f in ([REPO / p] if p.endswith(".py") else sorted((REPO / p).rglob("*.py")))]


@pytest.mark.parametrize("job", TESTS)
def test_a_job_runs_for_every_file_its_tests_name(job):
    files = _test_files(job)
    assert files
    missed = {}
    for file in files:
        own = file.relative_to(REPO).as_posix()
        for path in {own, *_named_paths(file.read_text(encoding="utf-8-sig"))}:
            # Of a folder, the exceptions below it are what a test there reads.
            below = any(entry.startswith(path) for entry in pr_scope.JOBS[job].read) and path.endswith("/")
            if not below and not pr_scope.matters(job, path):
                missed.setdefault(own, []).append(path)
    assert not missed, f"{job} would not run for these: list them under `read` in {SCRIPT.name}"


def test_paths_are_found_in_expressions_strings_and_imports():
    source = """
from tests.core.fem import theory_models
A = ROOT / "src" / "frontend" / "package.json"
B = (ROOT / "deploy/Dockerfile.viewer").read_text()
C = [ROOT / "docs" / "cli.md", "docs", "no/such/file"]
"""
    assert _named_paths(source) >= {"src/frontend/package.json", "deploy/Dockerfile.viewer", "docs/cli.md"}
    assert "docs/" not in _named_paths(source) and "no/such/file" not in _named_paths(source)


def test_the_pyodide_checks_run_for_the_worker_script_they_run():
    harness = (REPO / "scripts/testing/pyodide-test/worker_fea_harness.js").read_text(encoding="utf-8")
    assert ", ".join(f'"{part}"' for part in pr_scope.PYODIDE_WORKER.split("/")) in harness


@pytest.mark.parametrize("job, dockerfile", [("viewer-image", "Dockerfile.viewer"), ("docs-image", "Dockerfile.docs")])
def test_an_image_is_built_for_everything_it_copies(job, dockerfile):
    lines = (REPO / "deploy" / dockerfile).read_text(encoding="utf-8").splitlines()
    copied = [p for line in lines if line.startswith("COPY ") and "--from" not in line for p in line.split()[1:-1]]
    assert len(copied) > 5
    for path in [f"deploy/{dockerfile}", *copied]:
        # Of src/ as a whole, the image runs the library; the rest of it is not on the list either.
        assert pr_scope.matters(job, path), path


def test_every_job_runs_for_an_unknown_path_and_for_what_decides():
    for job in pr_scope.JOBS:
        for path in ("new_folder/x.py", "new.toml", "src/new_package/x.txt", "deploy/new.yml", "scripts/new/x.sh"):
            known = {"frontend-tests": ("deploy/", "scripts/"), "test-fem": ("deploy/",), "test-xkernel": ("deploy/",)}
            if not path.startswith(known.get(job, ("-",))):
                assert pr_scope.matters(job, path), (job, path)
        for path in (".github/workflows/pr-tests.yml", ".github/scripts/pr_scope.py", ".github/actions/x/action.yml"):
            assert pr_scope.matters(job, path), (job, path)


@pytest.mark.parametrize("path", [FRONTEND, "deploy/Dockerfile.viewer"])
def test_a_viewer_change_starts_the_jobs_that_ship_or_run_it(path):
    # A pull request holds the viewer's sources, not the bundle.
    for job in ("browser-shard", "conda-package", "docs-image", "viewer-image"):
        assert pr_scope.matters(job, path)


@pytest.mark.parametrize(
    "path, idle",
    [
        (FRONTEND, {"test-fem", "test-xkernel", "test-rest", "wasm-parity"}),
        (pr_scope.PYODIDE_WORKER, {"test-fem", "test-xkernel", "test-rest"}),
        ("src/frontend/src/services/compute/executionPolicyModel.ts", {"test-fem", "test-xkernel", "wasm-parity"}),
        (PYTHON, {"frontend-tests", "conda-package"}),
        ("src/ada/comms/rest/migrations/new.sql", {"frontend-tests"}),
        ("docs/index.md", set(pr_scope.JOBS) - {"docs-image"}),
        ("deploy/nginx-docs.conf", set(pr_scope.JOBS) - {"docs-image"}),
        ("tests/core/test_version.py", set(pr_scope.JOBS) - {"conda-package", "test-rest", "test-xkernel"}),
        ("pixi.lock", {"frontend-tests"}),
        ("LICENSE", set()),
    ],
)
def test_who_has_nothing_to_do(path, idle):
    assert {job for job in pr_scope.JOBS if not pr_scope.matters(job, path)} == idle


# --- the script, against a repository -------------------------------------------------------------


def _git(cwd: pathlib.Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _put(root: pathlib.Path, path: str, text: str):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _put(root, PYTHON, "x = 1\n" * 20)
    _put(root, "docs/old.md", "text\n" * 20)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    return root


def _decide(repo: pathlib.Path, job: str, base: str = "HEAD~1", **env: str) -> str:
    output = repo.parent / "output"
    output.unlink(missing_ok=True)
    env = {**os.environ, "BASE_SHA": base, "GITHUB_OUTPUT": str(output), **env}
    result = subprocess.run([sys.executable, str(SCRIPT), job], cwd=repo, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    (line,) = output.read_text().splitlines()
    return line


@pytest.mark.parametrize(
    "path, expected",
    [
        ("docs/new.md", "run=false"),
        (FRONTEND, "run=false"),
        (PYTHON, "run=true"),
        ("unknown/file.txt", "run=true"),
        ("docs/a page.md", "run=false"),  # git quotes neither of these with -z
        ("docs/bjælke æøå.md", "run=false"),
        ("src/ada/a file.py", "run=true"),
        (".github/workflows/pr-tests.yml", "run=true"),
        (".github/scripts/pr_scope.py", "run=true"),
        (".github/workflows/other.yml", "run=false"),
    ],
)
def test_a_changed_file(repo, path, expected):
    _put(repo, path, "changed\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")
    assert _decide(repo, "test-fem") == expected


@pytest.mark.parametrize("old, new", [(PYTHON, "docs/moved.md"), ("docs/old.md", "src/ada/moved.md")])
def test_a_renamed_file_counts_as_its_old_and_its_new_path(repo, old, new):
    (repo / new).parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "mv", old, new)
    _git(repo, "commit", "-qm", "rename")
    # Even where git is set to show the new path alone.
    _git(repo, "config", "diff.renames", "true")
    assert _decide(repo, "test-fem") == "run=true"


def test_a_failed_or_empty_diff_runs_the_job(repo):
    _put(repo, "docs/new.md", "x\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")
    for job in ("test-fem", "test-macos"):
        assert _decide(repo, job) == "run=false"
        assert _decide(repo, job, base="0" * 40) == "run=true"  # not in this clone
        assert _decide(repo, job, base="") == "run=true"
        assert _decide(repo, job, base="HEAD") == "run=true"
        assert _decide(repo, job, PATH="") == "run=true"  # no git at all


def test_a_shallow_checkout_gets_the_history_it_needs(repo, tmp_path):
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-qb", "change")
    for text in ("one\n", "two\n"):
        _put(repo, "docs/new.md", text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", text)
    # The base branch has moved on: its newer change is not the pull request's.
    _git(repo, "checkout", "-q", "-b", "newer", base)
    _put(repo, PYTHON, "x = 2\n")
    _git(repo, "commit", "-qam", "newer")
    newer = _git(repo, "rev-parse", "HEAD")
    # As GitHub allows it.
    _git(repo, "config", "uploadpack.allowFilter", "true")
    _git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth=1", "--branch=change", repo.as_uri(), str(shallow))
    assert _git(shallow, "rev-parse", "--is-shallow-repository") == "true"

    for job in ("test-fem", "test-macos"):
        copy = tmp_path / job
        shutil.copytree(shallow, copy)
        assert _decide(copy, job, base=newer) == "run=false"
        # A remote that does not answer.
        copy = tmp_path / f"{job}-offline"
        shutil.copytree(shallow, copy)
        _git(copy, "remote", "set-url", "origin", (tmp_path / "gone").as_uri())
        assert _decide(copy, job, base=newer) == "run=true"


PACKAGED = "tests/core/test_a.py"


def _package_answer(repo: pathlib.Path) -> list[str]:
    """What conda-package is told about everything since the first commit."""
    output = repo.parent / "output"
    output.unlink(missing_ok=True)
    base = _git(repo, "rev-parse", "start")
    env = {**os.environ, "BASE_SHA": base, "GITHUB_OUTPUT": str(output)}
    subprocess.run([sys.executable, str(SCRIPT), "conda-package"], cwd=repo, env=env, check=True, capture_output=True)
    return output.read_text().splitlines()


@pytest.fixture
def package_repo(repo):
    _put(repo, PACKAGED, "def test_a(): pass\n")
    _put(repo, "tests/core/test_gone.py", "def test_gone(): pass\n" * 9)
    _put(repo, "tests/core/test_shared.py", "SIZE = 1\n")
    _put(repo, "tests/core/test_user.py", "from .test_shared import (\n    SIZE,\n)\n")
    _put(repo, "tests/core/test_other.py", "# as test_a.py does\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "start")
    _git(repo, "tag", "start")
    return repo


def _commit(repo: pathlib.Path):
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")


def test_changed_and_new_tests_alone_run_without_building_the_package(package_repo):
    _put(package_repo, PACKAGED, "def test_a(): assert True\n")
    _put(package_repo, "tests/test_new.py", "def test_new(): pass\n")
    _commit(package_repo)
    assert _package_answer(package_repo) == ["run=true", f"tests={PACKAGED} tests/test_new.py"]


@pytest.mark.parametrize(
    "path",
    [
        "tests/conftest.py",
        "tests/core/conftest.py",
        "tests/core/__init__.py",
        "tests/core/helpers.py",
        "tests/core/a_test.py",
        "tests/core/data/test_model.json",
        "tests/core/test_shared.py",  # another test imports it
        "tests/core/test_a file.py",
        "tests/core/test_a$(id).py",
        "tests/core/test_a\ntests=x.py",
        "files/model.ifc",
        "pyproject.toml",
        "scripts/packaging/feedstock_build.sh",
        ".github/workflows/pr-tests.yml",
        ".github/scripts/pr_scope.py",
        "src/ada/comms/rest/migrations/new.sql",
        "src/ada/resources/data.json",
        FRONTEND,
    ],
)
def test_another_file_that_matters_beside_a_test_builds_the_package(package_repo, path):
    if os.name == "nt" and "\n" in path:
        pytest.skip("no such file name on Windows")
    _put(package_repo, PACKAGED, "def test_a(): assert True\n")
    _put(package_repo, path, "x = 2\n")
    _commit(package_repo)
    assert _package_answer(package_repo) == ["run=true"]


@pytest.mark.parametrize("path", [PYTHON, "src/ada/new.py", "docs/new.md", "tests/fem/test_solver.py"])
def test_what_the_package_job_ignores_does_not_build_it_beside_a_test_either(package_repo, path):
    _put(package_repo, path, "x = 2\n")
    _commit(package_repo)
    assert _package_answer(package_repo) == ["run=false"]  # alone, it runs nothing
    _put(package_repo, PACKAGED, "def test_a(): assert True\n")
    _commit(package_repo)
    assert _package_answer(package_repo) == ["run=true", f"tests={PACKAGED}"]


def test_a_deleted_or_renamed_test_builds_the_package(package_repo):
    _git(package_repo, "mv", "tests/core/test_gone.py", "tests/core/test_moved.py")
    _commit(package_repo)
    assert _package_answer(package_repo) == ["run=true"]
    _git(package_repo, "rm", "-q", "tests/core/test_moved.py")
    _commit(package_repo)
    assert _package_answer(package_repo) == ["run=true"]


def test_a_test_that_became_a_link_builds_the_package(package_repo):
    blob = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"], cwd=package_repo, input=b"x.py", check=True, capture_output=True
    ).stdout.decode()
    _git(package_repo, "update-index", "--add", "--cacheinfo", f"120000,{blob.strip()},tests/core/test_link.py")
    _git(package_repo, "commit", "-qm", "link")
    assert _package_answer(package_repo) == ["run=true"]


def test_very_many_tests_or_an_unreadable_one_build_the_package(package_repo):
    _put(package_repo, "tests/core/test_broken.py", "import test_a (\n")
    _git(package_repo, "add", "-A")
    _git(package_repo, "commit", "-qm", "broken")
    _git(package_repo, "tag", "-f", "start")
    _put(package_repo, PACKAGED, "def test_a(): assert True\n")
    _commit(package_repo)
    assert _package_answer(package_repo) == ["run=true"]
    many = [pr_scope.Change("A", "100644", f"tests/test_n{i}.py") for i in range(pr_scope.MANY_TESTS + 1)]
    assert pr_scope.package_tests_alone(many, package_repo) == []


def test_an_unknown_job_fails(repo):
    result = subprocess.run([sys.executable, str(SCRIPT), "no-such-job"], cwd=repo, capture_output=True, text=True)
    assert result.returncode != 0
