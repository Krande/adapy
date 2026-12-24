/**
 * Which collections the Sources tab lists, and how many requests that takes: one, from a server that
 * says which are sources; a roll-up each from one that does not.
 */

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

import type { WireAssetSources, WireGeometryRollup } from "../../assets/types";
import { createAssetBrowserLoader, type AssetsApiLike } from "../../state/assetBrowserLoader";
import { useAssetBrowserStore } from "../../state/assetBrowserStore";

const SCOPE = "user:me";
const names = Array.from({ length: 70 }, (_, i) => `area${String(i).padStart(2, "0")}`);
const listed = () => useAssetBrowserStore.getState().collections;

const rollup = (collection: string, rows: number): WireGeometryRollup =>
  ({ schema: "ada.assets/geometry@1", collection, index_token: "t", providers: {}, any: { here: [], below: [] }, stats: { documents: 1, rows } }) as never;

/** A server's answers; notes the roll-ups asked for. The opened collection's own is not noted. */
function server(sources: () => Promise<WireAssetSources>) {
  const seen = { rollups: [] as string[] };
  const api: AssetsApiLike = {
    listCollections: async () => names,
    listSources: sources,
    async getAssetIndex(_scope, collection) {
      return { collections: collection ? { [collection]: [] } : {}, malformed: [] };
    },
    async getAssetTree() {
      throw new Error("no tree is read here");
    },
    async getGeometryRollup(_scope, collection) {
      if (listed() !== null) return rollup(collection, 1); // the opened collection's own
      seen.rollups.push(collection);
      return rollup(collection, collection === "area03" ? 0 : 5);
    },
  };
  return { api, seen };
}

beforeEach(() => useAssetBrowserStore.getState().resetForScope(SCOPE));

test("a server that says which collections are sources is asked once, and for no roll-up", async () => {
  let asks = 0;
  const { api, seen } = server(async () => {
    asks++;
    return { collections: names, sources: Object.fromEntries(names.map((n) => [n, { listed: n !== "area03" }])) };
  });
  await createAssetBrowserLoader(useAssetBrowserStore, api).loadCollections(SCOPE);
  assert.deepEqual(listed(), names.filter((n) => n !== "area03"));
  assert.deepEqual([asks, seen.rollups.length], [1, 0]);
});

test("an older server is asked for each roll-up, for the same list", async () => {
  // It ignores the question and answers the names alone.
  const { api, seen } = server(async () => ({ collections: names }));
  await createAssetBrowserLoader(useAssetBrowserStore, api).loadCollections(SCOPE);
  assert.deepEqual(listed(), names.filter((n) => n !== "area03"));
  assert.equal(seen.rollups.length, 70);
});

test("a server that cannot answer now leaves every collection listed, and is not asked 70 things instead", async (t) => {
  const warn = t.mock.method(console, "warn", () => {});
  const { api, seen } = server(async () => {
    throw new Error("504 Gateway Timeout");
  });
  await createAssetBrowserLoader(useAssetBrowserStore, api).loadCollections(SCOPE);
  assert.deepEqual(listed(), names);
  assert.equal(seen.rollups.length, 0);
  assert.equal(warn.mock.callCount(), 1);
});
