// Admin -> Database: "Purge out-of-date" (preview -> confirm exactly that) and the duplicates
// across providers (measured coverage, "Keep <provider>" with the grants it creates first).
import assert from "node:assert/strict";
import test from "node:test";

import React from "react";
import {renderToStaticMarkup} from "react-dom/server";

import CrossProviderSection, {CrossProviderBody, ResolvePreview} from "@/components/admin/database/CrossProviderSection";
import {
    confirmable,
    confirmRequest,
    coverageLines,
    coverageOf,
    newestProvider,
    partitionPurgeSpec,
    partitionStaleness,
    PURGE_IDLE,
    purgeLines,
    purgeReducer,
    purgeSpec,
    resolveSpec,
    specKey,
} from "@/components/admin/database/purge";
import PurgeSection, {PurgeConfirmDialog, PurgePreview} from "@/components/admin/database/PurgeSection";
import type {DbAttributePartition, DbOverlapGroup, DbPurgeResult, DbResolveResult} from "@/services/api/adminDb";

const preview = (over: Partial<DbPurgeResult> = {}): DbPurgeResult => ({
    dry_run: true,
    token: "tok-1",
    expires_at: "2999-01-01T00:00:00+00:00",
    spec: {kinds: ["unlisted"]},
    kinds: {
        unlisted: {count: 2, bytes: 2048, rows: 30, protected: 1, items: [], protected_items: [], skipped: [], errors: []},
    },
    collections: [{kind: "unlisted", scope: "providers", provider: "provider-b", collection: "collection-x", rows: 30, bytes: 2048, items: 1}],
    bytes: 2048,
    rows: 30,
    took_ms: 3,
    ...over,
});

test("a purge spec is stable: kinds in one order, empty filters left out, the collection lower-cased", () => {
    const a = purgeSpec(["staging", "unlisted", "staging"], {collection: "Collection-X", olderThanDays: 7});
    assert.deepEqual(a, {kinds: ["unlisted", "staging"], collection: "collection-x", older_than_days: 7});
    assert.equal(specKey(a), specKey({...a, kinds: ["staging", "unlisted"]}));
    assert.notEqual(specKey(a), specKey({...a, older_than_days: 8}));
});

test("preview, then confirm sends the previewed spec and its token -- never the form's newer state", () => {
    const spec = purgeSpec(["unlisted"], {provider: "provider-b"});
    let s = purgeReducer(PURGE_IDLE, {type: "preview"});
    assert.equal(s.phase, "previewing");
    assert.equal(confirmable(s, spec), false);
    s = purgeReducer(s, {type: "previewed", spec, preview: preview()});
    assert.equal(s.phase, "preview");
    assert.equal(confirmable(s, spec), true);
    // The admin ticks another kind after the preview: that preview no longer confirms.
    assert.equal(confirmable(s, purgeSpec(["unlisted", "shadowed"], {provider: "provider-b"})), false);
    assert.deepEqual(confirmRequest(s), {spec, token: "tok-1"});
    s = purgeReducer(s, {type: "confirm"});
    assert.equal(s.phase, "confirming");
    s = purgeReducer(s, {type: "confirmed", result: {...preview(), dry_run: false}});
    assert.equal(s.phase, "done");
    assert.equal(purgeReducer(s, {type: "close"}).phase, "idle");
});

test("an expired, empty or failed preview is not confirmable", () => {
    const spec = purgeSpec(["unlisted"]);
    const expired = purgeReducer(PURGE_IDLE, {type: "previewed", spec, preview: preview({expires_at: "2000-01-01T00:00:00Z"})});
    assert.equal(confirmable(expired, spec), false);
    const empty = purgeReducer(PURGE_IDLE, {
        type: "previewed",
        spec,
        preview: preview({kinds: {unlisted: {count: 0, bytes: 0, rows: 0, protected: 0, items: [], protected_items: [], skipped: [], errors: []}}}),
    });
    assert.equal(confirmable(empty, spec), false);
    // A confirm that failed may have spent the token: nothing is left to confirm again.
    let s = purgeReducer(PURGE_IDLE, {type: "previewed", spec, preview: preview()});
    s = purgeReducer(purgeReducer(s, {type: "confirm"}), {type: "failed", error: "409"});
    assert.equal(s.phase, "error");
    assert.equal(confirmRequest(s), null);
});

test("the preview dialog lists each kind and collection with rows and bytes, and confirms exactly that", () => {
    const html = renderToStaticMarkup(
        <PurgeConfirmDialog preview={preview()} busy={false} canConfirm error={null} onConfirm={() => {}} onCancel={() => {}}/>,
    );
    assert.match(html, /data-purge-dialog/);
    assert.match(html, /Sets no longer listed: 2 \(2(\.0)? ?KB\), 1 protected/);
    assert.match(html, /collection-x/);
    assert.match(html, /provider-b/);
    assert.match(html, /data-purge-confirm/);
    const disabled = renderToStaticMarkup(
        <PurgeConfirmDialog preview={preview()} busy={false} canConfirm={false} error="expired" onConfirm={() => {}} onCancel={() => {}}/>,
    );
    assert.match(disabled, /disabled=""[^>]*data-purge-confirm/);
    assert.match(disabled, /expired/);
});

test("a confirm's result names what changed since the preview", () => {
    const done = preview({
        dry_run: false,
        kinds: {unlisted: {count: 1, bytes: 10, rows: 3, protected: 0, items: [], protected_items: [], skipped: [{}], errors: []}},
        vacuum: {ran: ["attr_values"], errors: []},
    });
    const lines = purgeLines(done, (n) => `${n} B`);
    assert.deepEqual(lines, ["Sets no longer listed: 1 (10 B), 1 changed since the preview, left alone"]);
    assert.match(renderToStaticMarkup(<PurgePreview result={done}/>), /VACUUM \(ANALYZE\) ran on attr_values/);
});

test("the Database tab offers the database kinds, the Storage tab the object-store kinds", () => {
    const closed = renderToStaticMarkup(<PurgeSection where="db"/>);
    assert.match(closed, /data-purge-open[^>]*>Purge out-of-date…/);
    const db = renderToStaticMarkup(<PurgeSection where="db" initialOpen/>);
    for (const k of ["unlisted", "shadowed", "zombie_runs", "build_tables"]) assert.match(db, new RegExp(`data-purge-kind="${k}"`));
    assert.doesNotMatch(db, /data-purge-kind="staging"/);
    const objects = renderToStaticMarkup(<PurgeSection where="objects" initialOpen/>);
    assert.match(objects, /data-purge-kind="asset_revisions"/);
    assert.match(objects, /data-purge-kind="staging"/);
    assert.doesNotMatch(objects, /data-purge-kind="unlisted"/);
    // The row action opens with its collection named and only its kinds ticked.
    const row = renderToStaticMarkup(
        <PurgeSection where="db" initialOpen filters={{scope: "shared", provider: "provider-b", collection: "collection-x"}} defaultKinds={["unlisted", "shadowed"]}/>,
    );
    assert.match(row, /provider-b · collection-x · shared/);
    assert.match(row, /data-purge-kind="unlisted" checked=""/);
    assert.match(row, /data-purge-kind="zombie_runs"\/>/);
});

const part = (extra: Partial<DbAttributePartition>): DbAttributePartition => ({
    name: "attr_p_x_0",
    parent: "attr_nodes",
    scope: "shared",
    provider: "provider-b",
    collection: "Collection-X",
    revision: "r1",
    rows: 1,
    rows_exact: true,
    indexed_rows: 1,
    ingested_at: null,
    total_bytes: 1,
    table_bytes: 1,
    index_bytes: 0,
    toast_bytes: 0,
    ...extra,
});

test("a partition row says why it is out of date and purges only itself", () => {
    assert.equal(partitionStaleness(part({})), null);
    assert.equal(partitionStaleness(part({source_status: "unlisted"})), "no longer listed by its provider");
    assert.equal(partitionStaleness(part({shadowed_by: "provider-a"})), "shadowed by provider-a");
    assert.deepEqual(partitionPurgeSpec(part({})), {kinds: ["unlisted", "shadowed"], scope: "shared", provider: "provider-b", collection: "collection-x"});
    assert.equal(partitionPurgeSpec(part({scope: null})), null);
});

const group: DbOverlapGroup = {
    collection: "collection-x",
    providers: ["provider-a", "provider-b"],
    members: [
        {scope: "providers", provider: "provider-a", revision: "2", rows: 100, bytes: 5000, ingested_at: "2026-11-02T00:00:00Z", shadowed_by: null, match_key: null, coverage_hint: null},
        {scope: "projects/p1", provider: "provider-b", revision: "1", rows: 98, bytes: 4000, ingested_at: "2026-10-01T00:00:00Z", shadowed_by: null, match_key: null, coverage_hint: null},
    ],
    pairs: [
        {a: {scope: "providers", provider: "provider-a"}, b: {scope: "projects/p1", provider: "provider-b"}, a_in_b: 0.9, b_in_a: 0.985,
         sample_a: 100, sample_b: 98, match_key: "full_name", note: null, computed_at: "2026-11-03T00:00:00Z"},
    ],
    resolutions: [],
    bytes: 9000,
};

test("coverage reads both directions and the newest copy is suggested", () => {
    assert.equal(coverageOf(group, "provider-b", "provider-a"), 0.985);
    assert.equal(coverageOf(group, "provider-a", "provider-b"), 0.9);
    assert.deepEqual(coverageLines(group), ["provider-a in provider-b: 90% sampled", "provider-b in provider-a: 98.5% sampled"]);
    assert.equal(newestProvider(group), "provider-a");
    assert.deepEqual(resolveSpec(["collection-x"], "provider-a", "drop"), {keep_provider: "provider-a", collections: ["collection-x"], mode: "drop"});
    assert.deepEqual(resolveSpec("all", "provider-a", "shadow"), {keep_provider: "provider-a", all: true, mode: "shadow"});
});

test("the duplicates-across-providers section lists each provider's copy and a Keep action per provider", () => {
    const html = renderToStaticMarkup(<CrossProviderBody overlaps={{groups: [group], computed_at: "2026-11-03T00:00:00Z", refreshed: null}} onDone={() => {}}/>);
    assert.match(html, /data-overlap-group="collection-x"/);
    assert.match(html, /provider-a<span[^>]*> \(newest\)/);
    assert.match(html, /Keep provider-a/);
    assert.match(html, /Keep provider-b/);
    assert.match(html, /98 rows/);
    assert.match(renderToStaticMarkup(<CrossProviderBody overlaps={{groups: [], computed_at: null, refreshed: null}} onDone={() => {}}/>),
        /not measured yet/);
    assert.match(renderToStaticMarkup(<CrossProviderSection onDone={() => {}}/>), /Duplicates across providers/);
});

test("a resolve preview names the grants it creates first, the coverage and the bytes freed", () => {
    const result: DbResolveResult = {
        dry_run: true,
        keep_provider: "provider-a",
        mode: "drop",
        collections: [
            {collection: "collection-x", scope: "projects/p1", provider: "provider-b", rows: 98, bytes: 4000, revision: "1", ingested_at: null,
             keep: {scope: "providers", provider: "provider-a", rows: 100, revision: "2", ingested_at: null}, coverage: 0.985, min_coverage: 0.95,
             action: "drop", grant: {target_scope: "projects/p1", provider: "provider-a", collection: "collection-x"}, frees_bytes: 4000},
        ],
        refused: [{collection: "collection-y", scope: "shared", provider: "provider-b", rows: 1, bytes: 1, revision: null, ingested_at: null, reason: "coverage 40% is below 95%"}],
        missing: [],
        grants: [{target_scope: "projects/p1", provider: "provider-a", collection: "collection-x"}],
        resolved: 0,
        rows: 98,
        bytes: 4000,
        frees_bytes: 4000,
        errors: [],
    };
    const html = renderToStaticMarkup(<ResolvePreview result={result}/>);
    assert.match(html, /data-resolve-grants/);
    assert.match(html, /collection-x → projects\/p1/);
    assert.match(html, /providers \(granted\)/);
    assert.match(html, /98.5%/);
    assert.match(html, /data-resolve-refused/);
    assert.match(html, /coverage 40% is below 95%/);
});
