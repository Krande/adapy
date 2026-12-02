// Admin -> Database -> "Duplicates across providers": the bulk "keep <provider>" bar -- which
// collections it takes, the stale-overlap gate, batching, and preview -> confirm exactly that.
import assert from "node:assert/strict";
import test from "node:test";

import React from "react";
import {renderToStaticMarkup} from "react-dom/server";

import {BulkKeepBar, ResolvePreview} from "@/components/admin/database/CrossProviderSection";
import {
    coverageInfo,
    coverageLines,
    bulkConfirmable,
    bulkConfirmLabel,
    bulkConfirmRequests,
    bulkKey,
    bulkSelection,
    bulkSpecs,
    chunk,
    mergeResolveResults,
    overlapProviders,
    overlapsStale,
    parseThreshold,
    runBulkConfirm,
    runBulkPreview,
} from "@/components/admin/database/purge";
import type {DbOverlapGroup, DbOverlaps, DbResolveResult, DbResolveSpec} from "@/services/api/adminDb";

const NOW = new Date("2026-11-10T12:00:00Z");
const FRESH = "2026-11-10T06:00:00Z";
const OLD = "2026-11-08T06:00:00Z";

/** A group of `collection` held by provider-a and provider-b; `bInA` is provider-b's coverage in
 *  provider-a (null: not measured). */
function grp(collection: string, bInA: number | null, opts: {aInB?: number | null; extra?: string; bBytes?: number} = {}): DbOverlapGroup {
    const members = [
        {scope: "providers", provider: "provider-a", revision: "2", rows: 100, bytes: 5000, ingested_at: FRESH, shadowed_by: null, match_key: null, coverage_hint: null},
        {scope: "shared", provider: "provider-b", revision: "1", rows: 100, bytes: opts.bBytes ?? 4000, ingested_at: OLD, shadowed_by: null, match_key: null, coverage_hint: null},
    ];
    const pairs: DbOverlapGroup["pairs"] = [
        {a: {scope: "providers", provider: "provider-a"}, b: {scope: "shared", provider: "provider-b"}, a_in_b: opts.aInB ?? 0.9, b_in_a: bInA,
         sample_a: 100, sample_b: 100, match_key: "full_name", note: null, computed_at: FRESH},
    ];
    const providers = ["provider-a", "provider-b"];
    if (opts.extra) {
        providers.push(opts.extra);
        members.push({scope: "shared", provider: opts.extra, revision: "1", rows: 10, bytes: 1000, ingested_at: OLD, shadowed_by: null, match_key: null, coverage_hint: null});
    }
    return {collection, providers, members, pairs, resolutions: [], bytes: members.reduce((s, m) => s + m.bytes, 0)};
}

const groups: DbOverlapGroup[] = [
    grp("coll-full", 1),
    grp("coll-high", 0.97),
    grp("coll-low", 0.6),
    grp("coll-unmeasured", null),
    grp("coll-third", 1, {extra: "provider-c"}), // provider-c's copy never measured against provider-a
    {...grp("coll-other", 1), providers: ["provider-b", "provider-c"], members: [], pairs: []},
];

test("the providers come from the overlaps, the one in most collections first", () => {
    assert.deepEqual(overlapProviders(groups), ["provider-b", "provider-a", "provider-c"]);
});

test("a bulk keep takes each group whose other copies are all covered at the threshold, and skips unmeasured ones", () => {
    const all = bulkSelection(groups, "provider-a", 1);
    assert.deepEqual(all.picked.map((p) => p.collection), ["coll-full"]);
    assert.deepEqual(all.below.map((b) => b.collection), ["coll-high", "coll-low"]);
    assert.deepEqual(all.unmeasured, [
        {collection: "coll-unmeasured", providers: ["provider-b"]},
        {collection: "coll-third", providers: ["provider-c"]},
    ]);
    assert.equal(all.bytes, 4000); // the losing copy's bytes, not the kept one's

    const lower = bulkSelection(groups, "provider-a", 0.95);
    assert.deepEqual(lower.picked.map((p) => p.collection), ["coll-full", "coll-high"]);
    assert.equal(lower.bytes, 8000);
    assert.equal(lower.picked[1].coverage, 0.97);

    // Keeping the other provider reads the other direction (provider-a in provider-b: 90%).
    const keepB = bulkSelection(groups, "provider-b", 0.9);
    assert.deepEqual(keepB.picked.map((p) => p.collection), ["coll-full", "coll-high", "coll-low", "coll-unmeasured"]);
    assert.deepEqual(keepB.picked[0].losers, ["provider-a"]);
    assert.equal(bulkSelection(groups, "provider-b", 0.95).picked.length, 0);
});

test("the threshold is a percentage from 50 to 100, sent as min_coverage on an explicit list", () => {
    assert.equal(parseThreshold("100"), 1);
    assert.equal(parseThreshold("97.5"), 0.975);
    assert.equal(parseThreshold("49"), null);
    assert.equal(parseThreshold("101"), null);
    assert.equal(parseThreshold(""), null);
    assert.equal(parseThreshold("x"), null);
    const [spec] = bulkSpecs(bulkSelection(groups, "provider-a", 0.95), "drop");
    assert.deepEqual(spec, {keep_provider: "provider-a", collections: ["coll-full", "coll-high"], mode: "drop", min_coverage: 0.95});
    assert.equal("all" in spec, false);
});

test("overlap older than a day, or never measured, is stale", () => {
    assert.equal(overlapsStale(FRESH, NOW), false);
    assert.equal(overlapsStale(OLD, NOW), true);
    assert.equal(overlapsStale(null, NOW), true);
});

test("a long list goes in batches, each previewed with its own token", async () => {
    assert.deepEqual(chunk([1, 2, 3, 4, 5], 2), [[1, 2], [3, 4], [5]]);
    const many = Array.from({length: 60}, (_, i) => grp(`coll-${String(i).padStart(2, "0")}`, 1));
    const sel = bulkSelection(many, "provider-a", 1);
    assert.deepEqual(bulkSpecs(sel, "shadow").map((s) => s.collections!.length), [25, 25, 10]);
    // A drop counts every loser's exact coverage in its preview: smaller batches.
    const specs = bulkSpecs(sel, "drop");
    assert.deepEqual(specs.map((s) => s.collections!.length), [10, 10, 10, 10, 10, 10]);
    const progress: string[] = [];
    let n = 0;
    const p = await runBulkPreview(specs, "k", async (spec, dryRun) => {
        assert.equal(dryRun, true);
        return result(spec, `tok-${++n}`);
    }, (d, t) => progress.push(`${d}/${t}`));
    assert.deepEqual(progress, ["1/6", "2/6", "3/6", "4/6", "5/6", "6/6"]);
    assert.deepEqual(p.previews.map((r) => r.token), ["tok-1", "tok-2", "tok-3", "tok-4", "tok-5", "tok-6"]);
    const merged = mergeResolveResults(p.previews)!;
    assert.equal(merged.collections.length, 60);
    assert.equal(merged.frees_bytes, 60 * 4000);
    assert.equal(bulkConfirmLabel(merged, (b) => `${b} B`), "Confirm: drop 60 copies, free 240000 B");
    assert.equal(bulkConfirmLabel({...merged, mode: "shadow"}, (b) => `${b} B`), "Confirm: shadow 60 copies");
});

function result(spec: DbResolveSpec, token?: string): DbResolveResult {
    const cols = spec.collections ?? [];
    return {
        dry_run: token !== undefined,
        keep_provider: spec.keep_provider,
        mode: spec.mode,
        collections: cols.map((c) => ({collection: c, scope: "shared", provider: "provider-b", rows: 100, bytes: 4000, revision: "1", ingested_at: OLD,
            keep: {scope: "providers", provider: spec.keep_provider, rows: 100, revision: "2", ingested_at: FRESH}, coverage: 1, min_coverage: spec.min_coverage,
            action: spec.mode, grant: null, frees_bytes: spec.mode === "drop" ? 4000 : 0})),
        refused: [],
        missing: [],
        grants: [],
        resolved: token === undefined ? cols.length : 0,
        rows: cols.length * 100,
        bytes: cols.length * 4000,
        frees_bytes: spec.mode === "drop" ? cols.length * 4000 : 0,
        errors: [],
        ...(token ? {token, expires_at: "2999-01-01T00:00:00Z"} : {}),
    };
}

test("confirm sends each previewed spec with its token -- never the form's later state", async () => {
    const specs = bulkSpecs(bulkSelection(groups, "provider-a", 0.95), "drop");
    const key = bulkKey(specs, FRESH);
    let n = 0;
    const p = await runBulkPreview(specs, key, async (s) => result(s, `tok-${++n}`));
    assert.equal(bulkConfirmable(p, key, {stale: false, now: NOW}), true);

    // The admin lowers the threshold, switches mode or re-measures after the preview: not confirmable.
    const later = bulkSpecs(bulkSelection(groups, "provider-a", 0.5), "drop");
    assert.equal(bulkConfirmable(p, bulkKey(later, FRESH), {stale: false, now: NOW}), false);
    assert.equal(bulkConfirmable(p, bulkKey(bulkSpecs(bulkSelection(groups, "provider-a", 0.95), "shadow"), FRESH), {stale: false, now: NOW}), false);
    assert.equal(bulkConfirmable(p, bulkKey(specs, "2026-11-10T07:00:00Z"), {stale: false, now: NOW}), false);
    // Stale overlap blocks a drop; an expired token blocks any confirm.
    assert.equal(bulkConfirmable(p, key, {stale: true, now: NOW}), false);
    assert.equal(bulkConfirmable(p, key, {stale: false, now: new Date("3000-01-01T00:00:00Z")}), false);

    const sent: {spec: DbResolveSpec; dryRun: boolean; token?: string}[] = [];
    const {results, error} = await runBulkConfirm(p, async (spec, dryRun, token) => {
        sent.push({spec, dryRun, token});
        return result(spec);
    });
    assert.equal(error, null);
    assert.deepEqual(sent, [{spec: specs[0], dryRun: false, token: "tok-1"}]);
    assert.deepEqual(bulkConfirmRequests(p), [{spec: specs[0], token: "tok-1"}]);
    assert.equal(mergeResolveResults(results)!.resolved, 2);
});

test("a batch that fails stops the confirm and says how far it got", async () => {
    const many = Array.from({length: 30}, (_, i) => grp(`coll-${i}`, 1));
    const specs = bulkSpecs(bulkSelection(many, "provider-a", 1), "shadow");
    let n = 0;
    const p = await runBulkPreview(specs, "k", async (s) => result(s, `tok-${++n}`));
    const tokens: (string | undefined)[] = [];
    const {results, error} = await runBulkConfirm(p, async (spec, _d, token) => {
        tokens.push(token);
        if (token === "tok-2") throw new Error("409 this preview has expired");
        return result(spec);
    });
    assert.deepEqual(tokens, ["tok-1", "tok-2"]);
    assert.equal(results.length, 1);
    assert.match(error!, /batch 2 of 2 failed: 409 this preview has expired/);
});

const overlaps = (computed_at: string | null, gs: DbOverlapGroup[] = groups): DbOverlaps => ({groups: gs, computed_at, refreshed: null});

test("the bulk bar shows the set before preview and lists the unmeasured groups it skips", () => {
    const html = renderToStaticMarkup(
        <BulkKeepBar overlaps={overlaps(FRESH)} onDone={() => {}} onMeasure={() => {}} now={NOW} initial={{provider: "provider-a", threshold: "95", mode: "drop"}}/>,
    );
    assert.match(html, /data-bulk-keep/);
    assert.match(html, /<option value="provider-a" selected="">provider-a<\/option>/);
    assert.match(html, /data-bulk-selection[^>]*><b[^>]*>2<\/b> collection\(s\), 7\.8 ?KB/);
    assert.match(html, /1 below 95%, left out/);
    assert.match(html, /skipped, overlap not measured: coll-unmeasured \(provider-b\), coll-third \(provider-c\)/);
    assert.doesNotMatch(html, /data-bulk-stale/);
    assert.doesNotMatch(html, /<button[^>]*disabled=""[^>]*data-bulk-preview/);
});

test("stale overlap asks for a new measurement and blocks a bulk drop, not a shadow", () => {
    const drop = renderToStaticMarkup(
        <BulkKeepBar overlaps={overlaps(OLD)} onDone={() => {}} onMeasure={() => {}} now={NOW} initial={{provider: "provider-a", mode: "drop"}}/>,
    );
    assert.match(drop, /data-bulk-stale/);
    assert.match(drop, /Measure overlap again/);
    assert.match(drop, /<button[^>]*disabled=""[^>]*data-bulk-preview/);
    const shadow = renderToStaticMarkup(
        <BulkKeepBar overlaps={overlaps(OLD)} onDone={() => {}} onMeasure={() => {}} now={NOW} initial={{provider: "provider-a", mode: "shadow"}}/>,
    );
    assert.match(shadow, /data-bulk-stale/);
    assert.doesNotMatch(shadow, /<button[^>]*disabled=""[^>]*data-bulk-preview/);
});

test("the previewed set confirms with its label; a changed form disables the confirm", async () => {
    const specs = bulkSpecs(bulkSelection(groups, "provider-a", 0.95), "drop");
    const preview = await runBulkPreview(specs, bulkKey(specs, FRESH), async (s) => result(s, "tok-1"));
    const same = renderToStaticMarkup(
        <BulkKeepBar overlaps={overlaps(FRESH)} onDone={() => {}} onMeasure={() => {}} now={NOW}
            initial={{provider: "provider-a", threshold: "95", mode: "drop", preview}}/>,
    );
    assert.match(same, /data-resolve-preview/);
    assert.match(same, /coll-high/);
    assert.match(same, /Confirm: drop 2 copies, free 7\.8 ?KB/);
    assert.doesNotMatch(same, /disabled=""[^>]*data-bulk-confirm/);
    assert.doesNotMatch(same, /data-bulk-outdated/);
    const changed = renderToStaticMarkup(
        <BulkKeepBar overlaps={overlaps(FRESH)} onDone={() => {}} onMeasure={() => {}} now={NOW}
            initial={{provider: "provider-a", threshold: "100", mode: "drop", preview}}/>,
    );
    assert.match(changed, /disabled=""[^>]*data-bulk-confirm/);
    assert.match(changed, /data-bulk-outdated/);
});

test("an exact count stands in for the sample, and is labelled exact or sampled", () => {
    // Sampled 96%, counted exactly 94.5%: the exact value decides, and says so.
    const g = grp("coll-x", 0.96);
    g.pairs[0].exact_b_in_a = 0.945;
    assert.deepEqual(coverageInfo(g, "provider-b", "provider-a"), {value: 0.945, exact: true});
    assert.deepEqual(coverageInfo(g, "provider-a", "provider-b"), {value: 0.9, exact: false});
    assert.deepEqual(coverageLines(g), ["provider-a in provider-b: 90% sampled", "provider-b in provider-a: 94.5% exact"]);
    assert.deepEqual(bulkSelection([g], "provider-a", 0.95).below, [{collection: "coll-x", coverage: 0.945, exact: true}]);
    const sampled = bulkSelection([grp("coll-y", 0.96)], "provider-a", 0.95);
    assert.deepEqual(sampled.picked.map((p) => [p.collection, p.exact]), [["coll-y", false]]);
    const html = renderToStaticMarkup(
        <BulkKeepBar overlaps={overlaps(FRESH, [grp("coll-y", 0.96)])} onDone={() => {}} onMeasure={() => {}} now={NOW}
            initial={{provider: "provider-a", threshold: "95", mode: "drop"}}/>,
    );
    assert.match(html, /data-bulk-sampled[^>]*>.*1 picked on sampled coverage; the preview counts every row/);
});

test("the preview says whether each coverage was counted exactly or sampled", () => {
    const spec = resolveSpecFor(["coll-a"], "drop");
    const r = result(spec, "tok-1");
    r.collections[0] = {...r.collections[0], coverage: 0.9712, coverage_kind: "exact", sampled_coverage: 0.99};
    r.refused = [{...r.collections[0], collection: "coll-b", coverage: null, reason: "exact coverage timed out; shadowing is still allowed"}];
    const html = renderToStaticMarkup(<ResolvePreview result={r}/>);
    assert.match(html, /data-coverage-kind="exact"[^>]*>97\.1%<span[^>]*> exact<\/span>/);
    assert.match(html, /coll-b \(provider-b in shared\) left alone: exact coverage timed out; shadowing is still allowed/);
    const shadow = {...r, mode: "shadow" as const, collections: [{...r.collections[0], coverage_kind: "sampled" as const}]};
    assert.match(renderToStaticMarkup(<ResolvePreview result={shadow}/>), /data-coverage-kind="sampled"[^>]*>97\.1%<span[^>]*> sampled/);
});

function resolveSpecFor(collections: string[], mode: "shadow" | "drop"): DbResolveSpec {
    return {keep_provider: "provider-a", collections, mode, min_coverage: 0.95};
}
