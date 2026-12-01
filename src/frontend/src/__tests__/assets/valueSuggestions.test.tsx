// Value suggestions: one lookup per key, filtered locally when the list is complete, and a status
// that says loading / failed / incomplete instead of staying silent.
import assert from "node:assert/strict";
import test from "node:test";

import React from "react";
import {renderToStaticMarkup} from "react-dom/server";

import {filterByPrefix, needsServer, suggestionNote, valueCacheKey} from "@/assets/valueSuggestions";
import SuggestionStatus from "@/components/asset_browser/SuggestionStatus";

const list = (complete: boolean, extra = {}) => ({
    values: [
        {value: "MS", count: 9},
        {value: "MSX", count: 3},
        {value: "PS", count: 2},
        {value: 7, count: 1},
    ],
    complete,
    truncated: false,
    partial: false,
    ...extra,
});

test("a complete list answers every prefix locally; an incomplete one asks per prefix", () => {
    assert.equal(needsServer(undefined, ""), true);
    assert.equal(needsServer(list(true), "M"), false);
    assert.equal(needsServer(list(true), ""), false);
    assert.equal(needsServer(list(false), ""), false); // the whole list already shows the commonest
    assert.equal(needsServer(list(false), "M"), true);
    assert.deepEqual(filterByPrefix(list(true).values, "MS").map((v) => v.value), ["MS", "MSX"]);
    assert.deepEqual(filterByPrefix(list(true).values, "ms"), []); // case-sensitive, as the server
    assert.deepEqual(filterByPrefix(list(true).values, "7").map((v) => v.value), [7]);
    assert.equal(filterByPrefix(list(true).values, "", 2).length, 2);
});

test("lookups are cached per scope, partition and key", () => {
    const a = valueCacheKey("shared", {collection: "x"}, "FUNC");
    assert.equal(a, valueCacheKey("shared", {collection: "x"}, "FUNC"));
    assert.notEqual(a, valueCacheKey("shared", {collection: "y"}, "FUNC"));
    assert.notEqual(a, valueCacheKey("shared", {collection: "x"}, "TYPE"));
});

test("the status says loading, failure or an incomplete list", () => {
    assert.equal(suggestionNote(list(true)), null);
    assert.match(suggestionNote(list(false, {partial: true}))!, /sampled/);
    assert.match(suggestionNote(list(false, {truncated: true}))!, /commonest/);
    assert.match(renderToStaticMarkup(<SuggestionStatus loading error={null} note={null}/>), /data-suggestions-loading/);
    assert.match(renderToStaticMarkup(<SuggestionStatus loading={false} error="504 Gateway Timeout" note={null}/>), /unavailable: 504 Gateway Timeout/);
    assert.match(renderToStaticMarkup(<SuggestionStatus loading={false} error={null} note="sampled"/>), /data-suggestions-note/);
    assert.equal(renderToStaticMarkup(<SuggestionStatus loading={false} error={null} note={null}/>), "");
});
