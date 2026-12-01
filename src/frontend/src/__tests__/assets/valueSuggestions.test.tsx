// Value suggestions a page at a time: page 1 on open, the next near the end of the list, the list
// again from the server per typed prefix (the superseded request aborted), and a search-mode key
// that is typed into, never listed. Plus the status beside the box and the dropdown's notices.
import assert from "node:assert/strict";
import test from "node:test";

import React from "react";
import {renderToStaticMarkup} from "react-dom/server";

import {
    dropdownNotice,
    EMPTY_PAGER_STATE,
    LOAD_MORE_WITHIN,
    moveActive,
    suggestionNote,
    ValuePager,
    type FetchValuePage,
    type Schedule,
} from "@/assets/valueSuggestions";
import type {SearchValueList, SearchValueMode} from "@/services/api/attributeSearch";
import SuggestionStatus from "@/components/asset_browser/SuggestionStatus";
import {ValueListFooter} from "@/components/asset_browser/ValueCombobox";

/** A server of `total` values ("v000"...), paged by an index cursor, filtered by prefix. */
function fakeServer(total: number, opts: {mode?: SearchValueMode; partial?: boolean} = {}) {
    const calls: {prefix: string; cursor: string | null; signal: AbortSignal; resolve: () => void}[] = [];
    const values = Array.from({length: total}, (_, i) => ({value: `v${String(i).padStart(3, "0")}`, count: total - i}));
    const fetchPage: FetchValuePage = ({prefix, cursor}, signal) =>
        new Promise<SearchValueList>((resolve, reject) => {
            const answer = () => {
                if (signal.aborted) return reject(Object.assign(new Error("aborted"), {name: "AbortError"}));
                const mode = opts.mode ?? "browse";
                const matching = mode === "search" && !prefix ? [] : values.filter((v) => v.value.startsWith(prefix.toLowerCase()));
                const start = cursor ? Number(cursor) : 0;
                const page = matching.slice(start, start + 50);
                const next = start + 50 < matching.length ? String(start + 50) : null;
                resolve({values: page, next_cursor: next, mode, complete: !opts.partial, truncated: false, partial: !!opts.partial});
            };
            calls.push({prefix, cursor, signal, resolve: answer});
        });
    return {calls, fetchPage};
}

/** A scheduler the test fires by hand. */
function manualClock() {
    const pending: {fn: () => void; cancelled: boolean}[] = [];
    const schedule: Schedule = (fn) => {
        const t = {fn, cancelled: false};
        pending.push(t);
        return () => {
            t.cancelled = true;
        };
    };
    const fire = () => {
        for (const t of pending.splice(0)) if (!t.cancelled) t.fn();
    };
    return {schedule, fire, pending};
}

const settle = () => new Promise((r) => setTimeout(r, 0));

test("opening loads page 1; scrolling near the end loads the next, one request at a time", async () => {
    const srv = fakeServer(120);
    const pager = new ValuePager(srv.fetchPage, manualClock().schedule);
    pager.maybeLoadMore(0); // nothing before the first page
    assert.equal(srv.calls.length, 0);
    pager.open();
    pager.open(); // already on its way
    assert.equal(srv.calls.length, 1);
    assert.equal(pager.state.loading, true);
    srv.calls[0].resolve();
    await settle();
    assert.equal(pager.state.items.length, 50);
    assert.equal(pager.state.loaded, true);
    assert.equal(pager.state.nextCursor, "50");

    pager.maybeLoadMore(50 - LOAD_MORE_WITHIN - 1); // not near the end yet
    assert.equal(srv.calls.length, 1);
    pager.maybeLoadMore(50 - LOAD_MORE_WITHIN);
    pager.maybeLoadMore(49); // already loading
    assert.equal(srv.calls.length, 2);
    assert.equal(srv.calls[1].cursor, "50");
    srv.calls[1].resolve();
    await settle();
    pager.loadMore();
    srv.calls[2].resolve();
    await settle();
    assert.equal(pager.state.items.length, 120);
    assert.deepEqual(pager.state.items.map((v) => v.value).slice(48, 52), ["v048", "v049", "v050", "v051"]);
    assert.equal(pager.state.nextCursor, null);
    pager.loadMore(); // the last page: nothing more to ask
    assert.equal(srv.calls.length, 3);
});

test("typing resets the list and asks the server once typing pauses, aborting the superseded request", async () => {
    const srv = fakeServer(300);
    const clock = manualClock();
    const pager = new ValuePager(srv.fetchPage, clock.schedule);
    pager.open();
    srv.calls[0].resolve();
    await settle();
    pager.loadMore(); // page 2 in flight...
    assert.equal(srv.calls.length, 2);

    pager.setPrefix("v1");
    assert.equal(srv.calls[1].signal.aborted, true); // ...superseded by the prefix
    assert.equal(pager.state.items.length, 0);
    assert.equal(pager.state.loading, true);
    pager.setPrefix("V12"); // still typing: the first debounce is cancelled
    assert.equal(srv.calls.length, 2);
    clock.fire();
    assert.equal(srv.calls.length, 3);
    assert.equal(srv.calls[2].prefix, "V12");
    assert.equal(srv.calls[2].cursor, null);

    pager.setPrefix("V1"); // typed again before the answer: that request is aborted too
    clock.fire();
    assert.equal(srv.calls[2].signal.aborted, true);
    srv.calls[2].resolve(); // a late answer is ignored
    srv.calls[3].resolve();
    await settle();
    assert.equal(pager.state.prefix, "V1");
    assert.equal(pager.state.items.length, 50);
    assert.ok(pager.state.items.every((v) => String(v.value).startsWith("v1")));
    assert.equal(pager.state.error, null);
});

test("a closed dropdown keeps its prefix but asks nothing until it opens", async () => {
    const srv = fakeServer(10);
    const clock = manualClock();
    const pager = new ValuePager(srv.fetchPage, clock.schedule);
    pager.setPrefix("v00");
    clock.fire();
    assert.equal(srv.calls.length, 0);
    pager.open(); // no debounce: the list is wanted now
    assert.equal(srv.calls[0].prefix, "v00");
    srv.calls[0].resolve();
    await settle();
    assert.equal(pager.state.items.length, 10);
    pager.close();
    pager.open(); // loaded: not asked again
    assert.equal(srv.calls.length, 1);
});

test("a search-mode key is typed into, never listed bare", async () => {
    const srv = fakeServer(200, {mode: "search"});
    const clock = manualClock();
    const pager = new ValuePager(srv.fetchPage, clock.schedule);
    pager.open();
    srv.calls[0].resolve();
    await settle();
    assert.equal(pager.state.mode, "search");
    assert.deepEqual(dropdownNotice(pager.state), {kind: "type", text: "Too many values to list -- type to search"});
    pager.setPrefix("v19");
    clock.fire();
    srv.calls[1].resolve();
    await settle();
    assert.deepEqual(pager.state.items.map((v) => v.value), ["v190", "v191", "v192", "v193", "v194", "v195", "v196", "v197", "v198", "v199"]);
    assert.equal(dropdownNotice(pager.state), null);
    pager.setPrefix(""); // cleared: the mode is known, so the bare list is not asked for
    clock.fire();
    assert.equal(srv.calls.length, 2);
    assert.equal(pager.state.loading, false);
    assert.equal(dropdownNotice(pager.state)?.kind, "type");
    assert.match(renderToStaticMarkup(<ValueListFooter state={pager.state}/>), /data-value-notice="type"/);
});

test("a failed page says so; a disposed pager ignores its answers", async () => {
    let fail = true;
    const srv = fakeServer(5);
    const pager = new ValuePager((q, signal) => (fail ? Promise.reject(new Error("504 Gateway Timeout")) : srv.fetchPage(q, signal)));
    pager.open();
    await settle();
    assert.equal(pager.state.error, "504 Gateway Timeout");
    assert.equal(pager.state.loading, false);
    assert.equal(dropdownNotice(pager.state)?.kind, "error");
    fail = false;
    const other = new ValuePager(srv.fetchPage);
    other.open();
    other.dispose();
    assert.equal(srv.calls[0].signal.aborted, true);
    srv.calls[0].resolve();
    await settle();
    assert.equal(other.state.items.length, 0);
});

test("arrow keys move through the rows and back to the input; the ends do not wrap", () => {
    assert.equal(moveActive(-1, 1, 0), -1);
    assert.equal(moveActive(-1, 1, 5), 0);
    assert.equal(moveActive(-1, -1, 5), -1);
    assert.equal(moveActive(0, -1, 5), -1);
    assert.equal(moveActive(3, 1, 5), 4);
    assert.equal(moveActive(4, 1, 5), 4);
    assert.equal(moveActive(-1, 10, 50), 9);
    assert.equal(moveActive(5, -10, 50), 0);
    assert.equal(moveActive(45, 10, 50), 49);
});

test("the status and the dropdown say loading, failure, no matches or a sampled list", () => {
    const loaded = {...EMPTY_PAGER_STATE, loaded: true};
    assert.equal(suggestionNote({...loaded, complete: true}), null);
    assert.match(suggestionNote({...loaded, partial: true})!, /sampled/);
    assert.match(suggestionNote({...loaded, truncated: true})!, /commonest/);
    assert.equal(dropdownNotice({...EMPTY_PAGER_STATE, loading: true})?.kind, "loading");
    assert.equal(dropdownNotice({...loaded, prefix: "zz"})?.text, "No value starts with “zz”");
    const sampled = renderToStaticMarkup(<ValueListFooter state={{...loaded, partial: true, items: [{value: "a", count: 1}]}}/>);
    assert.match(sampled, /data-value-notice="partial"/);
    assert.match(renderToStaticMarkup(<ValueListFooter state={{...loaded, loading: true, items: [{value: "a", count: 1}]}}/>), /Loading more/);
    assert.match(renderToStaticMarkup(<SuggestionStatus loading error={null} note={null}/>), /data-suggestions-loading/);
    assert.match(renderToStaticMarkup(<SuggestionStatus loading={false} error="504 Gateway Timeout" note={null}/>), /unavailable: 504 Gateway Timeout/);
    assert.match(renderToStaticMarkup(<SuggestionStatus loading={false} error={null} note="sampled"/>), /data-suggestions-note/);
    assert.equal(renderToStaticMarkup(<SuggestionStatus loading={false} error={null} note={null}/>), "");
});
