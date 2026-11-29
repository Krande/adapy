// The Mirror panel's live 3D preview (mirrorPreviewOverlay.ts): the plane plus a ghost per item
// the open draft would create, built from the SAME pure data (./mirrorPreview.ts) the panel's own
// numeric readout uses, so a ghost can never show somewhere Apply itself would not put the copy.
// Modelled on cogOverlay.test.ts.

import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "three";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { rebuildMirrorPreview, clearMirrorPreview } = await import("@/components/viewer/cellbuilder/mirrorPreviewOverlay");
import type { CellBuilderScene } from "@/components/viewer/cellbuilder/sceneContext";

const st = () => useCellBuilderStore.getState();

function makeCtx(): CellBuilderScene {
  return { mirrorPreviewGroup: new THREE.Group() } as unknown as CellBuilderScene;
}

function model() {
  useCellBuilderStore.setState({
    active: { modelId: "m", name: "demo/demo", revision: 1 },
    cells: {
      room: { id: "room", name: "Room", kind: "cell", group: "Hull", origin: [0, 0, 0], size: [4, 4, 3] },
      pump: { id: "pump", name: "Pump", kind: "equipment", origin: [1, 1, 0], size: [1, 1, 1], rotation: [0, 0, 0], params: {} },
    },
    groups: [{ name: "Hull", blueprint: "bp" }],
    loftMembers: [],
    activeGroup: null,
    selection: null,
    selectedCellIds: [],
    selectedRefIds: [],
    placingCopyIds: null,
    mirrorDraft: null,
    gridStep: 1,
  } as never);
  const s = useCellBuilderStore.getState();
  s.insertOpeningOnFace("room", 0, "door"); // +X wall
  s.insertOpeningOnFace("room", 1, "door"); // -X wall
}

/** Every mesh drawn into the preview group, across its per-structure frames. */
function drawn(ctx: CellBuilderScene): THREE.Mesh[] {
  return ctx.mirrorPreviewGroup.children.flatMap((frame) => frame.children) as THREE.Mesh[];
}

test("the panel closed: nothing is drawn", () => {
  model();
  st().selectItems(["room"], "only");
  const ctx = makeCtx();
  rebuildMirrorPreview(ctx);
  assert.equal(drawn(ctx).length, 0);
});

test("open, with a custom plane: the plane plus a ghost per targeted item (the space, its equipment and both openings), each exactly where Apply would place it", () => {
  model();
  const pumpBefore = { ...st().cells.pump };
  st().selectItems(["room"], "only"); // the space alone -- riders are not independently selected
  st().openMirror();
  st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 }); // plane at X = 10

  const ctx = makeCtx();
  rebuildMirrorPreview(ctx);
  const meshes = drawn(ctx);
  // 1 plane + 4 ghosts (the space, its equipment, both of its openings).
  assert.equal(meshes.length, 5, "plane + 4 ghosts");

  // The ghosts are BoxGeometry; the plane a plain BufferGeometry quad -- distinguish by that.
  const ghosts = meshes.filter((m) => m.geometry.type === "BoxGeometry") as THREE.Mesh<THREE.BoxGeometry>[];
  const plane = meshes.find((m) => m.geometry.type !== "BoxGeometry")!;
  assert.equal(ghosts.length, 4);
  assert.ok(plane, "the mirror plane is drawn");

  // The space's own ghost: far face (x=4) reflects to 2*10-4=16, so its new origin is
  // 2*10-(0+4)=16, and the box mesh is centred (origin + size/2).
  const roomGhost = ghosts.find((m) => Math.abs(m.geometry.parameters.width - 4) < 1e-9 && Math.abs(m.geometry.parameters.depth - 3) < 1e-9)!;
  assert.ok(roomGhost, "the mirrored space's own ghost box");
  assert.ok(Math.abs(roomGhost.position.x - 18) < 1e-9, String(roomGhost.position.x)); // 16 + 4/2
  assert.ok(Math.abs(roomGhost.position.y - 2) < 1e-9);
  assert.ok(Math.abs(roomGhost.position.z - 1.5) < 1e-9);

  // The equipment's own ghost mirrors the same way.
  const pumpX = 2 * 10 - (pumpBefore.origin[0] + pumpBefore.size[0]);
  const pumpGhost = ghosts.find(
    (m) => Math.abs(m.geometry.parameters.width - 1) < 1e-9 && Math.abs(m.geometry.parameters.height - 1) < 1e-9 && Math.abs(m.geometry.parameters.depth - 1) < 1e-9,
  )!;
  assert.ok(pumpGhost, "the mirrored equipment's own ghost box");
  assert.ok(Math.abs(pumpGhost.position.x - (pumpX + 0.5)) < 1e-9, String(pumpGhost.position.x));

  // The plane sits at X = 10 (the custom offset), spanning the selection's own Y/Z bounds plus a margin.
  const pos = plane.geometry.getAttribute("position");
  for (let i = 0; i < pos.count; i++) assert.ok(Math.abs(pos.getX(i) - 10) < 1e-9, "every plane corner is at the mirror's X");
});

test("cancelling the panel disposes the preview (geometry/material freed, nothing left drawn)", () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 });
  const ctx = makeCtx();
  rebuildMirrorPreview(ctx);
  const before = drawn(ctx);
  assert.ok(before.length > 0);
  let disposed = 0;
  for (const m of before) m.geometry.addEventListener("dispose", () => void disposed++);

  st().cancelMirror();
  rebuildMirrorPreview(ctx); // the store subscription's own refresh, reproduced directly here

  assert.equal(drawn(ctx).length, 0, "nothing left drawn");
  assert.equal(disposed, before.length, "every previous mesh's geometry was disposed, not just dropped");
});

test("applying the mirror disposes the preview the same way", () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 });
  const ctx = makeCtx();
  rebuildMirrorPreview(ctx);
  const before = drawn(ctx);
  assert.ok(before.length > 0);

  st().applyMirror();
  rebuildMirrorPreview(ctx);

  assert.equal(drawn(ctx).length, 0);
});

test("clearMirrorPreview on its own drops and disposes whatever is drawn", () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  st().setMirrorDraft({ axis: 1, planeMode: "centre", offset: 0 });
  const ctx = makeCtx();
  rebuildMirrorPreview(ctx);
  assert.ok(drawn(ctx).length > 0);
  clearMirrorPreview(ctx);
  assert.equal(drawn(ctx).length, 0);
  assert.equal(ctx.mirrorPreviewGroup.children.length, 0, "the per-structure frame itself is dropped too");
});

test("nothing targeted (no selection when the panel somehow has no draft): nothing drawn, no throw", () => {
  model();
  st().setSelection(null);
  const ctx = makeCtx();
  rebuildMirrorPreview(ctx); // mirrorDraft is null -- the common case of a closed panel
  assert.equal(drawn(ctx).length, 0);
});
