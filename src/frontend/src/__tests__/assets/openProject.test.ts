import { strict as assert } from "node:assert";
import { test } from "node:test";

import {
  NO_PROJECT_CHOSEN,
  addToOrder,
  failureStatus,
  noGeometryYet,
  plainFailure,
  grantedHere,
  moveInOrder,
  openProjectPlan,
  parseOpenOrder,
  providerOrder,
  removeFromOrder,
  serialiseOpenOrder,
  type CollectionProvider,
  type OpenProjectGrant,
} from "../../assets/openProject";

// One collection, fed by three providers: Alfa and Bravo have geometry in it, Charlie has none.
const providers: CollectionProvider[] = [
  { id: "prov-b", name: "Bravo", top: ["s3"] },
  { id: "prov-a", name: "Alfa", top: ["s1", "s2"] },
  { id: "prov-c", name: "Charlie", top: [] },
];

test("the stored order is respected: its first provider with geometry in the collection is loaded", () => {
  const plan = openProjectPlan("c1", providers, ["prov-b", "prov-a"]);
  assert.ok("provider" in plan);
  assert.equal(plan.provider, "prov-b");
  assert.deepEqual(plan.nodes, [{ provider: "prov-b", collection: "c1", subject: "s3" }]);
  assert.deepEqual(plan.passedOver, []);
});

test("a provider without geometry in this collection falls through to the next", () => {
  const plan = openProjectPlan("c1", providers, ["prov-c", "prov-a"]);
  assert.ok("provider" in plan);
  assert.equal(plan.provider, "prov-a");
  assert.deepEqual(plan.nodes.map((n) => n.subject), ["s1", "s2"]);
  assert.deepEqual(plan.passedOver, ["prov-c"]);
});

test("with no order stored, providers are tried by display name", () => {
  const plan = openProjectPlan("c1", providers, []);
  assert.ok("provider" in plan);
  assert.equal(plan.provider, "prov-a"); // "Alfa" sorts first
  // Listed providers first, then the rest by name; an id that is not a provider here is dropped.
  assert.deepEqual(providerOrder(providers, ["prov-x", "prov-c"]), ["prov-c", "prov-a", "prov-b"]);
  // A provider without a display name sorts by its id among the names.
  assert.deepEqual(providerOrder([...providers, { id: "prov-0", name: "", top: [] }], []), [
    "prov-a",
    "prov-b",
    "prov-c",
    "prov-0",
  ]);
});

test("no provider with geometry, or none at all, is a reason, not a plan", () => {
  const none = providers.map((p) => ({ ...p, top: [] }));
  assert.deepEqual(openProjectPlan("c1", none, ["prov-a"]), { reason: noGeometryYet("c1") });
  assert.deepEqual(openProjectPlan("c1", [], []), { reason: noGeometryYet("c1") });
});

test("without a chosen collection there is nothing to open", () => {
  assert.deepEqual(openProjectPlan(null, providers, []), { reason: NO_PROJECT_CHOSEN });
});

test("nodes already in the scene, at any revision, are not loaded again", () => {
  const loaded = [
    "assets:prov-a/c1/s1@20260101T000000Z",
    // Loaded as one node of s2's build: not s2 itself.
    "assets:prov-a/c1/s2@20260101T000000Z#child",
    // The same subject in another collection is another node.
    "assets:prov-a/c2/s2@20260101T000000Z",
    "local-file.glb",
  ];
  const plan = openProjectPlan("c1", providers, ["prov-a"], loaded);
  assert.ok("provider" in plan);
  assert.deepEqual(plan.nodes.map((n) => n.subject), ["s2"]);
  assert.equal(plan.alreadyLoaded, 1);

  // Everything loaded: the same provider, nothing to do -- not the next provider's copy.
  const done = openProjectPlan("c1", providers, ["prov-a", "prov-b"], ["assets:prov-a/c1/s1@r", "assets:prov-a/c1/s2@r"]);
  assert.ok("provider" in done);
  assert.equal(done.provider, "prov-a");
  assert.deepEqual(done.nodes, []);
  assert.equal(done.alreadyLoaded, 2);
});

test("a store collection counts only for the providers granted to the scope there", () => {
  const grants: OpenProjectGrant[] = [{ provider: "prov-b", collection: "C2", geometry: true }];
  assert.equal(grantedHere(grants, "prov-b", "c2"), true);
  assert.equal(grantedHere(grants, "prov-a", "c2"), false);
  // No grant covers c1: it is the scope's own collection, every provider in it counts.
  assert.equal(grantedHere(grants, "prov-a", "c1"), true);
  // An attributes-only grant does not make the collection the store's.
  assert.equal(grantedHere([{ provider: "prov-b", collection: null, geometry: false }], "prov-a", "c2"), true);
  assert.equal(grantedHere([{ provider: "prov-b", collection: null, geometry: true }], "prov-a", "c2"), false);
});

test("the stored order parses leniently and serialises unset as empty", () => {
  assert.deepEqual(parseOpenOrder('[" a ", "b", "a", 3, ""]'), ["a", "b"]);
  assert.deepEqual(parseOpenOrder("not json"), []);
  assert.deepEqual(parseOpenOrder('{"a": 1}'), []);
  assert.deepEqual(parseOpenOrder(null), []);
  assert.deepEqual(parseOpenOrder(""), []);
  assert.equal(serialiseOpenOrder([]), "");
  assert.equal(serialiseOpenOrder(["b", "a", "b"]), '["b","a"]');
});

test("the order is edited by moving, adding and removing providers", () => {
  assert.deepEqual(moveInOrder(["a", "b", "c"], "c", -1), ["a", "c", "b"]);
  assert.deepEqual(moveInOrder(["a", "b", "c"], "a", -1), ["a", "b", "c"]);
  assert.deepEqual(moveInOrder(["a", "b", "c"], "a", 5), ["b", "c", "a"]);
  assert.deepEqual(moveInOrder(["a"], "x", 1), ["a"]);
  assert.deepEqual(addToOrder(["a"], "b"), ["a", "b"]);
  assert.deepEqual(addToOrder(["a"], "a"), ["a"]);
  assert.deepEqual(removeFromOrder(["a", "b"], "a"), ["b"]);
});

test("a client error is shown in plain words, the technical message kept as detail", () => {
  // As the API client throws it: an `ApiError` with its status.
  const apiError = Object.assign(new Error("getAssetIndex(user:me, alpha) failed: 404 Not Found — no published collection 'alpha'"), {
    status: 404,
  });
  const out = plainFailure("project", "ALPHA", apiError);
  assert.equal(
    out.text,
    "Could not read project ALPHA from the server (it answered 404). It may have been removed or renamed: refresh the Sources tab, then try again.",
  );
  assert.equal(out.detail, apiError.message);
  assert.ok(!out.text.includes("getAssetIndex"));

  // As the Sources tab's store keeps it: the message alone, its status read out of it.
  const stored = "getGeometryRollup(alpha) failed: 503 Service Unavailable";
  assert.equal(failureStatus(stored), 503);
  assert.equal(
    plainFailure("geometry", "ALPHA", stored).text,
    "Could not find out which parts of ALPHA have geometry (it answered 503). The server had a problem: try again in a moment.",
  );

  // The server not reached at all, and an error with no status.
  assert.equal(
    plainFailure("node", "Deck A", new TypeError("Failed to fetch")).text,
    "Could not load Deck A (the server could not be reached). Check your connection, then try again.",
  );
  const build = plainFailure("node", "Deck A", new Error("asset build error: worker crashed"));
  assert.equal(build.text, "Could not load Deck A. Try loading it again from the Sources tab.");
  assert.equal(build.detail, "asset build error: worker crashed");
  assert.equal(failureStatus(new Error("no status here")), null);
  assert.match(plainFailure("project", "ALPHA", { status: 403 }).text, /ask an administrator for access/);
});
