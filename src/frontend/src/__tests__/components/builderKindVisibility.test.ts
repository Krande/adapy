// Topology Input's per-kind "Show" toggles over CELLS (applyCellVisibility, meshRebuild.ts) --
// the cell analogue of builderHiddenRefs.test.ts's own ref-side coverage. Independent of
// hiddenCellIds: a kind toggle never files a hide, and Hide/Unhide all never touch it.

import assert from "node:assert/strict";
import {test} from "node:test";
import * as THREE from "three";

await import("../fixtures/panelRealm");

const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
const {useKindVisibilityStore} = await import("@/state/kindVisibilityStore");
const {applyCellVisibility} = await import("@/components/viewer/cellbuilder/meshRebuild");

const st = () => useCellBuilderStore.getState();

/** The one field applyCellVisibility reads off a scene context: `meshById`, a cell's mesh by id. */
function ctxWith(meshById: Map<string, THREE.Mesh>) {
    return {meshById, cadPreviewShown: new Set<string>()} as unknown as Parameters<typeof applyCellVisibility>[0];
}

function withCells(run: (ctx: ReturnType<typeof ctxWith>) => void): void {
    st().open("m", "Model", 1, {schema_version: "1.1", grid: {}, blueprint: {}, spaces: [], equipments: []} as never);
    useCellBuilderStore.setState({
        cells: {
            space1: {id: "space1", name: "space1", kind: "cell", origin: [0, 0, 0], size: [1, 1, 1], params: {}},
            pump1: {id: "pump1", name: "pump1", kind: "equipment", origin: [0, 0, 0], size: [1, 1, 1], params: {}},
        },
    } as never);
    const meshById = new Map<string, THREE.Mesh>([
        ["space1", new THREE.Mesh()],
        ["pump1", new THREE.Mesh()],
    ]);
    try {
        run(ctxWith(meshById));
    } finally {
        st().close();
        useKindVisibilityStore.getState().setKindVisible("equipment", true);
        useKindVisibilityStore.getState().setKindVisible("cell", true);
    }
}

test("a cell whose own kind toggle is off is invisible, a different kind's cell is unaffected", () => {
    withCells((ctx) => {
        applyCellVisibility(ctx);
        assert.equal(ctx.meshById.get("space1")?.visible, true);
        assert.equal(ctx.meshById.get("pump1")?.visible, true);

        useKindVisibilityStore.getState().setKindVisible("equipment", false);
        applyCellVisibility(ctx);
        assert.equal(ctx.meshById.get("pump1")?.visible, false, "equipment's own toggle");
        assert.equal(ctx.meshById.get("space1")?.visible, true, "a space ('cell' kind) is a different toggle");
    });
});

test("a kind toggle never files a hide, and Hide/Unhide all never touch a kind toggle", () => {
    withCells((ctx) => {
        useKindVisibilityStore.getState().setKindVisible("equipment", false);
        assert.deepEqual(st().hiddenCellIds, [], "the kind toggle alone never hides anything in the undo-tracked sense");

        st().hideCells(["space1"]);
        st().unhideAllCells();
        assert.equal(st().hiddenCellIds.length, 0, "Unhide all clears the hidden set");
        assert.equal(useKindVisibilityStore.getState().kindVisibility.equipment, false, "...but never the kind toggle");
        applyCellVisibility(ctx);
        assert.equal(ctx.meshById.get("pump1")?.visible, false, "still off: the kind toggle, not the hidden set, is what is keeping it invisible");
        assert.equal(ctx.meshById.get("space1")?.visible, true, "unhidden, and its own kind is on");
    });
});
