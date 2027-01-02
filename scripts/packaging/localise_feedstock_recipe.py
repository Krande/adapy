"""Point a conda-forge feedstock recipe at an archive of a local checkout instead of a released one.

WHY THIS EXISTS. Everything adapy's own suite runs, it runs from a checkout — so no
test of ours can see what the *package* contains. Two real failures came from
exactly that blind spot:

  * `ada-py` shipped with zero migration `.sql` files, because
    `[tool.setuptools.package-data]` did not name them. Every test passed; the
    deployed package could not migrate a database.
  * the 0.67.0 feedstock build failed on two DEXPI tests that load
    `scripts/codegen/gen_dexpi_examples.py`, which the recipe does not ship as a test file.
    Found after the release was cut, by the feedstock, not by us.

Both are packaging faults, and the only thing that can catch a packaging fault is
building the package. This rewrites the feedstock's recipe so `rattler-build` builds
THIS checkout rather than a published tarball, which makes the feedstock's own
definition — what is installed, which test files ship, which tests it runs — a thing
CI can check before a release rather than after.

The archive is the kind a release carries (release_packages.py makes both), taken by address and checksum like a
released one, so what is unpacked and built here is what conda-forge will unpack and build.

The rewrite is deliberately textual and minimal. A YAML round-trip would drop the
recipe's comments, and those comments are load-bearing: one of them records why a
particular test is deselected. What changes: the source, the version, and the range of the
`ada-cpp` run requirement; the output names each.

The `ada-cpp` range comes from the pins in pixi.toml (``--pixi``), so the package is tested with the
ada-cpp this checkout is developed against: neither a newer release the pins don't allow yet, nor the
older one a range in the published recipe still asks for. The published package follows the feedstock's
own recipe, so when that recipe says anything else, a GitHub warning gives the line it needs.

``--test-workers N`` also changes how the packaged tests are run, never which: N at a time instead of
one, and without the coverage report nothing here reads. A pull request waits for this run; the
feedstock's own build keeps the recipe as it is.
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys

#: Matches the whole `source:` block of a v1 recipe that fetches a tarball. Anchored
#: on the key at column 0 and terminated by the next top-level key, so an indented
#: `url:` elsewhere in the file cannot be mistaken for it. Each body line matches ONE
#: way: one blank, then the rest of the line. `[ \t]+.*` let a run of blanks split
#: between the two terms in every possible way, which backtracks exponentially on a
#: block of whitespace-only lines with no top-level key after it (CodeQL py/redos).
_SOURCE_BLOCK = re.compile(
    r"^source:\n(?:[ \t][^\n]*\n|\n)*?(?=^[A-Za-z_]|\Z)",
    re.MULTILINE,
)

_VERSION_LINE = re.compile(r'^(?P<indent>\s*)version:\s*"[^"]*"\s*$', re.MULTILINE)


#: The packaged suite's own command, and the requirement its plugin is listed after.
_PYTEST_TESTS = re.compile(r"^(?P<lead>\s*- pytest tests)(?= )(?P<rest>[^\n]*)$", re.MULTILINE)
_PYTEST_REQUIREMENT = re.compile(r"^(?P<indent>[ \t]*)- pytest[ \t]*$", re.MULTILINE)
_COVERAGE = re.compile(r" --cov(?:-report)?=\S+")

#: The pins of the environments that follow ada-cpp's releases. The cross-kernel environment stays on
#: an older ada-cpp on purpose, and its pin has no such mark.
_ADACPP_PIN = re.compile(r'^ada-cpp = "(?P<range>[^"\n]+)"[ \t]*# release-watch: adacpp[ \t]*$', re.MULTILINE)
#: The recipe's requirement, with or without a range; `ada-cpp-something` is another package.
_ADACPP_REQUIREMENT = re.compile(
    r"^(?P<lead>[ \t]*- ada-cpp)(?![\w.-])(?P<range>[^#\n]*)(?P<comment>#[^\n]*)?$", re.MULTILINE
)


class RecipeRewriteError(RuntimeError):
    """The recipe did not look the way this tool needs it to."""


def localise(recipe_text: str, archive: str, sha256: str, version: str | None = None) -> str:
    """Return `recipe_text` with its source replaced by the file `archive`, an absolute path where it is built.

    ``version`` overrides ``context.version`` when given. That matters because the
    original value is the released version, and building a checkout that is ahead of
    it would produce a package claiming to be the older one — which is exactly the
    confusion this whole tool exists to remove.
    """
    if "source:" not in recipe_text:
        raise RecipeRewriteError("no `source:` block found; is this a v1 recipe?")

    replacement = (
        "source:\n"
        "  # Rewritten by scripts/packaging/localise_feedstock_recipe.py: build THIS checkout\n"
        "  # rather than a published tarball, so packaging faults are visible before\n"
        "  # a release rather than after one.\n"
        f"  url: file://{archive}\n"
        f"  sha256: {sha256}\n"
        # The blank line the original block ended with, so the file reads the same
        # way after rewriting as it did before.
        + "\n"
    )
    # A FUNCTION, not the string: `re.sub` reads backslashes in a replacement as
    # escapes, so a path with one (`C:\work\adapy`) either corrupts the
    # output or raises `bad escape \w`. Returning it from a lambda takes it
    # literally, which is the only correct reading of a filesystem path.
    new_text, count = _SOURCE_BLOCK.subn(lambda _: replacement, recipe_text, count=1)
    if count != 1:
        raise RecipeRewriteError("could not isolate the `source:` block")
    if len(re.findall(r"^[ \t-]*url:", new_text.split("outputs:", 1)[0], re.MULTILINE)) != 1:
        raise RecipeRewriteError("the recipe still fetches another url after rewriting")

    if version is not None:
        # Only the FIRST version line, which is `context.version`. The outputs refer
        # to it through `${{ version }}` and must keep doing so.
        new_text, n = _VERSION_LINE.subn(lambda m: f'{m.group("indent")}version: "{version}"', new_text, count=1)
        if n != 1:
            raise RecipeRewriteError("could not find `context.version` to override")
    return new_text


def run_tests_in_parallel(recipe_text: str, workers: int) -> str:
    """Return `recipe_text` with its packaged tests run `workers` at a time, without coverage.

    A recipe that already says how many (``-n``), or whose test command isn't recognised, is returned
    as it is: that build is slow, not wrong, and a pull request must not fail over it.
    """
    command = _PYTEST_TESTS.search(recipe_text)
    requirement = _PYTEST_REQUIREMENT.search(recipe_text)
    if not command or not requirement or re.search(r" -n[ =]?\w", command["rest"]):
        return recipe_text
    faster = f"{command['lead']} -n {workers}{_COVERAGE.sub('', command['rest'])}"
    text = recipe_text[: command.start()] + faster + recipe_text[command.end() :]
    if "- pytest-xdist" not in text:
        text = _PYTEST_REQUIREMENT.sub(lambda m: f"{m[0]}\n{m['indent']}- pytest-xdist", text, count=1)
    return text


def adacpp_pin(pixi_toml: pathlib.Path) -> str:
    """The ada-cpp range this checkout's environments are held at."""
    ranges = {m["range"] for m in _ADACPP_PIN.finditer(pixi_toml.read_text(encoding="utf-8"))}
    if not ranges:
        raise RecipeRewriteError(f"no `ada-cpp` pin marked `# release-watch: adacpp` in {pixi_toml}")
    if len(ranges) > 1:
        raise RecipeRewriteError(f"the `ada-cpp` pins in {pixi_toml} disagree: {', '.join(sorted(ranges))}")
    return ranges.pop()


def pin_adacpp(recipe_text: str, pin: str) -> tuple[str, str]:
    """Return `recipe_text` with its `ada-cpp` requirement at `pin`, and the range it had ("" for none)."""
    found = list(_ADACPP_REQUIREMENT.finditer(recipe_text))
    if len(found) != 1:
        raise RecipeRewriteError(f"expected one `- ada-cpp` requirement in the recipe, found {len(found)}")
    requirement = found[0]
    own = requirement["range"].strip()
    comment = f"  {requirement['comment']}" if requirement["comment"] else ""
    line = f"{requirement['lead']} {pin}{comment}"
    return recipe_text[: requirement.start()] + line + recipe_text[requirement.end() :], own


def project_version(pyproject: pathlib.Path) -> str:
    """The version this checkout declares, so the built package is named honestly."""
    text = pyproject.read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not match:
        raise RecipeRewriteError(f'no `version = "..."` in {pyproject}')
    return match.group(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recipe", type=pathlib.Path, help="the feedstock's recipe/recipe.yaml")
    parser.add_argument("--archive", required=True, help="absolute path of the archive, where the recipe is built")
    parser.add_argument("--sha256", required=True, help="the archive's checksum")
    parser.add_argument("--pyproject", type=pathlib.Path, default=None, help="take the version from here")
    parser.add_argument("--pixi", type=pathlib.Path, required=True, help="take the ada-cpp range from this pixi.toml")
    parser.add_argument("-o", "--output", type=pathlib.Path, default=None, help="write here (default: in place)")
    parser.add_argument("--test-workers", type=int, default=0, help="run the packaged tests this many at a time")
    args = parser.parse_args(argv)

    version = project_version(args.pyproject) if args.pyproject else None
    rewritten = localise(args.recipe.read_text(encoding="utf-8"), args.archive, args.sha256, version)
    pin = adacpp_pin(args.pixi)
    rewritten, own = pin_adacpp(rewritten, pin)
    if args.test_workers:
        faster = run_tests_in_parallel(rewritten, args.test_workers)
        print(
            "the packaged tests run "
            + ("as the recipe says" if faster == rewritten else f"{args.test_workers} at a time")
        )
        rewritten = faster
    (args.output or args.recipe).write_text(rewritten, encoding="utf-8")
    print(f"recipe now builds {args.archive}" + (f" as version {version}" if version else ""))
    print(f"recipe now requires ada-cpp {pin}, the pin in {args.pixi}")
    if own != pin:
        print(
            "::warning title=ada-cpp range of the feedstock::"
            f"The feedstock's recipe has `- ada-cpp{f' {own}' if own else ''}`, this checkout pins {pin}. "
            f"With the release that carries this pin, the recipe needs the line: - ada-cpp {pin}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
