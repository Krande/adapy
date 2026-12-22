// The "Colour by" toolbar must redraw when a design (CAD/procedural) model's own metadata
// lands, not just when an FEA session starts or a registered plugin source changes. Mounted for
// real with react-dom/client over a minimal DOM (fixtures/miniDom) -- a plain call to
// `colorBySources()` (as labelsColorBy.test.tsx's static-markup tests use) only proves the
// function returns the right answer when called; it says nothing about whether the already-
// mounted toolbar is ever told to call it again.
//
// Reproduces the builder-compile gap: Topology Output's own toolbar is already on screen before
// a procedural model compiles (unlike the Excel/startup-model route, which mounts the toolbar
// AFTER the model and its lineage are already loaded), so a load reaching `useLineageStore`
// after mount must itself trigger the redraw.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const C = await import("@/layout/commands");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const { ColorByToolbar } = await import("@/layout/ModeToolbars");
const { useLineageStore } = await import("@/state/lineageStore");
const { loadedSourceGroups } = await import("@/state/modelState");
const { useFeaAnimationStore } = await import("@/state/feaAnimationStore");

const flush = () =>
  act(async () => {
    for (let i = 0; i < 5; i++) await new Promise((r) => setTimeout(r, 0));
  });

// `[aria-label="Colour by"]` matches both the toolbar's own group `<div>` and the `<select>`
// inside it; the group has no OPTION children at all, so pick the SELECT specifically.
const select = () => dom.miniDocument.querySelectorAll('[aria-label="Colour by"]').find((el) => el.tagName === "SELECT");
const optionLabels = () => {
  const el = select();
  assert.ok(el, "the <select> is in the tree");
  return el.options.map((o) => o.textContent);
};

test("Colour by redraws once a design model's own metadata registers after the toolbar is already mounted", async () => {
  C.resetCommands();
  registerCoreCommands();
  useLineageStore.getState().clear();
  loadedSourceGroups.clear();
  const root = createRoot(dom.container() as unknown as Element);
  try {
    await act(async () => root.render(React.createElement(ColorByToolbar)));
    await flush();
    assert.deepEqual(optionLabels(), ["Nothing to colour by"], "nothing loaded yet");

    // A procedural compile's GLB lands and registers its design metadata -- what
    // `registerLineageFromExtension` does once `setupModelLoaderAsync` stashes `__adaExt`/
    // `__adaGltf` on the loaded group (modelState.ts's `registerLoadedSource`). No FEA session
    // is involved, so the toolbar's own `useFeaAnimationStore` subscription never fires for this.
    await act(async () =>
      useLineageStore.getState().register({
        kind: "cad",
        fileName: "procedural:Colour by demo",
        assemblyGuid: "a1",
        root: null,
        objectGuids: { Beam_01: "g1" },
        objectMetadata: {
          Beam_01: { type: "Beam", section: { name: "HP140x8" }, material: { name: "S355" } },
        },
      }),
    );
    await flush();
    assert.deepEqual(
      optionLabels(),
      ["None", "Material", "Section"],
      "redrawn with the compiled model's own design properties, with no FEA session and no other re-render trigger",
    );
  } finally {
    await act(async () => root.unmount());
    useLineageStore.getState().clear();
    loadedSourceGroups.clear();
    C.resetCommands();
  }
});

test("Colour by redraws when only the manifest changes, with no result open", async () => {
  C.resetCommands();
  registerCoreCommands();
  useLineageStore.getState().clear();
  loadedSourceGroups.clear();
  useFeaAnimationStore.getState().reset();
  const manifest = (name: string) => ({ fields: [{ name_canonical: name, category: "property" }] }) as never;
  const root = createRoot(dom.container() as unknown as Element);
  try {
    useFeaAnimationStore.getState().setManifest(manifest("props.material"));
    await act(async () => root.render(React.createElement(ColorByToolbar)));
    await flush();
    assert.deepEqual(optionLabels(), ["None", "props.material"]);

    await act(async () => useFeaAnimationStore.getState().setManifest(manifest("props.section")));
    await flush();
    assert.deepEqual(optionLabels(), ["None", "props.section"], "as many fields, but other ones");
  } finally {
    await act(async () => root.unmount());
    useFeaAnimationStore.getState().reset();
    C.resetCommands();
  }
});
