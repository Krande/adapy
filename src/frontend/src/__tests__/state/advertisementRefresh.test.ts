// The Builder's worker-advertised catalogs follow the advertisements while a model is open.
//
// A model opened while the worker that serves its engine was still starting got that moment's
// lists -- no such engine, its blueprints a lone "Engine default" -- and kept them until it was
// reopened. The open model now polls the server's advertisement revision and refetches when it
// moves: a model on its default engine takes the shell's now that it is offered, a named engine
// and blueprint are never switched, and a refresh that fails keeps what it had.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

await import("../fixtures/panelRealm");

const D = await import("@/state/cellbuilder/builderDefaults");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { capabilities } = await import("@/services/capabilities");
const { startAdvertisementWatch, stopAdvertisementWatch } = await import("@/state/cellbuilder/advertisementWatch");

type Engine = import("@/services/api/proceduralCatalog").ProceduralEngineSummary;
type Blueprint = import("@/services/api/proceduralCatalog").ProceduralBlueprintOption;

const engine = (slug: string, origin: Engine["origin"], extra: Partial<Engine> = {}): Engine => ({
  id: slug, slug, name: slug, description: null, revision: 0, origin, ...extra,
});
const blueprint = (slug: string, name = slug) => ({ slug, name, description: "", origin: "code" }) as Blueprint;

const BUILTIN = engine("adapy-default", "builtin");
const TOOL = engine("tool-engine", "worker", { supports_grouping: true });
const PLACEHOLDER = [blueprint("engine-default", "Engine default")];
const PREFERRED_BLUEPRINT = "Preferred blueprint";

/** What the server answers; a test moves it to "the worker came up". */
interface Server {
  revision: string | null;
  engines: Engine[];
  blueprints: Record<string, Blueprint[]>;
  failEngines?: number;
  calls: { revision: number; catalogs: number };
}

let server: Server;

function booting(): Server {
  return {
    revision: "r-boot",
    engines: [BUILTIN],
    blueprints: { "adapy-default": [blueprint("steel_stru")] },
    calls: { revision: 0, catalogs: 0 },
  };
}

function workerUp(s: Server, ...more: Engine[]): void {
  s.revision = "r-up";
  s.engines = [BUILTIN, TOOL, ...more];
  s.blueprints["tool-engine"] = [blueprint("frame"), blueprint("preferred", PREFERRED_BLUEPRINT)];
}

function stub(s: Server): void {
  server = s;
  const proc = capabilities.procedural as unknown as Record<string, unknown>;
  proc.advertisementRevision = async () => (server.calls.revision++, server.revision);
  proc.listCatalog = async (_scope: string, kind: string) => {
    server.calls.catalogs++;
    if (kind !== "engines") return [];
    if (server.failEngines) {
      server.failEngines--;
      throw new Error("network blip");
    }
    return server.engines;
  };
  proc.listBlueprints = async (_scope: string, eng: string) => server.blueprints[eng] ?? PLACEHOLDER;
  proc.resyncEquipmentTypes = async () => ({ created: [], updated: [], unchanged: [], skipped: [], changes: {} });
}

/** The shell prefers the tool's engine (when a worker offers it) and one of its blueprints. */
const preferTool = (slug = "tool-engine") =>
  D.setBuilderDefaults({
    engine: (es) => es.find((e) => e.slug === slug && e.origin === "worker")?.slug ?? null,
    blueprint: (eng, bs) => (eng === slug ? bs.find((b) => b.name === PREFERRED_BLUEPRINT)?.slug ?? null : null),
  });

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const state = () => useCellBuilderStore.getState();
/** Poll fast for the test, as the open model does every few seconds. */
const watchFast = () => startAdvertisementWatch(useCellBuilderStore.getState, 5);

afterEach(() => {
  stopAdvertisementWatch();
  D.setBuilderDefaults(null);
  state().close();
});

test("a model opened before the worker advertised gets its engine and blueprints once it does", async () => {
  stub(booting());
  preferTool();
  state().open("m1", "new", 0, { spaces: [] } as never);
  await sleep(20);
  assert.equal(state().selectedEngine, "adapy-default", "nothing better is offered yet");
  assert.equal(state().advertisementRevision, "r-boot");

  workerUp(server);
  watchFast();
  await sleep(80);

  const s = state();
  assert.equal(s.selectedEngine, "tool-engine", "a model on its default follows the shell's, now offered");
  assert.ok(s.engines.some((e) => e.slug === "tool-engine" && e.supports_grouping));
  assert.deepEqual(s.blueprints.map((b) => b.slug), ["frame", "preferred"]);
  assert.equal(s.selectedBlueprint, "preferred");
  assert.equal(s.advertisementRevision, "r-up");
  assert.equal(s.dirty, false, "catching up with the server is not an edit");
});

test("a model naming its engine keeps it, and gets the blueprint its doc names back", async () => {
  stub(booting());
  preferTool("other-engine");
  state().open("m2", "own", 3, { spaces: [], engine: "tool-engine", blueprint_name: "frame" } as never);
  await sleep(20);
  assert.equal(state().selectedBlueprint, "engine-default", "the engine offers nothing else yet");

  workerUp(server, engine("other-engine", "worker"));
  watchFast();
  await sleep(80);

  const s = state();
  assert.equal(s.selectedEngine, "tool-engine", "a named engine is never switched");
  assert.deepEqual(s.blueprints.map((b) => b.slug), ["frame", "preferred"]);
  assert.equal(s.selectedBlueprint, "frame", "the doc's own blueprint, not the stand-in");
});

test("an engine the user picked is not switched to the default the refresh offers", async () => {
  stub(booting());
  preferTool();
  state().open("m3", "picked", 0, { spaces: [] } as never);
  await sleep(20);
  state().setSelectedEngine("adapy-default");

  workerUp(server);
  watchFast();
  await sleep(80);

  assert.equal(state().selectedEngine, "adapy-default");
  assert.ok(state().engines.some((e) => e.slug === "tool-engine"), "the list itself is current");
});

test("nothing is refetched while the revision stands still", async () => {
  stub(booting());
  state().open("m4", "still", 0, { spaces: [] } as never);
  await sleep(20);
  const catalogs = server.calls.catalogs;
  const revisions = server.calls.revision;

  watchFast();
  await sleep(60);

  assert.ok(server.calls.revision > revisions + 2, "it keeps asking");
  assert.equal(server.calls.catalogs, catalogs, "and fetches nothing while the answer is the same");
});

test("a refresh that fails keeps the lists it had and is tried again", async () => {
  stub(booting());
  preferTool();
  state().open("m5", "blip", 0, { spaces: [] } as never);
  await sleep(20);

  workerUp(server);
  server.failEngines = 1;
  watchFast();
  await sleep(80);

  const s = state();
  assert.ok(s.engines.length > 0, "a failed refresh never empties the list");
  assert.equal(s.selectedEngine, "tool-engine", "the next poll got through");
  assert.equal(s.advertisementRevision, "r-up");
});

test("a server that reports no revision is not polled", async () => {
  stub({ ...booting(), revision: null });
  state().open("m6", "older server", 0, { spaces: [] } as never);
  await sleep(20);
  assert.equal(state().engines.length, 1, "the catalogs are still fetched on open");

  watchFast();
  await sleep(60);
  assert.equal(server.calls.revision, 2, "one look on open, one by the watch, then no more");
});

test("closing the model stops the watch", async () => {
  stub(booting());
  state().open("m7", "closing", 0, { spaces: [] } as never);
  await sleep(20);
  watchFast();
  state().close();
  const revisions = server.calls.revision;
  await sleep(40);
  assert.equal(server.calls.revision, revisions);
});
