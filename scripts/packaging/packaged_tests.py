"""Lay out the feedstock recipe's own test run for some test files, without building the package.

A test that reads a file the package doesn't ship (``scripts/``, ``src/``) passes in every run from a checkout and
fails in the package's. Only the files around the tests decide that, so for a change of tests it is enough to run
those tests in the same surroundings. scripts/packaging/feedstock_build.sh does it, when it is given the test files.

Everything comes from the recipe: which files are shipped beside the tests, what is installed, and pytest's options.
A second list here would go stale without anyone noticing. So a recipe this can't read is an error, never a guess.

Written to the output folder:
  tests/, files/, ...   in ``test/``: what the recipe ships for its test run, and nothing else
  pixi.toml             two environments: ``build`` makes the wheel, ``test`` runs the tests
  pytest-arguments      the recipe's pytest arguments for these files, each ended by a NUL; empty when the recipe
                        leaves all of them out

Needs PyYAML and nothing else.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import shlex
import shutil
import sys
from typing import Any, NamedTuple

import yaml

_CONTEXT_VALUE = re.compile(r"\$\{\{\s*(\w+)\s*\}\}")
_OTHER_OUTPUT = re.compile(r"\$\{\{\s*pin_subpackage\(\s*[\"']([\w.-]+)[\"'].*\)\s*\}\}")
_REQUIREMENT = re.compile(r"([\w.-]+)(?:\s+([^\s\[\]]+))?")


class RecipeError(RuntimeError):
    """The recipe does not look the way this tool needs it to."""


class TestRun(NamedTuple):
    files: list[str]  #: files and folders of the source that lie beside the tests
    build: dict[str, str]  #: conda requirements (name: range) to build the wheel
    test: dict[str, str]  #: conda requirements to run the tests
    options: list[str]  #: pytest's arguments, without the paths to test


def _strings(value: Any, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(entry, str) for entry in value):
        raise RecipeError(f"{what} is not a plain list: {value!r}")
    return value


def _requirements(entries: list[str]) -> dict[str, str]:
    ranges: dict[str, list[str]] = {}
    for entry in entries:
        match = _REQUIREMENT.fullmatch(entry.strip())
        if not match:
            raise RecipeError(f"requirement not understood: {entry!r}")
        ranges.setdefault(match[1], []).extend([match[2]] if match[2] else [])
    return {name: ",".join(dict.fromkeys(found)) or "*" for name, found in ranges.items()}


def read_recipe(text: str) -> TestRun:
    """The recipe's test run: of the one output that ships files of the source for its tests."""
    recipe = yaml.safe_load(text)
    context = recipe.get("context", {})

    def fill(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: fill(entry) for key, entry in value.items()}
        if isinstance(value, list):
            return [fill(entry) for entry in value]
        if isinstance(value, str):
            return _CONTEXT_VALUE.sub(lambda m: str(context.get(m[1], m[0])), value)
        return value

    outputs = {output["package"]["name"]: output for output in fill(recipe.get("outputs", []))}
    runs = [(o, t) for o in outputs.values() for t in o.get("tests", []) if t.get("files", {}).get("source")]
    if len(runs) != 1:
        raise RecipeError(f"expected one test run with files of the source, found {len(runs)}")
    output, test = runs[0]

    files = _strings(test["files"]["source"], "the test run's files")
    for entry in files:
        path = pathlib.PurePosixPath(entry)
        if re.search(r"[*?\[\]{}$!]", entry) or path.is_absolute() or ".." in path.parts or not path.parts:
            raise RecipeError(f"only plain files and folders are understood, not {entry!r}")

    # The package's own outputs are what the wheel is; everything else is installed from the channel.
    own, wanted = [], []
    for entry in _strings(output["requirements"]["run"], "the run requirements"):
        pinned = _OTHER_OUTPUT.fullmatch(entry)
        own.append(pinned[1]) if pinned else wanted.append(entry)
    if len(own) != 1 or own[0] not in outputs:
        raise RecipeError(f"expected one output of this recipe among the run requirements, found {own}")
    library = outputs[own[0]]["requirements"]
    wanted += _strings(library.get("run", []), "the library's run requirements")
    wanted += _strings(test.get("requirements", {}).get("run", []), "the test requirements")

    script = _strings(test["script"], "the test script")
    command = shlex.split(script[0]) if len(script) == 1 else []
    if command[:2] != ["pytest", "tests"]:
        raise RecipeError(f"expected `pytest tests ...` as the only test command, found {script}")
    if any(re.match(r"--ignore(-glob|$)", option) for option in command):
        raise RecipeError(f"only --ignore=PATH is understood, found {script}")
    return TestRun(
        files, _requirements(_strings(library["host"], "the host requirements")), _requirements(wanted), command[2:]
    )


def pixi_manifest(run: TestRun) -> str:
    def table(name: str, requirements: dict[str, str]) -> str:
        # A JSON string is a TOML string.
        lines = [f"{json.dumps(package)} = {json.dumps(wanted)}\n" for package, wanted in requirements.items()]
        return f"\n[feature.{name}.dependencies]\n{''.join(lines)}"

    return (
        '[workspace]\nname = "packaged-tests"\nchannels = ["conda-forge"]\nplatforms = ["linux-64"]\n'
        "\n[environments]\n"
        'build = { features = ["build"], no-default-feature = true }\n'
        'test = { features = ["test"], no-default-feature = true }\n'
    ) + "".join(table(name, wanted) for name, wanted in (("build", run.build), ("test", run.test)))


def left_out(path: str, options: list[str]) -> bool:
    """Does the recipe ``--ignore`` this file? pytest itself runs an ignored file that it is given by name."""
    ignored = [option.partition("=")[2] for option in options if option.startswith("--ignore=")]
    return any(pathlib.PurePosixPath(path).is_relative_to(entry) for entry in ignored)


def lay_out(run: TestRun, source: pathlib.Path, tests: list[str], output: pathlib.Path) -> None:
    """Write the run for ``tests`` to ``output``, a folder that doesn't exist yet."""
    beside = output / "test"
    beside.mkdir(parents=True)
    for entry in run.files:
        # Copies, not links: a test finds the repository from the resolved path of its own file.
        if (source / entry).is_dir():
            shutil.copytree(source / entry, beside / entry, symlinks=True)
        elif (source / entry).is_file():
            (beside / entry).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / entry, beside / entry)
        else:
            raise RecipeError(f"the recipe ships {entry!r}, which is not in {source}")
    for path in tests:
        parts = pathlib.PurePosixPath(path).parts
        plain = parts[:1] == ("tests",) and ".." not in parts and path.endswith(".py")
        if not (plain and (beside / path).is_file()):
            raise RecipeError(f"{path!r} is not one of the tests the recipe ships")
    (output / "pixi.toml").write_text(pixi_manifest(run), encoding="utf-8")
    wanted = [path for path in tests if not left_out(path, run.options)]
    arguments = "".join(f"{argument}\0" for argument in ([*wanted, *run.options] if wanted else []))
    (output / "pytest-arguments").write_text(arguments, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("recipe", type=pathlib.Path, help="the feedstock's recipe/recipe.yaml")
    parser.add_argument("--source", type=pathlib.Path, required=True, help="the source the recipe packages")
    parser.add_argument("--output", type=pathlib.Path, required=True, help="folder to create")
    parser.add_argument("tests", nargs="+", help="test files, relative to the source")
    args = parser.parse_args(argv)
    lay_out(read_recipe(args.recipe.read_text(encoding="utf-8")), args.source, args.tests, args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
