"""The attribute index is a package of modules behind one import path.

Code outside the package imports from ``ada.comms.rest.db.attribute_index``. These tests hold that
path to what it offered as one module: every name is there and is the object its home module defines,
the constants tests patch have one home only, and the modules import each other in one direction.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

pytest.importorskip("asyncpg")

PACKAGE = "ada.comms.rest.db.attribute_index"

#: The names code outside the package uses, private ones included.
KEPT = """
ATTRIBUTE_INDEX_PATCH_ROLE ATTRIBUTE_INDEX_PATCH_SCHEMA ATTRIBUTE_INDEX_ROLE ATTRIBUTE_INDEX_SCHEMA
AttributeIndexError DEDUP_ENV FoldRefused NAME_MAX_LEN NODES_LOOKUP_MAX PROVIDER_STORE_SCOPE SEARCH_DEFAULT_LIMIT
SEARCH_MAX_LIMIT SEARCH_STATEMENT_TIMEOUT SHARED_SCOPE SearchQueryError VALUE_STATS_MAX_LEN _DistinctSketch
_PARTITION_RE _ValueStats _exclusion _ident _label _lock_id _match_sql _order _origin _parse_batch _partitions
_prefix_upper admin_search_origins ascii_lower attr_values backfill_value_histograms build_filters decode_cursor
decode_values_cursor drop_attr_collection encode_cursor encode_values_cursor ensure_parent_index
expand_subtree_deletes fold_attr_duplicates header_hints ingest_attribute_index list_attr_collections list_attr_keys
list_attr_provider_shares list_attr_shares list_attr_values load_patch merge_granted_partitions name_scans
ndjson_lines near_unique newest_copy node_attributes nodes_attributes parse_patch_header parse_search_query
part_key_for partition_name_for patch_attribute_index patch_refused plan_patch_batch prune_attr_revisions
read_attribute_index_header readable_share_origins scope_wire search_attributes share_attr_collection
share_attr_provider subtree_expansion_sql unshare_attr_collection unshare_attr_provider values_fingerprint
""".split()

#: Home module -> the names the package offers from it: the kept ones and its other public names.
HOMES = {
    "base": """
        ATTRIBUTE_INDEX_ROLE ATTRIBUTE_INDEX_SCHEMA AttributeIndexError DEDUP_ENV DEDUP_SHARED_BY
        INGEST_BATCH_ROWS PATH_MAX_DEPTH PROVIDER_STORE_SCOPE SEARCH_STATEMENT_TIMEOUT SHARED_SCOPE
        SearchQueryError _PARTITION_RE _ident _lock_id dedup_enabled part_key_for partition_name_for
    """.split(),
    "ndjson": """
        HEADER_MATCH_KEYS NEAR_UNIQUE_RATIO VALUE_STATS_MAX_LEN _DistinctSketch _ValueStats _exclusion
        _parse_batch header_hints ndjson_lines near_unique parse_header read_attribute_index_header
    """.split(),
    "dropping": """
        DROP_VALUES_BATCH drop_attr_collection
    """.split(),
    "fold": """
        FoldRefused fold_attr_duplicates
    """.split(),
    "ingest": """
        ingest_attribute_index
    """.split(),
    "patch": """
        ATTRIBUTE_INDEX_PATCH_ROLE ATTRIBUTE_INDEX_PATCH_SCHEMA PatchBatch ensure_parent_index
        expand_subtree_deletes load_patch parse_patch_header patch_attribute_index patch_refused
        plan_patch_batch subtree_expansion_sql
    """.split(),
    "query": """
        NAME_MAX_LEN SEARCH_DEFAULT_LIMIT SEARCH_MAX_IN_VALUES SEARCH_MAX_LIMIT SEARCH_MAX_WHERE SearchQuery
        build_filters decode_cursor encode_cursor escape_like name_clause name_scans parse_search_query
    """.split(),
    "scopes": """
        _label _order _origin _partitions merge_granted_partitions scope_wire
    """.split(),
    "search": """
        NODES_LOOKUP_MAX list_attr_collections list_attr_keys node_attributes nodes_attributes
        search_attributes
    """.split(),
    "values": """
        BACKFILL_STATEMENT_TIMEOUT_MS VALUES_DEFAULT_LIMIT VALUES_MATCH VALUES_MAX_LIMIT
        VALUES_SCAN_BUDGET_S VALUES_SCAN_MAX_VALUES _match_sql _prefix_upper ascii_lower attr_values
        backfill_value_histograms decode_values_cursor encode_values_cursor list_attr_values
        pending_value_backfill values_fingerprint
    """.split(),
    "shares": """
        admin_search_origins list_attr_provider_shares list_attr_shares readable_share_origins
        share_attr_collection share_attr_provider unshare_attr_collection unshare_attr_provider
    """.split(),
    "prune": """
        newest_copy prune_attr_revisions
    """.split(),
}

#: Constants tests patch. Each lives in its home module only: a patch on the package would change
#: nothing the code reads, so the package must not carry the name at all.
PATCHED = {
    "ndjson": ["VALUE_STATS_MAX_DISTINCT", "VALUE_STATS_TOP_N", "NEAR_UNIQUE_MIN_DISTINCT"],
    "values": ["VALUES_SCAN_ROW_CAP"],
}

#: Module -> the siblings it may import, at module level or inside a function.
ALLOWED = {
    "base": set(),
    "ndjson": {"base"},
    "dropping": {"base"},
    "fold": {"base", "dropping"},
    "ingest": {"base", "ndjson", "dropping", "fold"},
    "patch": {"base", "ndjson"},
    "query": {"base"},
    "scopes": {"base"},
    "search": {"base", "query", "scopes"},
    "values": {"base", "ndjson", "query", "scopes"},
    "shares": {"base"},
    "prune": {"base", "dropping", "fold"},
}


def _package():
    return importlib.import_module(PACKAGE)


def _sources() -> dict[str, Path]:
    return {p.stem: p for p in Path(_package().__file__).parent.glob("*.py") if p.stem != "__init__"}


def test_every_kept_name_is_on_the_package():
    package = _package()
    missing = [name for name in KEPT if not hasattr(package, name)]
    assert not missing
    assert len(set(KEPT)) == 75


def test_a_name_on_the_package_is_the_object_of_its_home_module():
    package = _package()
    wrong = []
    for module, names in HOMES.items():
        home = importlib.import_module(f"{PACKAGE}.{module}")
        wrong += [f"{module}.{name}" for name in names if getattr(package, name, None) is not getattr(home, name)]
    assert not wrong


def test_a_name_has_one_home():
    seen: dict[str, str] = {}
    for module, names in list(HOMES.items()) + list(PATCHED.items()):
        for name in names:
            assert name not in seen, f"{name} is listed under {seen[name]} and {module}"
            seen[name] = module
    assert set(KEPT) <= set(seen)


def test_patched_constants_are_not_on_the_package():
    package = _package()
    for module, names in PATCHED.items():
        home = importlib.import_module(f"{PACKAGE}.{module}")
        for name in names:
            assert hasattr(home, name)
            assert not hasattr(package, name), f"{name} is on the package: a patch there would do nothing"


def _sibling_imports(path: Path, siblings: set[str]) -> set[str]:
    """The sibling modules ``path`` imports, anywhere in it: ``from .x import``, ``from . import x``, or by full name."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            if node.level == 1 and node.module:
                found.add(node.module.split(".")[0])
            elif node.level == 1:
                found.update(alias.name for alias in node.names)
            elif node.level == 0 and node.module and node.module.startswith(PACKAGE + "."):
                found.add(node.module[len(PACKAGE) + 1 :].split(".")[0])
            elif node.level == 0 and node.module == PACKAGE:
                found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(PACKAGE + "."):
                    found.add(alias.name[len(PACKAGE) + 1 :].split(".")[0])
    return found & siblings


def test_the_modules_are_the_listed_ones():
    assert set(_sources()) == set(ALLOWED)


def test_modules_import_only_their_allowed_siblings():
    sources = _sources()
    siblings = set(sources)
    over = {}
    for module, path in sources.items():
        extra = _sibling_imports(path, siblings) - ALLOWED.get(module, set())
        if extra:
            over[module] = sorted(extra)
    assert not over


def test_no_module_imports_the_package_itself():
    """A module that reached its siblings through the package would see it half-built."""
    for module, path in _sources().items():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                assert not (node.level == 0 and node.module == PACKAGE), module
                assert not (node.level == 2 and node.module == "attribute_index"), module
                if node.level == 2 and not node.module:
                    assert "attribute_index" not in [alias.name for alias in node.names], module


def test_the_package_module_holds_no_logic():
    tree = ast.parse(Path(_package().__file__).read_text(encoding="utf-8"))
    docstring, *rest = tree.body
    assert isinstance(docstring, ast.Expr) and isinstance(docstring.value, ast.Constant)
    assert all(isinstance(node, ast.ImportFrom) for node in rest)
