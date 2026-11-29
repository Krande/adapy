// A ref (a plugin's load/modification/support box) whose structure or space is left out of the
// build (a group's `include: false`; a space's own INCLUDE false) must dim/hide with it -- not
// just when the ref's OWN `include` is false. Before this, `refsOverlay.ts` read only
// `ref.include` (utils/cellbuilder/refInclude.ts), so a structure row unticked in the Model panel
// left its loads/supports drawn at full strength in the 3D view; a space's own INCLUDE flag and
// the generic `setIncludeParents` seam (a plugin's own exclusion rule) are the same gap, one
// level down / one level removed. This covers the scene-level effect; `refInclude.test.ts` covers
// `refIncludeState` itself, pure.

import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "three";

import type { ProceduralDoc } from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { registerBuilderRefs } = await import("@/plugins/builderRefs");
const { rebuildRefs } = await import("@/components/viewer/cellbuilder/refsOverlay");
const { setIncludeParents } = await import("@/utils/cellbuilder/refInclude");
type Vec3 = [number, number, number];

const st = () => useCellBuilderStore.getState();
const REF = "structure-include-test:r";
const START = { origin: [0, 0, 0] as Vec3, size: [2, 1, 1] as Vec3 };

const doc = {
  schema_version: "1.1",
  grid: {},
  blueprint: {},
  groups: [{ name: "A", blueprint: "steel_stru" }],
  spaces: [{ NAME: "S1", STRUCTURE_NAME: "A", X: 0, Y: 0, Z: 0, DX: 1, DY: 1, DZ: 1 }],
  equipments: [],
  boxes: [{ ...START }],
} as unknown as ProceduralDoc;

function makeCtx() {
  return {
    refsGroup: new THREE.Group(),
    refMeshById: new Map(),
    cellsGroup: new THREE.Group(),
  } as unknown as Parameters<typeof rebuildRefs>[0];
}

/** Opens `doc`, registers one ref naming structure "A", and runs `run(ctx, setGroupIncluded)`. */
function withRefOnStructureA(run: (ctx: ReturnType<typeof makeCtx>) => void): void {
  st().open("m", "Model", 1, doc);
  const off = registerBuilderRefs({
    owner: "structure-include-test",
    project: (extras) =>
      ((extras.boxes as { origin: Vec3; size: Vec3 }[] | undefined) ?? []).map((b) => ({
        key: "r",
        name: "r",
        kindLabel: "Box",
        origin: b.origin,
        size: b.size,
        structure: "A",
        edit: { move: true, resize: true },
      })),
  });
  const ctx = makeCtx();
  try {
    run(ctx);
  } finally {
    off();
    st().close();
  }
}

/** Opens `doc`, registers one ref naming SPACE "S1" (no structure of its own), and runs `run`. */
function withRefOnSpaceS1(run: (ctx: ReturnType<typeof makeCtx>) => void): void {
  st().open("m", "Model", 1, doc);
  const off = registerBuilderRefs({
    owner: "space-include-test",
    project: (extras) =>
      ((extras.boxes as { origin: Vec3; size: Vec3 }[] | undefined) ?? []).map((b) => ({
        key: "r",
        name: "r",
        kindLabel: "Box",
        origin: b.origin,
        size: b.size,
        space: "S1",
        edit: { move: true, resize: true },
      })),
  });
  const ctx = makeCtx();
  try {
    run(ctx);
  } finally {
    off();
    st().close();
  }
}

test("a ref on an INCLUDED structure draws undimmed", () => {
  withRefOnStructureA((ctx) => {
    rebuildRefs(ctx);
    const mesh = ctx.refMeshById.get(REF);
    assert.ok(mesh, "the ref's mesh was built");
    assert.equal((mesh!.userData.__includeLook as { dimmed: boolean }).dimmed, false);
  });
});

test("a ref on an EXCLUDED structure draws dimmed, like a cell of that structure", () => {
  withRefOnStructureA((ctx) => {
    // Exclude structure "A" (the Model panel's structure-row checkbox).
    st().setGroupIncluded("A", false);
    rebuildRefs(ctx);
    const mesh = ctx.refMeshById.get(REF);
    assert.ok(mesh, "the ref's mesh is still built (own include is still true)");
    assert.equal((mesh!.userData.__includeLook as { dimmed: boolean }).dimmed, true);
  });
});

test("re-including the structure undims the ref again on the next rebuild", () => {
  withRefOnStructureA((ctx) => {
    st().setGroupIncluded("A", false);
    rebuildRefs(ctx);
    assert.equal((ctx.refMeshById.get(REF)!.userData.__includeLook as { dimmed: boolean }).dimmed, true);

    st().setGroupIncluded("A", true);
    rebuildRefs(ctx);
    assert.equal((ctx.refMeshById.get(REF)!.userData.__includeLook as { dimmed: boolean }).dimmed, false);
  });
});

const REF2 = "space-include-test:r";

test("a ref on a SPACE whose own INCLUDE is false draws dimmed -- the space's checkbox did not touch the ref's own flag", () => {
  withRefOnSpaceS1((ctx) => {
    const s1 = Object.values(st().cells).find((c) => c.name === "S1")!;
    // The space checkbox (ComponentList's GroupRow): the space's own id only.
    st().setCellsIncluded([s1.id], false);
    rebuildRefs(ctx);
    const mesh = ctx.refMeshById.get(REF2);
    assert.ok(mesh, "the ref's mesh is still built (own include is still true)");
    assert.equal((mesh!.userData.__includeLook as { dimmed: boolean }).dimmed, true);
    assert.equal(st().refs[REF2]!.include, true, "the ref's own flag is untouched by the space checkbox");

    st().setCellsIncluded([s1.id], true);
    rebuildRefs(ctx);
    assert.equal((ctx.refMeshById.get(REF2)!.userData.__includeLook as { dimmed: boolean }).dimmed, false);
  });
});

test('setIncludeParents -- a plugin\'s rule core does not understand draws the ref dimmed as "excluded-by-parent"', () => {
  withRefOnStructureA((ctx) => {
    // The smallest feature-detectable seam for this (a condition sheet, say): core asks the
    // registered rule, by the ref's id, whether some parent it does not know the shape of
    // leaves it out -- it never reads or stores a condition itself.
    setIncludeParents((ref) => ref.id === REF);
    try {
      rebuildRefs(ctx);
      const mesh = ctx.refMeshById.get(REF);
      assert.ok(mesh, "the ref's mesh is still built (own include, its structure, are both fine)");
      assert.equal((mesh!.userData.__includeLook as { dimmed: boolean }).dimmed, true);
      assert.equal(st().refs[REF]!.include, true, "the ref's own flag is untouched by the plugin's rule");
    } finally {
      setIncludeParents(null);
    }
    // Cleared: the same ref rebuilds undimmed again.
    rebuildRefs(ctx);
    assert.equal((ctx.refMeshById.get(REF)!.userData.__includeLook as { dimmed: boolean }).dimmed, false);
  });
});
