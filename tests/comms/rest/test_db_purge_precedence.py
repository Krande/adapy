"""Admin -> Database: purging out-of-date data, one copy per collection across providers, and value
suggestions that never scan a large partition past a time budget.

Always-on tests cover the pure rules (precedence, superseded revisions, staging groups, the top-N
histogram, header hints) and the routes with the database layer stubbed. The live-Postgres tests
(skipped unless ADA_TEST_POSTGRES_URL is set) use throwaway providers and collection names and
remove everything they made -- partitions, grants, rules, resolutions, overlaps, runs, previews.
"""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

import asyncpg
import pytest
from fastapi.testclient import TestClient

from ada.assets.manifest import MANIFEST_FILENAME, MANIFEST_SCHEMA
from ada.comms.rest import db as dbm
from ada.comms.rest.app import create_app
from ada.comms.rest.config import AuthConfig, LocalConfig, QueueConfig, Settings
from ada.comms.rest.db import attr_precedence as ap
from ada.comms.rest.db import attribute_index as ai
from ada.comms.rest.db import db_purge as dp
from ada.comms.rest.routes import admin_db
from ada.comms.rest.storage import FileEntry

POSTGRES_URL = os.environ.get("ADA_TEST_POSTGRES_URL", "").strip()
needs_postgres = pytest.mark.skipif(not POSTGRES_URL, reason="ADA_TEST_POSTGRES_URL not set")


# --- precedence rules (pure) ----------------------------------------------------------------------


def _rule(pattern="*", collection=None, providers=("provider-a", "provider-b"), cov=0.95, at="2026-01-01"):
    return ap.Rule(pattern, collection, tuple(providers), "shadow", cov, None, at)


def test_the_most_specific_rule_wins():
    rules = [
        _rule("*"),
        _rule("projects/*", providers=("provider-b", "provider-a")),
        _rule("projects/p1", providers=("provider-c", "provider-a")),
        _rule("*", collection="collection-x", providers=("provider-d", "provider-a")),
    ]
    assert ap.rule_for(rules, "shared", "collection-y").providers[0] == "provider-a"
    assert ap.rule_for(rules, "projects/p2", "collection-y").providers[0] == "provider-b"
    assert ap.rule_for(rules, "projects/p1", "collection-y").providers[0] == "provider-c"
    # A collection rule beats any scope-wide one, even an exact scope's.
    assert ap.rule_for(rules, "projects/p1", "collection-x").providers[0] == "provider-d"
    assert ap.rule_for([], "shared", "collection-x") is None
    assert ap.scope_specificity("users/*", "projects/p1") is None


def test_rules_are_checked():
    ok = {"scope_pattern": "projects/*", "collection": "Collection-X", "providers": ["provider-a", "provider-b"]}
    r = ap.parse_rule(ok)
    assert r.collection == "collection-x" and r.mode == "shadow" and r.min_coverage == 0.95
    for bad in (
        {**ok, "providers": ["provider-a"]},
        {**ok, "providers": ["provider-a", "provider-a"]},
        {**ok, "mode": "delete"},
        {**ok, "min_coverage": 0},
        {**ok, "min_coverage": 1.5},
        {**ok, "scope_pattern": ""},
        "nope",
    ):
        with pytest.raises(ap.PrecedenceError):
            ap.parse_rule(bad)
    with pytest.raises(ap.PrecedenceError):
        ap.parse_rules([ok, ok])  # two rules for one (scope, collection)


def _p(provider, collection="collection-x", scope="shared", **kw):
    return {"provider": provider, "collection": collection, "scope": scope,
            "part_key": f"{scope}|{provider}|{collection}", **kw}  # fmt: skip


def test_a_shadowed_partition_is_hidden_only_while_its_winner_is_readable():
    a, b = _p("provider-a"), _p("provider-b", shadowed_by="provider-a")
    kept, hidden = ap.apply_precedence([a, b], [], {}, "shared")
    assert [p["provider"] for p in kept] == ["provider-a"]
    assert hidden[0]["hidden_by"] == "provider-a" and hidden[0]["hidden_reason"] == "shadowed"
    # The caller cannot read the winner: the loser answers.
    kept, hidden = ap.apply_precedence([b], [], {}, "shared")
    assert kept == [b] and hidden == []


def test_a_rule_hides_a_loser_only_with_enough_measured_coverage():
    a, b = _p("provider-a"), _p("provider-b")
    rules = [_rule(providers=("provider-a", "provider-b"))]
    kept, _ = ap.apply_precedence([a, b], rules, {}, "shared")
    assert len(kept) == 2  # never measured: nothing hidden
    cov = {("collection-x", "provider-b", "provider-a"): 0.5}
    assert len(ap.apply_precedence([a, b], rules, cov, "shared")[0]) == 2
    cov = {("collection-x", "provider-b", "provider-a"): 0.97}
    kept, hidden = ap.apply_precedence([a, b], rules, cov, "shared")
    assert [p["provider"] for p in kept] == ["provider-a"] and hidden[0]["hidden_reason"] == "precedence"
    # A provider the rule does not name is never hidden by it; another collection is untouched.
    c, other = _p("provider-c"), _p("provider-b", collection="collection-y")
    kept, _ = ap.apply_precedence([a, b, c, other], rules, cov, "shared")
    assert {(p["provider"], p["collection"]) for p in kept} == {
        ("provider-a", "collection-x"),
        ("provider-c", "collection-x"),
        ("provider-b", "collection-y"),
    }


def test_a_winner_hidden_by_a_third_provider_hides_nothing():
    a, b, c = _p("provider-a"), _p("provider-b"), _p("provider-c", shadowed_by="provider-b")
    b["shadowed_by"] = "provider-a"
    kept, _ = ap.apply_precedence([a, b, c], [], {}, "shared")
    # b loses to a; c was shadowed by b, which is hidden -- so c is read.
    assert sorted(p["provider"] for p in kept) == ["provider-a", "provider-c"]
    # Two copies shadowing each other never settle: both are read rather than neither.
    x, y = _p("provider-a", shadowed_by="provider-b"), _p("provider-b", shadowed_by="provider-a")
    assert len(ap.apply_precedence([x, y], [], {}, "shared")[0]) == 2


def test_coverage_index_takes_both_directions_and_the_best_scope_pair():
    rows = [
        {"collection": "x", "provider_a": "provider-a", "provider_b": "provider-b", "a_in_b": 0.4, "b_in_a": 0.99},
        {"collection": "x", "provider_a": "provider-a", "provider_b": "provider-b", "a_in_b": 0.6, "b_in_a": None},
    ]
    cov = ap.coverage_index(rows)
    assert cov[("x", "provider-a", "provider-b")] == 0.6 and cov[("x", "provider-b", "provider-a")] == 0.99


def test_a_loser_reads_its_own_scope_then_shared_then_the_store_through_a_grant():
    own = {"scope": "projects/p1"}
    shared = {"scope": "shared"}
    store = {"scope": "providers", "has_grant": False}
    assert ap.winner_for("projects/p1", [store, shared, own]) == (own, False)
    assert ap.winner_for("projects/p1", [store, shared]) == (shared, False)
    assert ap.winner_for("projects/p1", [store]) == (store, True)
    assert ap.winner_for("projects/p1", [{**store, "has_grant": True}])[1] is False
    assert ap.winner_for("providers", [shared]) is None  # the store reads only the store
    assert ap.winner_for("corpus/c1", [store]) is None  # a corpus is never granted into


# --- the attribute-index header and the value histogram (pure) -------------------------------------


def test_header_hints_are_optional_and_never_fatal():
    assert ai.header_hints({}) == (None, None, [])
    mk, cov, warn = ai.header_hints({"match_key": "source_ref", "coverage": {"provider-a": 0.98}})
    assert mk == "source_ref" and cov == {"provider-a": 0.98} and warn == []
    mk, cov, warn = ai.header_hints({"match_key": "node_id", "coverage": {"provider-a": 2}})
    assert mk is None and cov is None and len(warn) == 2


def test_a_high_cardinality_key_keeps_its_top_values_and_a_near_unique_one_none(monkeypatch):
    monkeypatch.setattr(ai.ndjson, "VALUE_STATS_MAX_DISTINCT", 10)
    monkeypatch.setattr(ai.ndjson, "VALUE_STATS_TOP_N", 5)
    monkeypatch.setattr(ai.ndjson, "NEAR_UNIQUE_MIN_DISTINCT", 100)
    stats = ai._ValueStats()
    for i in range(500):
        stats.add({"NAME": f"n{i}", "FUNC": "COMMON" if i % 3 else f"rare{i}", "GRADE": f"G{i % 40}", "TYPE": "T"})
    stats.add({"LONG": "x" * (ai.VALUE_STATS_MAX_LEN + 1)})
    assert len(stats.values["NAME"]) < 10  # memory stays bounded at 2N while counting
    stats.finish()
    assert stats.high == {"NAME", "FUNC", "GRADE", "LONG"}
    # One value per row: a name, not a category -- no histogram at all.
    assert stats.near_unique == {"NAME"} and stats.truncated == {"FUNC", "GRADE", "LONG"}
    recs = stats.records("pk")
    func = {v: n for _, k, v, n in recs if k == "FUNC"}
    assert len(func) <= 5 and func["COMMON"] == 333
    assert len([r for r in recs if r[1] == "GRADE"]) == 5
    assert {v for _, k, v, _ in recs if k == "TYPE"} == {"T"}
    assert not [r for r in recs if r[1] in ("LONG", "NAME")]


def test_the_distinct_sketch_counts_exactly_below_k_and_closely_above():
    small = ai._DistinctSketch(k=64)
    for i in range(50):
        small.add(f"v{i}")
        small.add(f"v{i}")
    assert small.estimate() == 50
    big = ai._DistinctSketch()
    for i in range(50_000):
        big.add(f"value-{i}")
        big.add(f"value-{i % 100}")
    assert 45_000 < big.estimate() < 55_000
    assert ai.near_unique(1000, 1500) and not ai.near_unique(1000, 2500)
    assert not ai.near_unique(10, 10)  # too few values to be worth typing for


# --- superseded revisions and staging (pure) -------------------------------------------------------


def _manifest(collection, subject, revision, *, provider="provider-a", hierarchy=None, keys=()):
    doc = {
        "schema": MANIFEST_SCHEMA,
        "provider": provider,
        "collection": collection,
        "subject": subject,
        "revision": revision,
        "produced_at": "2026-01-01T00:00:00Z",
        "published_at": "2026-01-01T00:00:00Z",
        "artefacts": [{"role": f"r{i}", "sha256": "0" * 64, "size": 1, "key": k} for i, k in enumerate(keys)],
    }
    if hierarchy:
        doc["hierarchy_revision"] = hierarchy
    return json.dumps(doc).encode()


R1, R2, R3, R4 = "20260101T000000Z", "20260201T000000Z", "20260301T000000Z", "20260401T000000Z"


def _rev_keys(c, s, r, files=("asset.json", "data.bin")):
    return {f"assets/{c}/{s}/{r}/{f}": 100 for f in files}


def test_only_revisions_older_than_the_newest_complete_one_and_unnamed_go():
    c = "collection-x"
    sizes = {
        **_rev_keys(c, c, R1),  # the collection's old hierarchy: named by a leaf -> kept
        **_rev_keys(c, c, R2),  # superseded, unnamed -> goes
        **_rev_keys(c, c, R3),  # newest complete
        **_rev_keys(c, c, R4, files=("data.bin",)),  # still being written (no manifest) -> kept
        **_rev_keys(c, "node-1", R1),  # its source blob is named by node-1@R2 -> kept
        **_rev_keys(c, "node-1", R2),
    }
    kept = dp.kept_manifest_keys(c, sizes)
    assert sorted(kept) == [f"assets/{c}/{c}/{R3}/{MANIFEST_FILENAME}", f"assets/{c}/node-1/{R2}/{MANIFEST_FILENAME}"]
    manifests = {
        kept[0]: _manifest(c, c, R3),
        kept[1]: _manifest(c, "node-1", R2, hierarchy=R1, keys=[f"assets/{c}/node-1/{R1}/data.bin"]),
    }
    items, protected = dp.superseded_plan(c, sizes, manifests)
    assert [(i["subject"], i["revision"]) for i in items] == [(c, R2)]
    assert items[0]["keys"][0].endswith(MANIFEST_FILENAME) and items[0]["bytes"] == 200
    assert {(p["subject"], p["revision"]) for p in protected} == {(c, R1), ("node-1", R1)}
    # Another provider's subjects are left alone when one is named.
    assert dp.superseded_plan(c, sizes, manifests, provider="provider-b")[0] == []


def test_an_unreadable_manifest_protects_its_whole_collection():
    c = "collection-x"
    sizes = {**_rev_keys(c, c, R1), **_rev_keys(c, c, R2)}
    items, protected = dp.superseded_plan(c, sizes, {f"assets/{c}/{c}/{R2}/{MANIFEST_FILENAME}": None})
    assert items == [] and "could not be read" in protected[0]["reason"]
    items, _ = dp.superseded_plan(c, sizes, {f"assets/{c}/{c}/{R2}/{MANIFEST_FILENAME}": b"{garbage"})
    assert items == []


class _MemStore:
    """An object store in memory: what the asset-revision kind lists, reads and deletes."""

    def __init__(self, blobs: dict[str, bytes]):
        self.blobs = dict(blobs)

    async def list_child_names(self, scope, prefix):
        return sorted({k[len(prefix) :].split("/", 1)[0] for k in self.blobs if k.startswith(prefix)})

    async def list_prefix(self, scope, prefix):
        return [FileEntry(k, len(v), None) for k, v in self.blobs.items() if k.startswith(prefix)]

    async def get_bytes(self, scope, key):
        return self.blobs[key]

    async def delete_many(self, scope, keys):
        for k in keys:
            self.blobs.pop(k, None)  # idempotent: a key already gone is fine
        return []


@pytest.mark.asyncio
async def test_superseded_revisions_are_planned_from_the_store_and_deleted_when_confirmed():
    c = "collection-x"
    blobs = {
        f"assets/{c}/{c}/{R1}/asset.json": _manifest(c, c, R1),
        f"assets/{c}/{c}/{R1}/data.bin": b"old",
        f"assets/{c}/{c}/{R2}/asset.json": _manifest(c, c, R2),
        f"assets/{c}/{c}/{R2}/data.bin": b"new",
        "assets/_staging/s1/a.gz": b"x",
    }
    store = _MemStore(blobs)
    spec = dp.parse_spec({"kinds": ["asset_revisions"], "scope": "providers"})
    items, protected = await dp._plan_asset_revisions(store, "providers", spec)
    assert [(i["revision"], i["bytes"]) for i in items] == [(R1, len(blobs[f"assets/{c}/{c}/{R1}/asset.json"]) + 3)]
    plan = {"asset_revisions": {"items": items, "protected": protected}}
    await dp._run_object_kinds(None, store, spec, plan)
    assert sorted(store.blobs) == sorted(k for k in blobs if f"/{R1}/" not in k)
    assert plan["asset_revisions"]["items"] and not plan["asset_revisions"]["errors"]
    # Confirmed again (nothing left to delete): skipped as changed, never an error.
    await dp._run_object_kinds(None, store, spec, {"asset_revisions": {"items": items, "protected": []}})


def test_staging_groups_know_their_newest_write():
    old, new = "2026-01-01T00:00:00+00:00", "2026-06-01T00:00:00+00:00"
    groups = dp.staging_groups(
        [
            FileEntry("assets/_staging/s1/a.gz", 10, old),
            FileEntry("assets/_staging/s1/b.gz", 5, new),
            FileEntry("assets/_staging/s2/a.gz", 1, None),
            FileEntry("assets/_staging/stray", 1, old),
        ]
    )
    assert set(groups) == {"s1", "s2"}
    assert groups["s1"]["bytes"] == 15 and groups["s1"]["newest"].isoformat() == new
    assert groups["s2"]["unknown_age"] is True


def test_purge_specs_are_checked_and_canonical():
    spec = dp.parse_spec({"kinds": ["staging", "unlisted", "staging"], "collection": "Collection-X"})
    assert spec == {"kinds": ["staging", "unlisted"], "scope": None, "provider": None, "collection": "collection-x",
                    "older_than_days": 7}  # fmt: skip
    assert dp.canonical(spec) == dp.canonical(dict(reversed(list(spec.items()))))
    for bad in ({}, {"kinds": []}, {"kinds": ["everything"]}, {"kinds": ["staging"], "older_than_days": 0},
                {"kinds": ["staging"], "scope": "nowhere"}, {"kinds": ["staging"], "provider": ""}):  # fmt: skip
        with pytest.raises(dp.PurgeError):
            dp.parse_spec(bad)
    assert dp.part_key_of_table("attr_n_0123456789abcdef_01234567") == "0123456789abcdef"
    assert dp.part_key_of_table("attr_p_prov_coll_0123456789abcdef") == "0123456789abcdef"
    assert dp.part_key_of_table("attr_provider_precedence") is None


# --- routes (database layer stubbed) ---------------------------------------------------------------


def _settings(tmp_path) -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=None,
            stream="ada",
            subject="ada.viewer.jobs.convert",
            kv_bucket="ada-viewer-jobs",
            durable="ada-viewer-worker",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


def test_the_purge_route_previews_unless_confirmed_with_the_previews_token(tmp_path, monkeypatch):
    calls = []

    async def preview(pool, storage, spec, *, user):
        calls.append(("preview", spec))
        return {"dry_run": True, "token": "tok", "kinds": {}}

    async def confirm(pool, storage, spec, token, *, user, vacuum):
        calls.append(("confirm", spec, token))
        if token != "tok":
            raise dp.PurgeConflict("no such preview: preview again")
        return {"dry_run": False, "token": token}

    monkeypatch.setattr(dp, "preview", preview)
    monkeypatch.setattr(dp, "confirm", confirm)
    with TestClient(create_app(_settings(tmp_path))) as c:
        c.app.state.db_pool = object()
        body = {"kinds": ["zombie_runs"]}
        assert c.post("/api/admin/db/purge", json=body).json()["token"] == "tok"
        assert c.post("/api/admin/db/purge", json={**body, "dry_run": "false"}).json()["dry_run"] is True
        assert c.post("/api/admin/db/purge", json={**body, "dry_run": False}).status_code == 400  # no token
        assert c.post("/api/admin/db/purge", json={**body, "dry_run": False, "token": "old"}).status_code == 409
        r = c.post("/api/admin/db/purge", json={**body, "dry_run": False, "token": "tok"})
        assert r.status_code == 200 and r.json()["dry_run"] is False
        assert c.post("/api/admin/db/purge", json={"kinds": ["all"]}).status_code == 400
    assert [k for k, *_ in calls] == ["preview", "preview", "confirm", "confirm"]


def test_the_resolve_route_previews_unless_confirmed_with_the_previews_token(tmp_path, monkeypatch):
    seen = []

    async def preview_resolve(pool, **kw):
        seen.append(("preview", kw))
        return {"dry_run": True, "token": "tok", "resolved": 0, "errors": [], "collections": [], "grants": []}

    async def confirm_resolve(pool, *, token, **kw):
        seen.append(("confirm", {**kw, "token": token}))
        if token != "tok":
            raise dp.PurgeConflict("no such preview: preview again")
        return {"dry_run": False, "token": token, "resolved": 1, "errors": [], "collections": [], "grants": []}

    async def audit(*a, **kw):
        return None

    monkeypatch.setattr(ap, "preview_resolve", preview_resolve)
    monkeypatch.setattr(ap, "confirm_resolve", confirm_resolve)
    monkeypatch.setattr(dbm, "insert_audit", audit)
    with TestClient(create_app(_settings(tmp_path))) as c:
        c.app.state.db_pool = object()
        ok = {"keep_provider": "provider-a", "collections": ["collection-x"], "min_coverage": 1}
        assert c.post("/api/admin/db/attr-resolve", json=ok).json()["token"] == "tok"
        assert c.post("/api/admin/db/attr-resolve", json={**ok, "dry_run": "false"}).json()["dry_run"] is True
        assert c.post("/api/admin/db/attr-resolve", json={**ok, "dry_run": False}).status_code == 400  # no token
        assert c.post("/api/admin/db/attr-resolve", json={**ok, "dry_run": False, "token": "old"}).status_code == 409
        r = c.post("/api/admin/db/attr-resolve", json={**ok, "dry_run": False, "token": "tok"})
        assert r.status_code == 200 and r.json()["dry_run"] is False
        for bad in (
            {"keep_provider": "provider-a"},  # neither collections nor all
            {**ok, "all": True},  # both
            {**ok, "mode": "delete"},
            {**ok, "min_coverage": 2},
            {**ok, "keep_provider": ""},
            {**ok, "scope": "nowhere"},
        ):
            assert c.post("/api/admin/db/attr-resolve", json=bad).status_code == 400, bad
    assert [k for k, _ in seen] == ["preview", "preview", "confirm", "confirm"]
    kw = seen[0][1]
    assert kw["collections"] == ["collection-x"] and kw["mode"] == "shadow" and kw["min_coverage"] == 1.0
    assert "dry_run" not in kw
    assert seen[3][1]["token"] == "tok" and seen[3][1]["min_coverage"] == 1.0
    assert admin_db.parse_resolve({"keep_provider": "provider-a", "all": True})["collections"] is None


def _entry(collection="collection-x", scope="projects/p1", revision="1", grant=True, **kw):
    return {
        "collection": collection,
        "scope": scope,
        "provider": "provider-b",
        "rows": 10,
        "bytes": 100,
        "revision": revision,
        "ingested_at": "2026-11-01T00:00:00+00:00",
        "keep": {"scope": "providers", "provider": "provider-a", "rows": 10, "revision": "2", "ingested_at": None},
        "coverage": 1.0,
        "grant": {"target_scope": scope, "provider": "provider-a", "collection": collection} if grant else None,
        "frees_bytes": 100,
        **kw,
    }


def test_overlap_samples_rows_not_pages_and_reads_a_small_partition_whole():
    assert ap._sample_sql("t", ap.SAMPLE_MAX) == "SELECT full_name, source_ref FROM t"
    big = ap._sample_sql("t", 2_000_000)
    assert "BERNOULLI (0.250000)" in big and "SYSTEM" not in big
    assert big.endswith(f"LIMIT {ap.SAMPLE_CAP}")


def test_an_exact_count_matches_by_full_name_else_source_ref_and_is_keyed_to_its_partitions():
    sql = ap._exact_sql('"attr_p_l"', '"attr_p_w"')
    assert 'w.full_name = l.full_name COLLATE "C"' in sql and "l.source_ref IN" in sql
    loser = {"partition_name": "attr_p_l", "revision": "1", "ingested_at": datetime(2026, 11, 1, tzinfo=timezone.utc)}
    winner = {"partition_name": "attr_p_w", "revision": "2", "ingested_at": None}
    key = ap.exact_key(loser, winner)
    assert key == ap.exact_key(dict(loser), dict(winner))
    assert key != ap.exact_key({**loser, "revision": "1b"}, winner)
    assert key != ap.exact_key(winner, loser)  # one key per direction
    assert ap._pct(0.95) == "95%" and ap._pct(0.985) == "98.5%"


def test_a_resolve_spec_is_canonical_whatever_order_the_collections_come_in():
    a = ap.resolve_spec_doc(
        keep_provider="provider-a",
        collections=["Coll-B", "coll-a", "coll-b"],
        mode="drop",
        min_coverage=1.0,
        scope=None,
    )
    b = ap.resolve_spec_doc(
        keep_provider="provider-a", collections=["coll-a", "coll-b"], mode="drop", min_coverage=1.0, scope=None
    )
    assert a == b and a["op"] == ap.RESOLVE_OP and a["collections"] == ["coll-a", "coll-b"]
    assert dp.canonical(a) != dp.canonical({**b, "min_coverage": 0.95})
    every = ap.resolve_spec_doc(
        keep_provider="provider-a", collections=None, mode="shadow", min_coverage=None, scope=None
    )
    assert every["collections"] is None


def test_a_confirm_resolves_only_the_previewed_losers_still_unchanged():
    previewed = [_entry("coll-a"), _entry("coll-b"), _entry("coll-c")]
    fresh = [
        _entry("coll-a", coverage=0.99),  # re-measured, still above the minimum: the same loser
        _entry("coll-b", revision="2"),  # reingested since the preview
        _entry("coll-d"),  # new since the preview: nobody saw it
    ]
    run, skipped = ap.previewed_part(previewed, fresh)
    assert [e["collection"] for e in run] == ["coll-a"] and run[0]["coverage"] == 0.99
    assert [e["collection"] for e in skipped] == ["coll-b", "coll-c"]
    assert all("changed since the preview" in e["reason"] for e in skipped)
    # A loser that now needs a grant the preview did not show is not the loser previewed.
    run, skipped = ap.previewed_part([_entry("coll-a", grant=False)], [_entry("coll-a", grant=True)])
    assert run == [] and len(skipped) == 1


def test_the_precedence_route_refuses_a_bad_rule_before_saving(tmp_path, monkeypatch):
    saved = []

    async def set_rules(pool, rules, *, set_by):
        saved.append(rules)
        return rules

    monkeypatch.setattr(ap, "set_rules", set_rules)
    with TestClient(create_app(_settings(tmp_path))) as c:
        c.app.state.db_pool = object()
        r = c.put("/api/admin/db/attr-precedence", json={"rules": [{"providers": ["provider-a"]}]})
        assert r.status_code == 400 and saved == []
        r = c.put("/api/admin/db/attr-precedence", json={"rules": [{"providers": ["provider-a", "provider-b"]}]})
        assert r.status_code == 200 and r.json()["rules"][0]["scope_pattern"] == "*"


# --- live Postgres --------------------------------------------------------------------------------


def _nodes(prefix: str, n: int, *, start: int = 0) -> list[dict]:
    out = [
        {"node_id": f"{prefix}-site", "parent_id": None, "full_name": "/SITE", "kind": "SITE", "depth": 1, "attrs": {}}
    ]
    for i in range(start, start + n):
        out.append(
            {"node_id": f"{prefix}-{i}", "parent_id": f"{prefix}-site", "full_name": f"/SITE/N{i}",
             "source_ref": f"=1/{i}", "kind": "EQUI", "depth": 2,
             "attrs": {"TYPE": "EQUI", "FUNC": f"F{i % 7}", "NAME": f"name-{i}"}}  # fmt: skip
        )
    return out


def _index(provider, collection, nodes, revision="r1") -> bytes:
    header = {"schema": ai.ATTRIBUTE_INDEX_SCHEMA, "provider": provider, "collection": collection, "revision": revision}
    return gzip.compress(("\n".join([json.dumps(header)] + [json.dumps(n) for n in nodes]) + "\n").encode())


async def _chunks(data: bytes):
    yield data


@contextlib.asynccontextmanager
async def _world():
    pool = await dbm.init_pool(POSTGRES_URL)
    tag = uuid.uuid4().hex[:6]
    w = SimpleNamespace(
        pool=pool,
        a=f"test-a-{tag}",  # the provider kept
        b=f"test-b-{tag}",  # the provider that loses
        coll=f"coll{tag}",
        project=f"projects/test-prec-{tag}",
    )
    try:
        yield w
    finally:
        provs = [w.a, w.b]
        for r in await pool.fetch(
            "SELECT scope, provider, collection FROM attr_collections WHERE provider = ANY($1)", provs
        ):
            await ai.drop_attr_collection(pool, scope=r["scope"], provider=r["provider"], collection=r["collection"])
        await pool.execute("DELETE FROM provider_grants WHERE provider = ANY($1)", provs)
        await pool.execute("DELETE FROM attr_resolutions WHERE loser = ANY($1) OR winner = ANY($1)", provs)
        await pool.execute("DELETE FROM attr_overlaps WHERE provider_a = ANY($1) OR provider_b = ANY($1)", provs)
        await pool.execute("DELETE FROM attr_provider_precedence WHERE $1 = ANY(providers)", w.a)
        await pool.execute("DELETE FROM asset_sweep_runs WHERE provider = ANY($1)", provs)
        await pool.execute("DELETE FROM db_purges WHERE spec->>'provider' = ANY($1)", provs)
        await pool.execute("DELETE FROM db_purges WHERE spec->>'keep_provider' = ANY($1)", provs)
        await pool.execute("DELETE FROM audit_log WHERE key LIKE 'db_purge/%' AND user_sub = $1", f"tester-{tag}")
        await dbm.close_pool(pool)


async def _ingest(w, scope, provider, nodes, collection=None):
    return await ai.ingest_attribute_index(
        w.pool, scope=scope, provider=provider, chunks=_chunks(_index(provider, collection or w.coll, nodes))
    )


async def _names(w, scope, **kw) -> list[tuple[str, str]]:
    res = await ai.search_attributes(
        w.pool, scope=scope, query=ai.parse_search_query({"collections": [w.coll], "limit": 1000}), **kw
    )
    return sorted((r["provider"], r["full_name"]) for r in res["rows"])


@needs_postgres
@pytest.mark.asyncio
async def test_a_rule_with_measured_coverage_leaves_one_copy_per_collection():
    async with _world() as w:
        await _ingest(w, "shared", w.a, _nodes("a", 60))
        await _ingest(w, "shared", w.b, _nodes("b", 60))
        both = await _names(w, "shared")
        assert {p for p, _ in both} == {w.a, w.b}

        rule = ap.parse_rule({"collection": w.coll, "providers": [w.a, w.b]})
        await ap.upsert_rule(w.pool, rule, set_by="tester")
        assert {p for p, _ in await _names(w, "shared")} == {w.a, w.b}  # not measured yet: nothing hidden

        refreshed = await ap.refresh_overlaps(w.pool, collections=[w.coll])
        assert refreshed["measured"] == 1 and not refreshed["errors"]
        listing = await ap.list_overlaps(w.pool)
        [group] = [g for g in listing["groups"] if g["collection"] == w.coll]
        assert group["pairs"][0]["a_in_b"] == 1.0 and group["pairs"][0]["b_in_a"] == 1.0
        assert {m["provider"] for m in group["members"]} == {w.a, w.b}

        one = await _names(w, "shared")
        assert {p for p, _ in one} == {w.a} and len(one) == 61
        assert await ai.list_attr_keys(w.pool, scope="shared", collection=w.coll) == ["FUNC", "NAME", "TYPE"]
        vals = await ai.attr_values(w.pool, scope="shared", key="FUNC", collection=w.coll)
        assert sum(v["count"] for v in vals["values"]) == 60 and vals["complete"]
        # Naming only the loser still reads it.
        res = await ai.search_attributes(
            w.pool, scope="shared", query=ai.parse_search_query({"collections": [w.coll], "providers": [w.b]})
        )
        assert res["rows"] and all(r["provider"] == w.b for r in res["rows"])


@needs_postgres
@pytest.mark.asyncio
async def test_resolving_grants_the_winner_first_and_the_project_keeps_its_results():
    """The real case: the loser is a project's own copy, the winner lives in the provider store,
    and the project has no grant on it yet."""
    async with _world() as w:
        await _ingest(w, w.project, w.b, _nodes("b", 40))
        await _ingest(w, "providers", w.a, _nodes("a", 40))
        before = [n for _, n in await _names(w, w.project)]
        assert len(before) == 41

        plan = await ap.resolve(w.pool, keep_provider=w.a, collections=[w.coll], mode="drop")
        assert plan["dry_run"] and not plan["refused"]
        [entry] = plan["collections"]
        assert entry["scope"] == w.project and entry["keep"]["scope"] == "providers"
        assert entry["grant"] == {"target_scope": w.project, "provider": w.a, "collection": w.coll}
        assert entry["rows"] == 41 and entry["frees_bytes"] > 0 and entry["coverage"] == 1.0
        assert await dbm.granted_datasets(w.pool, target_scope=w.project, permission="attributes") == []

        done = await ap.resolve(w.pool, keep_provider=w.a, collections=[w.coll], mode="drop", dry_run=False,
                                resolved_by="tester")  # fmt: skip
        assert done["resolved"] == 1 and not done["errors"]
        granted = await dbm.granted_datasets(w.pool, target_scope=w.project, permission="attributes")
        assert granted == [(w.a, w.coll)]
        after = await _names(w, w.project, granted=granted)
        assert {p for p, _ in after} == {w.a} and [n for _, n in after] == before

        # Neither an ingest nor a sweep brings the loser back.
        again = await _ingest(w, w.project, w.b, _nodes("b", 40))
        assert again["shadowed_by"] == w.a and again["rows"] == 0
        async with w.pool.acquire() as conn:
            cover = await ap.covering_provider(conn, scope="providers", provider=w.b, collection=w.coll)
        assert cover == {"provider": w.a, "scope": "providers", "reason": "resolved"}
        run = await dbm.insert_asset_sweep_run(
            w.pool, scope="providers", provider=w.b, plugin_id="p", job="sweep", settings={},
            collections=[w.coll], requested_by="tester", requested_via="user",
        )  # fmt: skip
        assert await dbm.skip_covered_asset_sweep_item(w.pool, run["id"], 0, provider=w.b, collection=w.coll)
        item = (await dbm.get_asset_sweep_run(w.pool, run["id"]))["items"][0]
        assert item["status"] == "skipped" and item["message"] == f"skipped (covered by {w.a})"


@needs_postgres
@pytest.mark.asyncio
async def test_resolving_refuses_a_loser_the_winner_does_not_cover():
    async with _world() as w:
        await _ingest(w, "shared", w.a, _nodes("a", 20))
        await _ingest(w, "shared", w.b, _nodes("b", 40, start=10))  # half of it is b's alone
        plan = await ap.resolve(w.pool, keep_provider=w.a, collections=[w.coll], dry_run=False)
        assert plan["collections"] == [] and plan["refused"][0]["coverage"] < 0.95
        assert {p for p, _ in await _names(w, "shared")} == {w.a, w.b}
        # Shadow mode keeps the loser on disk, hidden.
        await ap.resolve(w.pool, keep_provider=w.a, collections=[w.coll], min_coverage=0.2, dry_run=False)
        assert {p for p, _ in await _names(w, "shared")} == {w.a}
        assert (
            await w.pool.fetchval(
                "SELECT shadowed_by FROM attr_collections WHERE provider = $1 AND collection = $2", w.b, w.coll
            )
            == w.a
        )


@needs_postgres
@pytest.mark.asyncio
async def test_a_resolve_preview_is_confirmed_once_with_its_token_and_spec():
    async with _world() as w:
        other = f"{w.coll}two"
        await _ingest(w, "shared", w.a, _nodes("a", 20))
        await _ingest(w, "shared", w.b, _nodes("b", 20))
        await _ingest(w, "shared", w.a, _nodes("a", 20), collection=other)
        await _ingest(w, "shared", w.b, _nodes("b", 20), collection=other)
        spec = {
            "keep_provider": w.a,
            "collections": [other, w.coll],
            "mode": "drop",
            "min_coverage": 1.0,
            "scope": None,
        }
        pre = await ap.preview_resolve(w.pool, **spec, user="tester")
        assert pre["dry_run"] and pre["token"] and pre["expires_at"]
        assert sorted(e["collection"] for e in pre["collections"]) == sorted([w.coll, other])
        assert pre["frees_bytes"] > 0 and not pre["refused"]

        with pytest.raises(dp.PurgeConflict):  # another threshold than the one previewed
            await ap.confirm_resolve(w.pool, token=pre["token"], **{**spec, "min_coverage": 0.95}, user="tester")
        # One collection reingested after the preview: it is skipped, the other goes.
        await _ingest(w, "shared", w.b, _nodes("b", 22), collection=other)
        done = await ap.confirm_resolve(w.pool, token=pre["token"], **{**spec, "collections": [w.coll, other]})
        assert done["resolved"] == 1 and [e["collection"] for e in done["collections"]] == [w.coll]
        assert [e["collection"] for e in done["skipped"]] == [other]
        left = {
            r["collection"]
            for r in await w.pool.fetch("SELECT collection FROM attr_collections WHERE provider = $1", w.b)
        }
        assert left == {other}
        with pytest.raises(dp.PurgeConflict):  # a token is good once
            await ap.confirm_resolve(w.pool, token=pre["token"], **spec)


def _mixed_b_nodes() -> list[dict]:
    """provider-b's copy: 30 nodes matched by full_name, 10 only by source_ref (renamed), 4 by
    neither -- plus the shared root. 41 of 45 rows are held by provider-a's ``_nodes("a", 40)``."""
    out = _nodes("b", 30)
    for i in range(30, 40):
        out.append({"node_id": f"b-{i}", "parent_id": "b-site", "full_name": f"/RENAMED/N{i}", "source_ref": f"=1/{i}",
                    "kind": "EQUI", "depth": 2, "attrs": {"TYPE": "EQUI"}})  # fmt: skip
    for i in range(100, 104):
        out.append({"node_id": f"b-{i}", "parent_id": "b-site", "full_name": f"/ONLY-B/N{i}", "source_ref": f"=9/{i}",
                    "kind": "EQUI", "depth": 2, "attrs": {"TYPE": "EQUI"}})  # fmt: skip
    return out


@needs_postgres
@pytest.mark.asyncio
async def test_a_drop_is_checked_on_the_exact_coverage_counted_over_every_row():
    async with _world() as w:
        await _ingest(w, "shared", w.a, _nodes("a", 40))
        await _ingest(w, "shared", w.b, _mixed_b_nodes())
        exact = 41 / 45
        # Shadow: checked on the (whole-table, small) sample; nothing exact is counted.
        shadow = await ap.resolve(w.pool, keep_provider=w.a, collections=[w.coll], mode="shadow", min_coverage=0.5)
        [e] = shadow["collections"]
        assert e["coverage_kind"] == "sampled"
        # Drop: counted over every row, by full_name, else source_ref, and cached for these partitions.
        drop = await ap.resolve(w.pool, keep_provider=w.a, collections=[w.coll], mode="drop", min_coverage=0.9)
        [e] = drop["collections"]
        assert e["coverage_kind"] == "exact" and e["coverage"] == pytest.approx(exact)
        row = await w.pool.fetchrow(
            "SELECT exact_a_in_b, exact_b_in_a FROM attr_overlaps WHERE collection = $1",
            w.coll,
        )
        cached = [v for v in (row["exact_a_in_b"], row["exact_b_in_a"]) if v is not None]
        assert cached == [pytest.approx(exact)]
        [group] = [g for g in (await ap.list_overlaps(w.pool))["groups"] if g["collection"] == w.coll]
        [pair] = group["pairs"]
        b_side = "exact_a_in_b" if pair["a"]["provider"] == w.b else "exact_b_in_a"
        assert pair[b_side] == pytest.approx(exact)
        # Above the exact value: refused, and the reason says which coverage it was.
        high = await ap.resolve(w.pool, keep_provider=w.a, collections=[w.coll], mode="drop", min_coverage=0.95)
        assert high["collections"] == [] and high["refused"][0]["reason"] == "exact coverage 91.1% is below 95%"
        # A shadow afterwards uses the cached exact count.
        again = await ap.resolve(w.pool, keep_provider=w.a, collections=[w.coll], mode="shadow", min_coverage=0.5)
        assert again["collections"][0]["coverage_kind"] == "exact"
        # A reingest makes the cached count stale: no longer listed as exact.
        await _ingest(w, "shared", w.b, _mixed_b_nodes()[:-1])
        [group] = [g for g in (await ap.list_overlaps(w.pool))["groups"] if g["collection"] == w.coll]
        assert group["pairs"][0][b_side] is None


@needs_postgres
@pytest.mark.asyncio
async def test_an_exact_count_that_times_out_refuses_the_drop_but_not_a_shadow(monkeypatch):
    async def too_slow(conn, loser, winner, *, timeout_ms=None):
        raise asyncpg.QueryCanceledError("canceling statement due to statement timeout")

    monkeypatch.setattr(ap, "exact_coverage", too_slow)
    async with _world() as w:
        await _ingest(w, "shared", w.a, _nodes("a", 20))
        await _ingest(w, "shared", w.b, _nodes("b", 20))
        drop = await ap.resolve(w.pool, keep_provider=w.a, collections=[w.coll], mode="drop", min_coverage=0.9)
        assert drop["collections"] == []
        assert drop["refused"][0]["reason"] == "exact coverage timed out; shadowing is still allowed"
        shadow = await ap.resolve(w.pool, keep_provider=w.a, collections=[w.coll], mode="shadow", min_coverage=0.9)
        assert [e["coverage_kind"] for e in shadow["collections"]] == ["sampled"]


class _NoStorage:
    async def list_child_names(self, scope, prefix):
        return []

    async def list_prefix(self, scope, prefix):
        return []


@needs_postgres
@pytest.mark.asyncio
async def test_purge_previews_then_runs_exactly_that_once():
    async with _world() as w:
        tag = w.a.rsplit("-", 1)[-1]
        user = f"tester-{tag}"
        await _ingest(w, "shared", w.b, _nodes("b", 10))
        await _ingest(w, "shared", w.b, _nodes("b", 10), collection=f"{w.coll}keep")
        # The provider's listing no longer offers the first collection, for ten days now.
        await dbm.record_source_listing(w.pool, provider=w.b, offered=[f"{w.coll}keep"])
        await w.pool.execute(
            "UPDATE attr_collections SET source_checked_at = NOW() - INTERVAL '10 days' "
            "WHERE provider = $1 AND collection = $2",
            w.b,
            w.coll,
        )
        await w.pool.execute(
            "INSERT INTO asset_sweep_runs (scope, provider, plugin_id, job, requested_via, status, heartbeat_at) "
            "VALUES ('providers', $1, 'p', 'sweep', 'user', 'running', NOW() - INTERVAL '3 days')",
            w.b,
        )
        spec = dp.parse_spec({"kinds": ["unlisted", "zombie_runs"], "provider": w.b})
        pre = await dp.preview(w.pool, _NoStorage(), spec, user=user)
        assert pre["kinds"]["unlisted"]["count"] == 1 and pre["kinds"]["zombie_runs"]["count"] == 1
        assert pre["collections"][0]["collection"] == w.coll and pre["collections"][0]["rows"] == 11
        assert pre["kinds"]["unlisted"]["bytes"] > 0

        with pytest.raises(dp.PurgeConflict):  # another spec than the one previewed
            await dp.confirm(w.pool, _NoStorage(), {**spec, "kinds": ["unlisted"]}, pre["token"], user=user)
        done = await dp.confirm(w.pool, _NoStorage(), spec, pre["token"], user=user)
        assert done["kinds"]["unlisted"]["count"] == 1 and done["kinds"]["zombie_runs"]["count"] == 1
        assert "attr_values" in done["vacuum"]["ran"]
        left = {
            r["collection"]
            for r in await w.pool.fetch("SELECT collection FROM attr_collections WHERE provider = $1", w.b)
        }
        assert left == {f"{w.coll}keep"}
        assert await w.pool.fetchval("SELECT status FROM asset_sweep_runs WHERE provider = $1", w.b) == "cancelled"
        assert (
            await w.pool.fetchval(
                "SELECT count(*) FROM audit_log WHERE action = 'db_purge' AND key LIKE $1", f"db_purge/{pre['token']}%"
            )
            == 1
        )
        with pytest.raises(dp.PurgeConflict):  # a token is good once
            await dp.confirm(w.pool, _NoStorage(), spec, pre["token"], user=user)


@needs_postgres
@pytest.mark.asyncio
async def test_a_purge_skips_what_changed_since_the_preview():
    async with _world() as w:
        await _ingest(w, "shared", w.b, _nodes("b", 10))
        await dbm.record_source_listing(w.pool, provider=w.b, offered=["something-else"])
        await w.pool.execute(
            "UPDATE attr_collections SET source_checked_at = NOW() - INTERVAL '10 days' WHERE provider = $1", w.b
        )
        spec = dp.parse_spec({"kinds": ["unlisted"], "provider": w.b})
        pre = await dp.preview(w.pool, _NoStorage(), spec, user="tester")
        await _ingest(w, "shared", w.b, _nodes("b", 12))  # reingested meanwhile: listed again
        done = await dp.confirm(w.pool, _NoStorage(), spec, pre["token"], user="tester")
        assert done["kinds"]["unlisted"]["count"] == 0 and len(done["kinds"]["unlisted"]["skipped"]) == 1
        assert await w.pool.fetchval("SELECT rows FROM attr_collections WHERE provider = $1", w.b) == 13


@needs_postgres
@pytest.mark.asyncio
async def test_staging_in_use_by_a_live_sweep_is_never_purged():
    async with _world() as w:
        old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()

        class _Store:
            async def list_prefix(self, scope, prefix):
                return [FileEntry(f"assets/_staging/st-{w.b}/a.gz", 7, old)]

        spec = dp.parse_spec({"kinds": ["staging"], "scope": "providers", "provider": w.b})
        items, protected = await dp._plan_staging(w.pool, _Store(), "providers", spec, datetime.now(timezone.utc))
        live = await w.pool.fetchval(
            "SELECT count(*) FROM asset_sweep_runs WHERE status = 'running' AND heartbeat_at >= NOW() - INTERVAL '300 seconds'"
        )
        if not live:
            assert [i["staging_id"] for i in items] == [f"st-{w.b}"] and items[0]["bytes"] == 7
        await w.pool.execute(
            "INSERT INTO asset_sweep_runs (scope, provider, plugin_id, job, requested_via, status, created_at) "
            "VALUES ('providers', $1, 'p', 'sweep', 'user', 'running', NOW() - INTERVAL '40 days')",
            w.b,
        )
        items, protected = await dp._plan_staging(w.pool, _Store(), "providers", spec, datetime.now(timezone.utc))
        assert items == [] and "still running" in protected[0]["reason"]


@needs_postgres
@pytest.mark.asyncio
async def test_value_suggestions_stay_inside_their_budget_and_a_backfill_brings_old_sets_up_to_date(monkeypatch):
    monkeypatch.setattr(ai.ndjson, "VALUE_STATS_MAX_DISTINCT", 20)
    monkeypatch.setattr(ai.ndjson, "VALUE_STATS_TOP_N", 4)
    monkeypatch.setattr(ai.ndjson, "NEAR_UNIQUE_MIN_DISTINCT", 10)
    async with _world() as w:
        await _ingest(w, "shared", w.a, _nodes("a", 200))
        row = await w.pool.fetchrow(
            "SELECT high_card_keys, truncated_keys, near_unique_keys, value_stats_cap, part_key "
            "FROM attr_collections WHERE provider = $1",
            w.a,
        )
        # NAME is one value per node: near-unique, stored nowhere; FUNC (7 values) whole.
        assert "NAME" in row["high_card_keys"] and row["near_unique_keys"] == ["NAME"] and row["truncated_keys"] == []
        assert row["value_stats_cap"] == 20
        assert not await w.pool.fetchval("SELECT count(*) FROM attr_values WHERE part_key = $1 AND key = 'NAME'", row["part_key"])  # fmt: skip
        few = await ai.attr_values(w.pool, scope="shared", key="FUNC", collection=w.coll, limit=50)
        assert few["complete"] and few["mode"] == "browse" and len(few["values"]) == 7 and few["next_cursor"] is None
        # A search-mode key lists nothing until something is typed; then a bounded scan answers.
        bare = await ai.attr_values(w.pool, scope="shared", key="NAME", collection=w.coll)
        assert bare["mode"] == "search" and bare["values"] == [] and not bare["complete"]
        hit = await ai.attr_values(w.pool, scope="shared", key="NAME", prefix="NAME-19", collection=w.coll)
        assert {v["value"] for v in hit["values"]} == {"name-19", *(f"name-19{i}" for i in range(10))}
        assert hit["complete"] and not hit["partial"]
        # The scan reads a bounded number of rows: past it the answer is a sample, and says so.
        monkeypatch.setattr(ai.values, "VALUES_SCAN_ROW_CAP", 5)
        capped = await ai.attr_values(w.pool, scope="shared", key="NAME", prefix="name-1", collection=w.coll)
        assert capped["partial"] and not capped["complete"] and 0 < len(capped["values"]) <= 5
        monkeypatch.setattr(ai.values, "VALUES_SCAN_ROW_CAP", 200_000)
        # No budget left means partial, never a timeout.
        late = await ai.attr_values(w.pool, scope="shared", key="NAME", prefix="name-1", collection=w.coll, budget_s=0)
        assert late["partial"] and late["values"] == [] and not late["complete"]

        # A set from before: histograms built under a cap of 2 (FUNC kept 2 values), NAME unflagged.
        await w.pool.execute(
            "UPDATE attr_collections SET value_stats_cap = 2, near_unique_keys = '{}', truncated_keys = '{FUNC}', "
            "high_card_keys = '{FUNC,NAME}' WHERE part_key = $1",
            row["part_key"],
        )
        await w.pool.execute(
            "DELETE FROM attr_values WHERE part_key = $1 AND key = 'FUNC' AND value NOT IN ('F0', 'F1')",
            row["part_key"],
        )
        old = await ai.attr_values(w.pool, scope="shared", key="FUNC", collection=w.coll)
        assert old["mode"] == "search" and old["truncated"]
        pending = await ai.backfill_value_histograms(w.pool, provider=w.a, dry_run=True)
        assert pending["remaining"] == 2
        done = await ai.backfill_value_histograms(w.pool, provider=w.a)
        assert done["remaining"] == 0 and not done["errors"]
        assert {d["key"]: (d["outcome"], d["values"]) for d in done["done"]} == {
            "FUNC": ("complete", 7),
            "NAME": ("near_unique", 0),
        }
        row = await w.pool.fetchrow(
            "SELECT high_card_keys, truncated_keys, near_unique_keys, value_stats_cap FROM attr_collections WHERE provider = $1",
            w.a,
        )
        assert row["high_card_keys"] == ["NAME"] and row["truncated_keys"] == [] and row["near_unique_keys"] == ["NAME"]
        assert row["value_stats_cap"] == 20
        back = await ai.attr_values(w.pool, scope="shared", key="FUNC", collection=w.coll)
        assert back["mode"] == "browse" and back["complete"] and len(back["values"]) == 7
        assert (await ai.backfill_value_histograms(w.pool, provider=w.a, dry_run=True))["remaining"] == 0
