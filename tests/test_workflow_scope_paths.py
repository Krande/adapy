"""Every file path named in a pr-tests.yml scope regex must exist in the repository.

The jobs decide whether to run by grepping the PR's changed files against a regex such as
``grep -qE '^(src/frontend/|scripts/packaging/check_bundle_provenance\\.py$)'``. If a named file is
moved or renamed, that regex silently stops matching and the job is skipped on the PR that changes it.
This test expands the literal alternatives of each such regex and checks that each file exists.
Directory prefixes and anything with a wildcard are not files, so they are left out.
"""

import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = REPO / ".github" / "workflows" / "pr-tests.yml"

# Skipped at module level, before anything reads the workflow: the conda package's test run ships
# tests/ without .github/, and collection fails before any mark is read. Keyed on pyproject.toml, not
# on the workflow, so a checkout with a missing pr-tests.yml still fails loudly.
if not (REPO / "pyproject.toml").is_file():
    pytest.skip(
        "checks the repository's .github/ workflows; a packaged test run has no checkout",
        allow_module_level=True,
    )

# One scope regex per line: grep -qE '^(...)' ; the group body runs to the last ')' before the quote.
_SCOPE_LINE = re.compile(r"grep -qE '\^\((.*)\)'")

# Marks a construct that is not a literal (wildcard, class, repetition). A candidate containing it is
# dropped, so one `.*` alternative does not hide the literal alternatives around it.
_WILD = "\x00"


def _expand(pattern: str) -> list[str]:
    """Return the literal strings the regex body can match, for the subset of regex syntax used here.

    Supports groups ``( ... )`` with ``|`` alternatives, ``(...)?`` optional groups, ``\\x`` escapes of
    a literal character, and ``$`` / ``^`` anchors (ignored). Anything else that is not a literal
    (``.``, ``*``, ``+``, ``[...]``, ``\\d`` ...) makes the candidate containing it unusable (_WILD).
    Malformed patterns raise AssertionError.
    """

    def parse(i: int, in_group: bool) -> tuple[list[str], int]:
        alternatives: list[list[str]] = []
        current = [""]
        while i < len(pattern):
            ch = pattern[i]
            if ch == ")":
                assert in_group, "unbalanced ')'"
                break
            if ch == "|":
                alternatives.append(current)
                current = [""]
                i += 1
            elif ch == "(":
                assert not pattern.startswith("(?", i), "non-capturing or lookaround group"
                group, i = parse(i + 1, True)
                assert i < len(pattern) and pattern[i] == ")", "unterminated group"
                i += 1
                if i < len(pattern) and pattern[i] == "?":
                    group = list(dict.fromkeys(group + [""]))
                    i += 1
                elif i < len(pattern) and pattern[i] in "*+{":
                    group = [_WILD]
                    i += 1
                current = [a + b for a in current for b in group]
            elif ch == "\\":
                assert i + 1 < len(pattern), "trailing backslash"
                nxt = pattern[i + 1]
                lit = _WILD if nxt in "dDwWsSbB0123456789" else nxt
                current = [a + lit for a in current]
                i += 2
            elif ch in "$^":
                i += 1
            elif ch == "[":
                end = pattern.find("]", i + 1)
                assert end != -1, "unterminated character class"
                current = [a + _WILD for a in current]
                i = end + 1
            elif ch in "*+?{.":
                if ch == "{":
                    end = pattern.find("}", i)
                    assert end != -1, "unterminated repetition"
                    i = end + 1
                else:
                    i += 1
                current = [a + _WILD for a in current]
            else:
                current = [a + ch for a in current]
                i += 1
        alternatives.append(current)
        flat = [s for alt in alternatives for s in alt]
        return list(dict.fromkeys(flat)), i

    expanded, end = parse(0, False)
    assert end == len(pattern), "unparsed tail in pattern"
    return expanded


def _scope_regex_bodies() -> list[str]:
    bodies = []
    for line in WORKFLOW.read_text(encoding="utf-8").splitlines():
        match = _SCOPE_LINE.search(line)
        if match:
            bodies.append(match.group(1))
    return bodies


def _named_file_paths() -> list[str]:
    paths: list[str] = []
    for body in _scope_regex_bodies():
        for candidate in _expand(body):
            if not candidate or candidate.endswith("/"):
                continue  # empty, or a directory prefix rather than a file
            if _WILD in candidate:
                continue  # contains a wildcard, so it is not one literal path
            paths.append(candidate)
    return sorted(set(paths))


def test_scope_regexes_are_found():
    # Guards the extraction itself: if the workflow stops using this form, the check below
    # would pass vacuously.
    assert len(_scope_regex_bodies()) >= 3


def test_scope_regex_paths_are_extracted():
    paths = _named_file_paths()
    assert "scripts/packaging/check_bundle_provenance.py" in paths
    assert "scripts/packaging/bundle_provenance_baseline.txt" in paths
    assert "deploy/Dockerfile.viewer-fast" in paths  # from the optional `(-fast)?` group
    assert "src/ada/visit/rendering/resources/index.zip" in paths
    assert len(paths) >= 10


@pytest.mark.parametrize("path", _named_file_paths())
def test_named_scope_path_exists(path):
    assert (REPO / path).is_file(), (
        f"{path} is named in a scope regex in .github/workflows/pr-tests.yml but does not exist; "
        "the job it gates would be skipped for changes to that file"
    )
