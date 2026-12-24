// The builder toolbar's "Show" toggles: every kind the builder has, whether or not the model has any
// of it, following the ref providers as they come and go.

import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "three";

import type { BuilderRefProvider } from "@/plugins/builderRefs";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { useKindVisibilityStore } = await import("@/state/kindVisibilityStore");
const { registerBuilderRefs, releaseBuilderRefs } = await import("@/plugins/builderRefs");
const { registeredVisibilityKinds } = await import("@/state/cellbuilder/refsSlice");
const { applyCellVisibility } = await import("@/components/viewer/cellbuilder/meshRebuild");
const { BuilderShowTools } = await import("@/layout/ModeToolbars");

const buttons = () => dom.miniDocument.querySelectorAll("[data-show-kind]");
const shown = () => buttons().map((b) => b.textContent);
const provider = (owner: string, key: string, label: string): BuilderRefProvider => ({ owner, visibilityKind: { key, label }, project: () => [] });

async function mounted(run: () => Promise<void>) {
  useCellBuilderStore.setState({ cells: {}, docExtras: {} } as never);
  const root = createRoot(dom.container() as unknown as Element);
  await act(async () => root.render(React.createElement(BuilderShowTools)));
  try {
    await run();
  } finally {
    await act(async () => root.unmount());
  }
}

test("an empty model has the three built-in toggles", async () => {
  await mounted(async () => assert.deepEqual(shown(), ["Spaces", "Equipment", "Openings"]));
});

test("a provider without rows has its toggle from when it registers until it unregisters", async () => {
  await mounted(async () => {
    let off = () => {};
    await act(async () => void (off = registerBuilderRefs(provider("one", "rows", "Rows"))));
    assert.deepEqual(shown(), ["Spaces", "Equipment", "Openings", "Rows"]);
    await act(async () => void registerBuilderRefs(provider("two", "rows", "Rows")));
    assert.equal(shown().length, 4, "a key two providers share is one toggle");
    await act(async () => off());
    assert.equal(shown().length, 4, "the other still has it");
    await act(async () => releaseBuilderRefs("two"));
    assert.deepEqual(shown(), ["Spaces", "Equipment", "Openings"]);
  });
});

test("a provider registered again under another label changes its toggle", async () => {
  await mounted(async () => {
    await act(async () => void registerBuilderRefs(provider("one", "rows", "Rows")));
    await act(async () => void registerBuilderRefs(provider("one", "rows", "Lines")));
    assert.equal(shown().at(-1), "Lines");
    await act(async () => releaseBuilderRefs("one"));
  });
});

test("the registered kinds are the same array while none changes", () => {
  const off = registerBuilderRefs(provider("one", "rows", "Rows"));
  const kinds = registeredVisibilityKinds();
  const other = registerBuilderRefs({ owner: "plain", project: () => [] });
  assert.equal(registeredVisibilityKinds(), kinds, "a provider with no kind of its own adds none");
  off();
  other();
  assert.deepEqual(registeredVisibilityKinds(), []);
});

test("a kind switched off while the model has none of it: what is added is hidden, and the toggle says so", async () => {
  await mounted(async () => {
    try {
      await act(async () => useKindVisibilityStore.getState().setKindVisible("equipment", false));
      const pump = { id: "pump", name: "pump", kind: "equipment", origin: [0, 0, 0], size: [1, 1, 1], params: {} };
      await act(async () => useCellBuilderStore.setState({ cells: { pump }, cellsVisible: true } as never));
      const mesh = new THREE.Mesh();
      applyCellVisibility({ meshById: new Map([["pump", mesh]]), cadPreviewShown: new Set() } as never);
      assert.equal(mesh.visible, false);
      const toggle = buttons().find((b) => b.getAttribute("data-show-kind") === "equipment")!;
      assert.equal(toggle.getAttribute("aria-pressed"), "false");
    } finally {
      useKindVisibilityStore.getState().setKindVisible("equipment", true);
    }
  });
});
