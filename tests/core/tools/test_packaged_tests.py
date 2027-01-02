"""Running some tests beside what the feedstock's recipe ships, without building the package."""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import tomllib

import pytest

_TOOLS = pathlib.Path(__file__).resolve().parents[3] / "scripts" / "packaging"
# At module level, before the import below: a packaged test run ships no scripts/, and marks are read after it.
if not (_TOOLS / "packaged_tests.py").is_file():
    pytest.skip("tests the repository's scripts/, which a packaged test run does not ship", allow_module_level=True)
pytest.importorskip("yaml")

sys.path.insert(0, str(_TOOLS))

from packaged_tests import (  # noqa: E402
    RecipeError,
    lay_out,
    main,
    pixi_manifest,
    read_recipe,
)

RECIPE = """\
schema_version: 1
context:
  name: some-lib
  python_min: "3.11"
outputs:
  - package:
      name: ${{ name }}-core
    requirements:
      host:
        - pip
        - python ${{ python_min }}.*
      run:
        - python >=${{ python_min }}
  - package:
      name: ${{ name }}
    requirements:
      run:
        - python >=${{ python_min }}
        - numpy
        - a-kernel >=0.63.1,<0.64
        - ${{ pin_subpackage("some-lib-core", exact=True) }}
    tests:
      - python:
          imports:
            - some_lib
      - files:
          source:
            - tests
            - files
        requirements:
          run:
            - python ${{ python_min }}.*
            - pytest
        script:
          # why one is left out
          - pytest tests --ignore=tests/slow --deselect
            tests/test_ships.py::test_left_out
"""

#: Reads a file of the repository, as any test in a checkout can.
READS = """\
import pathlib
SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "tool.py"
def test_reads_a_script():
    assert SCRIPT.read_text()
"""
SKIPS = """\
import pathlib
import pytest
SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "tool.py"
if not SCRIPT.is_file():
    pytest.skip("needs the repository", allow_module_level=True)
def test_reads_a_script():
    assert SCRIPT.read_text()
"""
SHIPS = """\
import pathlib
def test_reads_a_shipped_file():
    assert (pathlib.Path(__file__).resolve().parents[1] / "files" / "model.txt").read_text() == "model"
def test_left_out():
    assert False
"""


@pytest.fixture
def source(tmp_path) -> pathlib.Path:
    root = tmp_path / "source"
    contents = {
        "files/model.txt": "model",
        "scripts/tool.py": "x = 1\n",
        "src/some_lib/__init__.py": "",
        "tests/test_reads.py": READS,
        "tests/test_skips.py": SKIPS,
        "tests/test_ships.py": SHIPS,
        "tests/slow/test_slow.py": "def test_slow(): assert False\n",
    }
    for path, text in contents.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return root


def _pytest(folder: pathlib.Path, *arguments: str) -> int:
    # Neither run may take its options, nor its root, from the pyproject.toml of the checkout around tmp_path.
    (folder / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "PYTHONPATH"))}
    command = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *arguments]
    return subprocess.run(command, cwd=folder, env=env, capture_output=True, timeout=120).returncode


def _run(source: pathlib.Path, output: pathlib.Path, *tests: str) -> int:
    recipe = source.parent / "recipe.yaml"
    recipe.write_text(RECIPE, encoding="utf-8")
    assert main([str(recipe), "--source", str(source), "--output", str(output), *tests]) == 0
    arguments = (output / "pytest-arguments").read_text(encoding="utf-8").split("\0")
    assert arguments.pop() == ""
    return _pytest(output / "test", *arguments)


def test_a_test_that_reads_a_file_the_package_does_not_ship_fails(source, tmp_path):
    assert _pytest(source, "tests/test_reads.py") == 0
    assert _run(source, tmp_path / "out", "tests/test_reads.py") == 1


def test_a_test_that_skips_without_the_file_passes(source, tmp_path):
    # 5: nothing was left to run, which feedstock_build.sh counts as passed.
    assert _run(source, tmp_path / "skips", "tests/test_skips.py") == 5
    assert _run(source, tmp_path / "both", "tests/test_skips.py", "tests/test_ships.py") == 0


def test_a_test_the_recipe_leaves_out_is_left_out_here(source, tmp_path):
    assert _run(source, tmp_path / "deselected", "tests/test_ships.py") == 0
    assert _run(source, tmp_path / "ignored", "tests/test_ships.py", "tests/slow/test_slow.py") == 0
    lay_out(read_recipe(RECIPE), source, ["tests/slow/test_slow.py"], tmp_path / "none")
    assert (tmp_path / "none" / "pytest-arguments").read_text(encoding="utf-8") == ""


def test_only_what_the_recipe_ships_lies_beside_the_tests(source, tmp_path):
    lay_out(read_recipe(RECIPE), source, ["tests/test_ships.py"], tmp_path / "out")
    assert sorted(p.name for p in (tmp_path / "out" / "test").iterdir()) == ["files", "tests"]


def test_the_requirements_are_the_recipe_s():
    run = read_recipe(RECIPE)
    manifest = tomllib.loads(pixi_manifest(run))
    assert manifest["feature"]["build"]["dependencies"] == {"pip": "*", "python": "3.11.*"}
    assert manifest["feature"]["test"]["dependencies"] == {
        "python": ">=3.11,3.11.*",
        "numpy": "*",
        "a-kernel": ">=0.63.1,<0.64",
        "pytest": "*",
    }
    assert run.options == ["--ignore=tests/slow", "--deselect", "tests/test_ships.py::test_left_out"]


@pytest.mark.parametrize(
    "old, new",
    [
        ("pytest tests --ignore", "python -m pytest tests --ignore"),
        ("--ignore=tests/slow", "--ignore tests/slow"),
        ("--ignore=tests/slow", "--ignore-glob=tests/s*"),
        ("          - pytest tests", "          - echo first\n          - pytest tests"),
        ("            - files\n", "            - files/*.ifc\n"),
        ("            - files\n", "            - ../files\n"),
        ("          source:\n", "          recipe:\n"),
        ('        - ${{ pin_subpackage("some-lib-core", exact=True) }}\n', ""),
        ("        - numpy\n", "        - if: linux\n          then: numpy\n"),
        ("        - numpy\n", "        - ${{ compiler('c') }}\n"),
    ],
)
def test_a_recipe_of_another_shape_is_an_error(old, new):
    assert RECIPE.count(old) == 1
    with pytest.raises(RecipeError):
        read_recipe(RECIPE.replace(old, new))


def test_what_is_not_in_the_source_is_an_error(source, tmp_path):
    run = read_recipe(RECIPE)
    (source / "tests" / "data.txt").write_text("x", encoding="utf-8")
    (source / "files" / "tool.py").write_text("x = 1\n", encoding="utf-8")
    refused = (
        "tests/test_none.py",
        "scripts/tool.py",
        "tests/../scripts/tool.py",
        "tests/../files/model.txt",  # shipped, as the next two are, but no test
        "tests/../files/tool.py",
        "tests/data.txt",
        "--help",
    )
    for number, path in enumerate(refused):
        with pytest.raises(RecipeError):
            lay_out(run, source, [path], tmp_path / str(number))
    with pytest.raises(RecipeError):
        lay_out(run._replace(files=["tests", "gone"]), source, ["tests/test_ships.py"], tmp_path / "gone")


#: Stands in for git, python3 and pixi: writes down where it was called and with what, and leaves behind
#: the files the next step of feedstock_build.sh reads.
STAND_IN = """\
#!/bin/bash
name="${0##*/}"
printf -v line '%s\\t' "$name" "$PWD" "$@"
printf '%s\\n' "$line" >> "$CALLS"
case "$name $*" in
    "python3 "*"/release_packages.py "*)
        mkdir -p "${@: -1}/adapy-1" && tar -czf "${@: -1}/a.tar.gz" -C "${@: -1}" adapy-1
        echo "0123  a.tar.gz" > "${@: -1}/a.tar.gz.sha256" ;;
    "git -C "*" rev-parse --show-toplevel") echo "$FAKE_REPO" ;;
    "git init "*)
        mkdir -p "${@: -1}/.scripts"
        echo '-v "${FEEDSTOCK_ROOT}":/home/feedstock:rw' > "${@: -1}/.scripts/run_docker_build.sh"
        mkdir -p "${@: -1}/recipe" && touch "${@: -1}/recipe/recipe.yaml" ;;
    "pixi exec "*)
        while [ "$1" != --output ]; do shift; done
        mkdir -p "$2/test" && printf 'tests/test_a.py\\0' > "$2/pytest-arguments" && touch "$2/pixi.toml" ;;
    "pixi run "*) [ -f "$3" ] || { echo "no manifest $3 in $PWD" >&2; exit 1; } ;;
esac
"""


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not shutil.which("bash"),
    reason="runs a bash script for Linux (macOS has bash 3.2, without mapfile)",
)
@pytest.mark.parametrize("tests", ["tests/test_a.py", ""], ids=["some tests", "whole package"])
def test_the_work_folder_may_be_relative_to_any_directory(tmp_path, tests):
    fake_repo, tools, start = (tmp_path / name for name in ("repo", "tools", "start"))
    for folder in (fake_repo, tools, start):
        folder.mkdir(parents=True)
    for name in ("git", "python3", "pixi"):
        (tools / name).write_text(STAND_IN, encoding="utf-8")
        (tools / name).chmod(0o755)
    calls = tmp_path / "calls"
    env = {k: v for k, v in os.environ.items() if not k.startswith("FEEDSTOCK_")}
    env |= {"PATH": f"{tools}{os.pathsep}{env['PATH']}", "CALLS": str(calls), "FAKE_REPO": str(fake_repo)}
    env["FEEDSTOCK_TESTS"] = tests
    command = ["bash", str(_TOOLS / "feedstock_build.sh"), "new/work"]
    result = subprocess.run(command, cwd=start, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr

    feedstock = start.resolve() / "new" / "work" / "ada-py-feedstock"
    called = [line.rstrip("\t").split("\t") for line in calls.read_text(encoding="utf-8").splitlines()]
    # The archive lies inside the feedstock, and the recipe takes it from where the build sees it.
    (archive,) = [call for call in called if call[2].endswith("/release_packages.py")]
    assert archive[3:] == ["--root", str(fake_repo), "archive", "--worktree", "--out", f"{feedstock}/adapy-source"]
    (localised,) = [call for call in called if call[2].endswith("/localise_feedstock_recipe.py")]
    seen_at = f"{feedstock}" if tests else "/home/feedstock"
    assert localised[4:8] == ["--archive", f"{seen_at}/adapy-source/a.tar.gz", "--sha256", "0123"]
    run = feedstock / "build_artifacts" / "packaged-tests"
    if tests:
        manifest = ["--manifest-path", str(run / "pixi.toml")]
        assert called[-1] == [
            "pixi",
            str(run / "test"),
            "run",
            *manifest,
            "--environment",
            "test",
            "pytest",
            tests,
            "-rs",
        ]
    else:
        assert called[-1] == ["python3", str(feedstock), "build-locally.py", "linux_64_"]
