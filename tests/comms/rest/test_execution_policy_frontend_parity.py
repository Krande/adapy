"""The browser's copy of the execution policy vocabulary is the server's.

``executionPolicyModel.ts`` spells out the operations, the engines, the qualifier kind of each
operation, the core-job families and the default policy again, so the admin editor validates
what the server accepts and the resolver looks up what the server enforces. A value changed on
one side only makes the browser route work to an engine the server refuses, or offer a row the
server drops. This parses the TypeScript constants and compares them with the Python ones.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ada.comms.rest import execution_policy as ep

MODEL_TS = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "frontend"
    / "src"
    / "services"
    / "compute"
    / "executionPolicyModel.ts"
)

pytestmark = pytest.mark.skipif(not MODEL_TS.is_file(), reason="no frontend sources in this checkout")


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


@pytest.fixture(scope="module")
def ts() -> str:
    return _strip_comments(MODEL_TS.read_text(encoding="utf-8"))


def _strings(body: str) -> list[str]:
    return re.findall(r'"([^"]*)"', body)


def _array(ts: str, name: str) -> list[str]:
    """The strings of ``export const NAME = [...] as const`` (or ``const NAME: T[] = [...]``), in order."""
    m = re.search(rf"\bconst {name}\b[^=]*=\s*\[(.*?)\]", ts, flags=re.S)
    assert m, f"{name} not found in {MODEL_TS.name}"
    return _strings(m.group(1))


def _set(ts: str, name: str) -> set[str]:
    """The strings of ``export const NAME: ReadonlySet<...> = new Set([...])``."""
    m = re.search(rf"\bconst {name}\b[^=]*=\s*new Set\(\[(.*?)\]\)", ts, flags=re.S)
    assert m, f"{name} not found in {MODEL_TS.name}"
    return set(_strings(m.group(1)))


def _default_policy(ts: str) -> dict[str, dict[str, list[str]]]:
    """``DEFAULT_EXECUTION_POLICY`` as a dict, with the named engine lists resolved."""
    m = re.search(r"\bconst DEFAULT_EXECUTION_POLICY\b.*?=\s*\{(.*?)\n\};", ts, flags=re.S)
    assert m, f"DEFAULT_EXECUTION_POLICY not found in {MODEL_TS.name}"
    policy: dict[str, dict[str, list[str]]] = {}
    for op, row in re.findall(r"^\s*(\w+):\s*\{(.*?)\},?\s*$", m.group(1), flags=re.M):
        entries: dict[str, list[str]] = {}
        for quoted, bare, const, inline in re.findall(r'(?:"([^"]+)"|(\w+))\s*:\s*(?:([A-Z_]+)|\[(.*?)\])', row):
            entries[quoted or bare] = _array(ts, const) if const else _strings(inline)
        policy[op] = entries
    return policy


def test_operations_and_engines_are_the_servers_in_order(ts):
    assert tuple(_array(ts, "EXEC_OPERATIONS")) == ep.OPERATIONS
    assert tuple(_array(ts, "EXEC_ENGINES")) == ep.ENGINES


def test_wildcard_is_the_servers(ts):
    m = re.search(r'\bconst WILDCARD = "([^"]*)"', ts)
    assert m and m.group(1) == ep.WILDCARD


def test_qualifier_kinds_are_the_servers(ts):
    assert _set(ts, "EXTENSION_OPERATIONS") == set(ep.EXTENSION_OPERATIONS)
    assert _set(ts, "ENGINE_OPERATIONS") == set(ep.ENGINE_OPERATIONS)
    assert _set(ts, "CAPABILITY_OPERATIONS") == set(ep.CAPABILITY_OPERATIONS)


def test_core_job_families_are_the_servers_in_order(ts):
    # The server maps job feature -> family; the browser lists the families.
    assert _array(ts, "CORE_JOB_FAMILIES") == list(ep.CORE_JOB_FAMILIES.values())


def test_default_policy_is_the_servers(ts):
    browser = _default_policy(ts)
    assert list(browser) == list(ep.DEFAULT_POLICY), "operations of the default policy, in order"
    assert browser == ep.DEFAULT_POLICY


def test_every_label_table_covers_every_operation(ts):
    """A new operation needs its label and qualifier hint, or the admin editor shows a blank row."""
    for table in ("OPERATION_LABELS", "QUALIFIER_HINTS"):
        m = re.search(r"\bconst " + table + r"\b[^=]*=\s*\{(.*?)\n\};", ts, flags=re.S)
        assert m, f"{table} not found"
        assert set(re.findall(r"^\s*(\w+):", m.group(1), flags=re.M)) == set(ep.OPERATIONS), table


def test_the_parser_reads_what_it_is_given():
    """The comparison is only as good as the parser: a changed value must come out changed."""
    sample = _strip_comments(
        'const A_FIRST: E[] = ["pyodide", "worker"];\n'
        "export const DEFAULT_EXECUTION_POLICY: X = {\n"
        '    convert: {"*": A_FIRST, ".ifc": ["native", "worker"]}, // a comment\n'
        '    core_job: {"*": A_FIRST, fem_quality: ["native"]},\n'
        "};\n"
    )
    assert _default_policy(sample) == {
        "convert": {"*": ["pyodide", "worker"], ".ifc": ["native", "worker"]},
        "core_job": {"*": ["pyodide", "worker"], "fem_quality": ["native"]},
    }
