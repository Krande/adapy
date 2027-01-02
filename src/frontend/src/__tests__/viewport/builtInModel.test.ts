// The model built into the page (`window.B64GLTF`) is loaded into the viewport that is on screen,
// whichever it is, and whether the module that loads it arrives before or after that viewport.
import assert from "node:assert/strict";
import { register } from "node:module";
import { afterEach, mock, test } from "node:test";

import type { AlertOptions } from "@/plugins/dialogs";
import type { ViewportApi } from "@/viewport/api/viewportApi";
import type { NativeModel } from "@/viewport/native/nativeModel";

// The Scene tree is built in a worker, which this realm has none of.
register(
  "data:text/javascript," +
    encodeURIComponent(`
export async function load(url, context, next) {
  if (/model_worker\\/modelStore\\.ts$/.test(url))
    return { format: "module", shortCircuit: true, source: "export const modelStore = { add: async () => {}, remove: async () => {}, buildHierarchy: async () => null };" };
  return next(url, context);
}
`),
);
await import("../fixtures/panelRealm");

const { Scene } = await import("three");
const { BUILT_IN_MODEL } = await import("@/utils/scene/builtInModel");
const { load_base64_model, update_scene_from_message } = await import("@/utils/scene/handlers/update_scene_from_message");
const { SceneOperations } = await import("@/flatbuffers/scene/scene-operations");
const { clearModelJournal, loadedModelJournal } = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const { answerForModel, attachNativeViewport, modelGivenUp, useNativeViewport } = await import("@/viewport/native/nativeModel");
const { loadModel } = await import("@/components/viewer/sceneHelpers/loadModel");
const { setDialogHost } = await import("@/plugins/dialogs");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");
const { getViewerRuntime } = await import("@/state/viewerRuntime");
const { useModelState } = await import("@/state/modelState");
const { isLocalSource, localSourceSize, markLocalSource, noteStoredSource } = await import("@/utils/groups/localSources");

/** One triangle as a GLB. */
function triangle(): Uint8Array {
  const at = new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]);
  const json = JSON.stringify({
    asset: { version: "2.0" },
    scene: 0,
    scenes: [{ nodes: [0] }],
    nodes: [{ mesh: 0, name: "node0" }],
    meshes: [{ primitives: [{ attributes: { POSITION: 0 } }] }],
    accessors: [{ bufferView: 0, componentType: 5126, count: 3, type: "VEC3", min: [0, 0, 0], max: [1, 1, 0] }],
    bufferViews: [{ buffer: 0, byteLength: at.byteLength }],
    buffers: [{ byteLength: at.byteLength }],
  });
  const text = Buffer.from(json.padEnd(Math.ceil(json.length / 4) * 4, " "));
  const chunk = (type: number, body: Uint8Array) => {
    const head = Buffer.alloc(8);
    head.writeUInt32LE(body.length, 0);
    head.writeUInt32LE(type, 4);
    return Buffer.concat([head, body]);
  };
  const chunks = Buffer.concat([chunk(0x4e4f534a, text), chunk(0x004e4942, Buffer.from(at.buffer))]);
  const head = Buffer.alloc(12);
  head.writeUInt32LE(0x46546c67, 0);
  head.writeUInt32LE(2, 4);
  head.writeUInt32LE(12 + chunks.length, 8);
  return new Uint8Array(Buffer.concat([head, chunks]));
}

const GLB = triangle();
const page = globalThis.window as unknown as { B64GLTF?: string };
const leave: (() => void)[] = [];

/** The three.js viewport comes up: its scene, then its place as the one on screen. */
function threeUp() {
  const scene = new Scene();
  getViewerRuntime().scene.current = scene;
  leave.push(setActiveViewport({ kind: "three", clearModels: () => {} } as unknown as ViewportApi), () => {
    getViewerRuntime().scene.current = null;
  });
  return () => {
    let meshes = 0;
    scene.traverse((o) => void (meshes += (o as { isMesh?: boolean }).isMesh ? 1 : 0));
    return meshes;
  };
}

/** The three.js-free viewport comes up; what it is handed, it shows, or answers as `answer` does. */
function nativeUp(answer: (model: NativeModel) => void = (model) => queueMicrotask(() => answerForModel(model))) {
  const shown: Uint8Array[] = [];
  leave.push(
    attachNativeViewport(),
    useNativeViewport.subscribe((s, p) => {
      if (!s.model || s.model === p.model) return;
      shown.push(s.model.bytes);
      answer(s.model);
    }),
    setActiveViewport({ kind: "native", clearModels: () => {} } as unknown as ViewportApi),
  );
  useNativeViewport.setState({ state: "active" });
  return () => shown.filter((b) => Buffer.from(b).equals(GLB)).length;
}

afterEach(() => {
  for (const off of leave.splice(0)) off();
  useNativeViewport.setState({ state: "off", model: null });
  useModelState.getState().clearLoadedSources();
  clearModelJournal();
});

for (const [name, up] of [["three.js", threeUp], ["three.js-free", () => nativeUp()]] as const) {
  for (const first of ["viewport", "module"]) {
    test(`${name} viewport, the ${first} there first: the model is on screen once, and the page lets go of it`, async () => {
      page.B64GLTF = Buffer.from(GLB).toString("base64");
      const made: string[] = [];
      const { createObjectURL, revokeObjectURL } = URL;
      URL.createObjectURL = (blob: Blob) => {
        const url = createObjectURL(blob);
        if (blob.type === "model/gltf-binary") made.push(url);
        return url;
      };
      const revoked: string[] = [];
      URL.revokeObjectURL = (url) => {
        revoked.push(url);
        revokeObjectURL(url);
      };
      try {
        let onScreen: () => number;
        if (first === "viewport") {
          onScreen = up();
          await load_base64_model();
        } else {
          const loading = load_base64_model();
          await new Promise((r) => setTimeout(r, 50));
          assert.deepEqual(made, [], "nothing is loaded while no viewport is there");
          onScreen = up();
          await loading;
        }
        assert.equal(onScreen(), 1);
        assert.equal(made.length, 1, "loaded once");
        assert.ok(revoked.includes(made[0]), "the blob URL is released");
        assert.equal(page.B64GLTF, undefined, "and the base64 text");
        assert.deepEqual([...useModelState.getState().loadedSourceNames], [BUILT_IN_MODEL]);
        assert.ok(isLocalSource(BUILT_IN_MODEL), "it has no source in storage");
        // What a change of viewport, and the fallback, load again: no URL that is gone by then.
        const [entry, ...others] = loadedModelJournal().entries;
        assert.equal(others.length, 0);
        assert.ok(entry.bytes.from === "bytes" && Buffer.from(entry.bytes.bytes).equals(GLB));
        await load_base64_model();
        assert.equal(made.length, 1, "asked again, there is nothing left to load");
      } finally {
        URL.createObjectURL = createObjectURL;
        URL.revokeObjectURL = revokeObjectURL;
      }
    });
  }
}

for (const placed of ["REPLACE", "ADD"] as const) {
  const send = () => {
    const currentFile = () => ({ filedataArray: () => GLB, compressed: () => false, name: () => "sent.glb" });
    return update_scene_from_message({ package_: () => null, scene: () => ({ operation: () => SceneOperations[placed], currentFile }) } as never);
  };
  test(`a model the server sends (${placed}) is its file once it is in, also where one of its name was opened from disk before`, async () => {
    let marked: boolean | null = null;
    nativeUp((model) => {
      marked = isLocalSource("sent.glb");
      queueMicrotask(() => answerForModel(model));
    });
    markLocalSource("sent.glb", 7);
    await send();
    assert.deepEqual([...useModelState.getState().loadedSourceNames], ["sent.glb"]);
    assert.deepEqual([marked, isLocalSource("sent.glb")], [true, false]);
  });

  test(`a model the server sends (${placed}) that cannot be shown leaves the mark of a file from disk`, async () => {
    nativeUp((model) => queueMicrotask(() => answerForModel(model, new Error("unreadable"))));
    markLocalSource("sent.glb", 7);
    await assert.rejects(send(), /unreadable/);
    assert.equal(localSourceSize("sent.glb"), 7);
    noteStoredSource("sent.glb");
  });
}

/** What the user is told while the page's model, `base64`, is loaded. */
async function toldWhileLoading(base64: string): Promise<AlertOptions[]> {
  const told: AlertOptions[] = [];
  leave.push(setDialogHost({ alert: async (options) => void told.push(options) }));
  page.B64GLTF = base64;
  await load_base64_model();
  return told;
}

const TITLE = "Could not show the model built into this page";

test("a model the viewport cannot show: the user is told what, and the error", async () => {
  nativeUp((model) => queueMicrotask(() => answerForModel(model, new Error("The renderer could not read this file."))));
  const told = await toldWhileLoading(Buffer.from(GLB).toString("base64"));
  assert.deepEqual(told, [{ title: TITLE, body: "The renderer could not read this file.", tone: "danger" }]);
  assert.equal(useModelState.getState().loadedSourceNames.size, 0);
});

for (const [what, base64] of [["no glTF", Buffer.from("not a model").toString("base64")], ["no base64", "%%%"]]) {
  test(`three.js viewport, ${what} in the page: the user is told`, async () => {
    threeUp();
    const told = await toldWhileLoading(base64);
    assert.deepEqual(told.map((t) => t.title), [TITLE]);
    assert.ok(String(told[0].body).length > 10, `the error in words, got: ${told[0].body}`);
  });
}

test("a model that takes minutes to build is not given up on, and the next load waits for it", async () => {
  const handed: NativeModel[] = [];
  nativeUp((model) => void handed.push(model));
  // (setImmediate is not faked: the loads' own steps go on)
  const steps = async () => {
    for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
  };
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    const loading = toldWhileLoading(Buffer.from(GLB).toString("base64"));
    await steps();
    const next = loadModel({ sourceName: "next.glb", bytes: { from: "url", url: URL.createObjectURL(new Blob([GLB as BlobPart])) }, placement: "replaceSource" });
    for (let i = 0; i < 4; i++) {
      await steps();
      mock.timers.tick(30_000);
    }
    await steps();
    assert.deepEqual(handed.map((m) => m.sourceName), [BUILT_IN_MODEL], "the next load has not started");
    answerForModel(handed[0]);
    assert.deepEqual(await loading, [], "nothing to tell");
    await steps();
    answerForModel(handed[1]);
    await next;
    assert.deepEqual([...useModelState.getState().loadedSourceNames], [BUILT_IN_MODEL, "next.glb"]);
  } finally {
    mock.timers.reset();
  }
});

test("a model replaced by the user while it is being built: only the new one is there, and nothing is told", async () => {
  const handed: NativeModel[] = [];
  nativeUp((model) => void handed.push(model));
  const steps = async () => {
    for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
  };
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    const loading = toldWhileLoading(Buffer.from(GLB).toString("base64"));
    await steps();
    const next = loadModel({ sourceName: "next.glb", bytes: { from: "url", url: URL.createObjectURL(new Blob([GLB as BlobPart])) }, placement: "replace" });
    await steps();
    mock.timers.tick(30_000);
    assert.deepEqual(await loading, [], "no failure is told");
    assert.ok(modelGivenUp(handed[0]), "the viewport is not to show it any more");
    answerForModel(handed[0]);
    await steps();
    answerForModel(handed[1]);
    await next;
    assert.deepEqual(handed.map((m) => m.sourceName), [BUILT_IN_MODEL, "next.glb"]);
    assert.deepEqual([...useModelState.getState().loadedSourceNames], ["next.glb"]);
    assert.deepEqual(loadedModelJournal().entries.map((e) => e.sourceName), ["next.glb"]);
  } finally {
    mock.timers.reset();
  }
});
