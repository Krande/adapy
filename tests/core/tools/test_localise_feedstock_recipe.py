"""The feedstock recipe, pointed at a checkout.

Everything adapy's suite runs, it runs from a checkout — so nothing we test can see
what the PACKAGE contains. Two real failures came out of that blind spot: `ada-py`
shipping with zero migration `.sql` files, and the 0.67.0 feedstock build failing on
DEXPI tests that load a script the recipe does not ship. Both were found after the
fact, by something other than us.

The rewrite these tests cover is what lets CI build the feedstock's own recipe
against this checkout, so a packaging fault shows up before a release rather than
after one. It is textual on purpose — a YAML round-trip drops the recipe's comments,
and one of those records why a test is deselected — which is exactly why the shape
of what it edits is worth pinning.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

_TOOLS = pathlib.Path(__file__).resolve().parents[3] / "scripts" / "packaging"

# SKIPPED AT MODULE LEVEL, before the import below, because the thing it imports is
# not in the package. The recipe ships `tests` and `files`; `scripts/` is not among
# them, so in a packaged test run this module raises ModuleNotFoundError during
# COLLECTION -- and a `pytestmark` skip cannot help, because collection has already
# failed by the time marks are read.
#
# Found by the conda-package job on its first run, against this very commit. That is
# the same fault class the job exists to catch, and this module happened to be an
# instance of it: a test about the repository, unable to run anywhere else.
if not (_TOOLS / "localise_feedstock_recipe.py").is_file():
    pytest.skip(
        "tests the repository's scripts/, which a packaged test run does not ship",
        allow_module_level=True,
    )

sys.path.insert(0, str(_TOOLS))

from localise_feedstock_recipe import (  # noqa: E402
    RecipeRewriteError,
    adacpp_pin,
    localise,
    main,
    pin_adacpp,
    project_version,
    run_tests_in_parallel,
)

SHA = "a" * 64
RECIPE = """schema_version: 1

context:
  name: ada-py
  version: "0.64.1"
  python_min: "3.11"

recipe:
  name: ${{ name }}
  version: ${{ version }}

source:
  url: https://github.com/Krande/adapy/archive/v${{ version }}.tar.gz
  sha256: 1088444dcb0c07895bf821c8c128c0f3f94bf60f587ec5f42121a1be3544c17c

build:
  number: 0

outputs:
  - package:
      name: ${{ name }}-core
    tests:
      - files:
          source:
            - tests
            - files
        script:
          # it is a repo lint, not a package test.
          - pytest tests --deselect tests/core/cad/test_tess_env_defaults.py::test_x
"""


def test_the_released_archive_is_replaced_by_the_one_of_the_checkout():
    out = localise(RECIPE, "/work/adapy.tar.gz", SHA)
    # Neither half of the old fetch may survive, or this whole check would silently test
    # the released package again.
    source = [line.strip() for line in out.split("build:", 1)[0].split("source:\n")[1].splitlines()]
    assert [line for line in source if line and not line.startswith("#")] == [
        "url: file:///work/adapy.tar.gz",
        f"sha256: {SHA}",
    ]


def test_the_comments_survive():
    # The rewrite is textual precisely to keep these. The deselect comment is the
    # only record of WHY that test is excluded from the package build; a YAML
    # round-trip would drop it and the next person would delete the deselect.
    out = localise(RECIPE, "/work/adapy.tar.gz", SHA)
    assert "it is a repo lint, not a package test." in out


def test_the_version_can_be_overridden_and_only_the_context_one_moves():
    # Building a checkout ahead of the released version while still claiming the old
    # number is the confusion this tool exists to remove.
    out = localise(RECIPE, "/work/adapy.tar.gz", SHA, version="0.67.0")
    assert 'version: "0.67.0"' in out
    assert 'version: "0.64.1"' not in out
    # The outputs refer to it indirectly and must keep doing so, or the built
    # package's name stops tracking the context.
    assert "version: ${{ version }}" in out


def test_the_version_is_left_alone_when_not_asked_for():
    out = localise(RECIPE, "/work/adapy.tar.gz", SHA)
    assert 'version: "0.64.1"' in out


def test_the_rest_of_the_recipe_is_untouched():
    out = localise(RECIPE, "/work/adapy.tar.gz", SHA, version="0.67.0")
    for fragment in ("schema_version: 1", "name: ada-py", "python_min:", "- tests", "- files", "number: 0"):
        assert fragment in out, fragment


def test_a_recipe_with_no_source_is_refused_rather_than_silently_built():
    # Building the wrong thing is worse than not building: a recipe this cannot
    # localise would fetch the released tarball and report a pass that says nothing
    # about the checkout.
    with pytest.raises(RecipeRewriteError, match="no `source:` block"):
        localise("schema_version: 1\ncontext:\n  name: x\n", "/work/adapy.tar.gz", SHA)


def test_the_version_override_refuses_when_there_is_nothing_to_override():
    with pytest.raises(RecipeRewriteError, match="context.version"):
        localise("source:\n  url: x\n\nbuild:\n  number: 0\n", "/work/adapy.tar.gz", SHA, version="1.0.0")


def test_the_project_version_is_read_from_pyproject(tmp_path):
    p = tmp_path / "pyproject.toml"
    p.write_text('[project]\nname = "ada-py"\nversion = "1.2.3"\n', encoding="utf-8")
    assert project_version(p) == "1.2.3"


def test_a_pyproject_without_a_version_is_an_error(tmp_path):
    p = tmp_path / "pyproject.toml"
    p.write_text('[project]\nname = "ada-py"\n', encoding="utf-8")
    with pytest.raises(RecipeRewriteError):
        project_version(p)


def test_it_localises_the_real_feedstock_recipe_shape(tmp_path):
    """A guard against the recipe drifting away from what this can rewrite.

    The upstream recipe is not vendored here, so this uses the shape above — but the
    assertion that matters is that a rewrite leaves NO fetch behind, which is the
    thing that would make the check pass while testing the released package.
    """
    out = localise(RECIPE, str(tmp_path), SHA, version="9.9.9")
    assert out.count("url:") == 1
    assert "https://github.com/" not in out


def test_the_source_block_pattern_does_not_backtrack_on_blank_lines():
    """CodeQL py/redos: `[ \\t]+.*` let a run of blanks split between the two terms in every
    possible way, so a `source:` followed by whitespace-only lines and no top-level key took
    exponential time. Each body line now matches one way; this must be instant."""
    import time

    from localise_feedstock_recipe import _SOURCE_BLOCK

    hostile = "source:\n" + "\t\t\n" * 40 + "\t"  # no newline, no top-level key: the match must fail
    t0 = time.perf_counter()
    _SOURCE_BLOCK.search(hostile)
    assert time.perf_counter() - t0 < 0.5


TESTS = """      - files:
          source:
            - tests
        requirements:
          run:
            - pytest
            - pytest-cov
        script:
          - pytest tests --ignore=tests/fem --cov=ada --cov-report=xml --deselect
            tests/a.py::test_b
"""


def test_the_packaged_tests_run_in_parallel_without_coverage():
    assert run_tests_in_parallel(TESTS, 4) == TESTS.replace(
        "            - pytest\n", "            - pytest\n            - pytest-xdist\n"
    ).replace("pytest tests --ignore=tests/fem --cov=ada --cov-report=xml", "pytest tests -n 4 --ignore=tests/fem")


@pytest.mark.parametrize(
    "text", [RECIPE, TESTS.replace("pytest tests ", "pytest tests -n auto "), TESTS.replace("pytest tests", "ada test")]
)
def test_a_recipe_that_needs_no_change_or_is_not_recognised_runs_as_it_is(text):
    assert run_tests_in_parallel(text, 4) == text


PIN = ">=2.1.0,<2.2"
PIXI = f"""[feature.xkernel.dependencies]
ada-cpp = ">=1.4.0,<1.5"

[feature.runtime.dependencies]
ada-cpp = "{PIN}"  # release-watch: adacpp

[feature.kernel.dependencies]
ada-cpp = "{PIN}"  # release-watch: adacpp
"""
REQUIREMENTS = """    requirements:
      run:
        - numpy
        # The CAD kernel: ada-cpp rather than another one.
        - ada-cpp
        - ada-cpp-something >=1
        - python-gmsh
"""


def _run_main(tmp_path, recipe: str) -> str:
    """The recipe that main() writes for `recipe`, with the pins of PIXI."""
    (tmp_path / "recipe.yaml").write_text(recipe, encoding="utf-8")
    (tmp_path / "pixi.toml").write_text(PIXI, encoding="utf-8")
    source = ["--archive", "/work/adapy.tar.gz", "--sha256", SHA]
    assert main([str(tmp_path / "recipe.yaml"), *source, "--pixi", str(tmp_path / "pixi.toml")]) == 0
    return (tmp_path / "recipe.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize("own", ["", ">=2.0.1,<2.1", "2.0.*"])
def test_adacpp_gets_the_pinned_range_and_a_warning_gives_the_line(tmp_path, capsys, own):
    recipe = RECIPE + REQUIREMENTS.replace("- ada-cpp\n", f"- ada-cpp {own}".rstrip() + "\n")

    out = _run_main(tmp_path, recipe)

    # The comment and the package with a longer name stay; only the requirement's own line changes.
    assert out.endswith(REQUIREMENTS.replace("- ada-cpp\n", f"- ada-cpp {PIN}\n"))
    printed = capsys.readouterr().out.splitlines()
    assert f"recipe now requires ada-cpp {PIN}, the pin in {tmp_path / 'pixi.toml'}" in printed
    (warning,) = [line for line in printed if line.startswith("::warning")]
    assert f"`{f'- ada-cpp {own}'.rstrip()}`" in warning
    assert warning.endswith(f": - ada-cpp {PIN}")


def test_a_recipe_with_the_pinned_range_gets_no_warning(tmp_path, capsys):
    requirements = REQUIREMENTS.replace("- ada-cpp\n", f"- ada-cpp {PIN}\n")
    assert _run_main(tmp_path, RECIPE + requirements).endswith(requirements)
    printed = capsys.readouterr().out
    assert f"requires ada-cpp {PIN}" in printed
    assert "::warning" not in printed


def test_a_comment_behind_the_adacpp_requirement_stays():
    assert pin_adacpp("  - ada-cpp >=1  # why\n", PIN) == (f"  - ada-cpp {PIN}  # why\n", ">=1")


@pytest.mark.parametrize("line, found", [("", 0), ("        - ada-cpp\n        - ada-cpp >=1\n", 2)])
def test_a_recipe_without_one_adacpp_requirement_is_refused(line, found):
    with pytest.raises(RecipeRewriteError, match=f"found {found}"):
        pin_adacpp(REQUIREMENTS.replace("        - ada-cpp\n", line), PIN)


def test_the_pin_is_read_beside_the_one_of_the_cross_kernel_environment(tmp_path):
    p = tmp_path / "pixi.toml"
    p.write_text(PIXI, encoding="utf-8")
    assert adacpp_pin(p) == PIN


def test_pins_that_disagree_are_an_error(tmp_path):
    p = tmp_path / "pixi.toml"
    p.write_text(PIXI.replace(PIN, ">=2.0.1,<2.1", 1), encoding="utf-8")
    with pytest.raises(RecipeRewriteError, match="disagree: >=2.0.1,<2.1, >=2.1.0,<2.2"):
        adacpp_pin(p)


def test_a_pixi_toml_without_a_marked_pin_is_an_error(tmp_path):
    p = tmp_path / "pixi.toml"
    p.write_text('ada-cpp = ">=1.4.0,<1.5"\n', encoding="utf-8")
    with pytest.raises(RecipeRewriteError, match="no `ada-cpp` pin"):
        adacpp_pin(p)


def test_both_pins_of_the_real_pixi_toml_are_found_and_agree():
    from localise_feedstock_recipe import _ADACPP_PIN

    pixi = _TOOLS.parents[1] / "pixi.toml"
    assert len(_ADACPP_PIN.findall(pixi.read_text(encoding="utf-8"))) == 2
    assert adacpp_pin(pixi).startswith(">=")
