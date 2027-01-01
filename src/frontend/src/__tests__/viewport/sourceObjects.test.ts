// The objects of one loaded model (`ViewportApi.sourceObjects`), asked of both viewports: the same names,
// boxes and triangles, in the scene's coordinates where the model was placed.
import assert from "node:assert/strict";
import {test} from "node:test";

const storage = {getItem: () => null, setItem: () => {}, removeItem: () => {}};
const globals = globalThis as unknown as Record<string, unknown>;
globals.sessionStorage = storage;
globals.localStorage = storage;

const {boxObject, showModel, MODEL_KEY} = await import("../fixtures/objectModel");
const {useLineageStore} = await import("@/state/lineageStore");
const {massTakeoffNow} = await import("@/state/massStore");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {CustomBatchedMesh} = await import("@/utils/mesh_select/CustomBatchedMesh");
const {loadedSourceGroups} = await import("@/state/modelState");
const {useSelectedObjectStore} = await import("@/state/useSelectedObjectStore");

const FAR: [number, number, number] = [400000, 6500000, 100];
const at = (x: number, y: number, z: number): [number, number, number] => [FAR[0] + x, FAR[1] + y, FAR[2] + z];
const OBJECTS = [boxObject("5", "column", at(0, 0, 0), at(0.25, 0.25, 6)), boxObject("6", "plate", at(2, 0, 3), at(6, 2, 3.5)), boxObject("7", "", at(9, 9, 9), at(10, 10, 10))];
const OFFSET: [number, number, number] = [-400005, -6500001, -100];
const near = (got: ArrayLike<number>, want: readonly number[]) => want.forEach((v, k) => assert.ok(Math.abs(got[k] - v) < 1e-5, `${Array.from(got)} is not ${want}`));

for (const kind of ["three", "native"] as const) {
    test(`${kind}: a model's objects by name, with their boxes and triangles where the scene has them`, () => {
        const {viewport, shift} = showModel(kind, "model.glb", OBJECTS, OFFSET, FAR);
        assert.equal(viewport.sourceObjects!("other.glb"), null);
        for (const moved of [[0, 0, 0], [30, 0, 0]] as const) {
            shift([...moved]); // drawn beside its place, it answers as placed
            const objects = viewport.sourceObjects!("model.glb")!;
            assert.equal(objects.model, MODEL_KEY);
            const seen = new Map<string, [string, number[]]>();
            objects.forEach((id, name, box) => seen.set(id, [name, Array.from(box)]));
            assert.deepEqual([...seen].map(([id, [name]]) => [id, name]).sort(), [["5", "column"], ["6", "plate"], ["7", "7"]]);
            near(seen.get("5")![1], [-5, -1, 0, -4.75, -0.75, 6]);
            near(seen.get("6")![1], [-3, -1, 3, 1, 1, 3.5]);
            assert.deepEqual([objects.nameOf("6"), objects.nameOf("7"), objects.nameOf("99")], ["plate", null, null]);

            const mesh = objects.triangles("6")!;
            assert.equal(mesh.indices.length, 36);
            const box = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
            for (let i = 0; i < mesh.indices.length; i++) for (let k = 0; k < 3; k++) {
                const v = mesh.positions[mesh.indices[i] * 3 + k];
                box[k] = Math.min(box[k], v);
                box[k + 3] = Math.max(box[k + 3], v);
            }
            near(box, [-3, -1, 3, 1, 1, 3.5]);
            assert.equal(objects.triangles("99"), null);
        }
    });

    test(`${kind}: a selection scopes the mass overview by the names of what is selected`, () => {
        const {viewport} = showModel(kind, "model.glb", OBJECTS, OFFSET, FAR);
        const metadataByName = new Map([["column", {type: "Beam", mass: 300, cog: at(0, 0, 3)}], ["plate", {type: "Plate", mass: 70, cog: at(4, 1, 3)}]]);
        useLineageStore.setState({entries: new Map([["g", {assemblyGuid: "g", cad: {fileName: "model.glb", metadataByName}, fea: []}]])} as never);
        const withdraw = setActiveViewport(viewport);
        try {
            assert.equal(massTakeoffNow().totalMass, 370);
            if (kind === "native") viewport.setSelection([{model: MODEL_KEY, id: "6"}]);
            else {
                loadedSourceGroups.get("model.glb")!.traverse((o) => {
                    if (o instanceof CustomBatchedMesh) useSelectedObjectStore.setState({selectedObjects: new Map([[o, new Set(["6"])]])});
                });
            }
            const t = massTakeoffNow();
            assert.deepEqual([t.totalMass, t.scoped], [70, true]);
        } finally {
            withdraw();
            useSelectedObjectStore.setState({selectedObjects: new Map()});
            useLineageStore.setState({entries: new Map()} as never);
        }
    });
}
