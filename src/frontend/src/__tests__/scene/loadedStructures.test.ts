// The structures on screen as plain data (utils/scene/loadedStructures.ts), whichever viewport shows them.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

import {useSceneFrameStore} from "@/state/sceneFrameStore";
import {useTreeViewStore} from "@/state/treeViewStore";
import {listLoadedStructures, structureGeometry, subscribeLoadedStructures} from "@/utils/scene/loadedStructures";
import {setActiveViewport, type ViewportApi} from "@/viewport/api/viewportApi";

const leaf = (id: string, name: string) => ({id: `k/${id}`, name, children: [], rangeId: id, node_name: "node0", model_key: "k"});
const row = (id: string, name: string, children: unknown[], more = {}) => ({id, name, children, ...more});
const model = (source: string, ...structures: unknown[]) => row(source, source, structures, {source_name: source});
const A = row("1", "A", [row("2", "deck", [leaf("7", "a1"), leaf("8", "a2")])]);
const B = row("3", "B", [leaf("9", "b1")]);
const show = (tree: unknown) => useTreeViewStore.setState({treeData: tree as never});

/** A viewport on which each object is one triangle that starts at x = its id. */
function viewport(hidden: string[] = []): ViewportApi {
    return {
        objectVisibility: () => (_model: string, id: string) => (hidden.includes(id) ? "hidden" : "shown"),
        objectTriangles: ({id}: {id: string}) => ({
            positions: Float32Array.from([Number(id), 0, 0, 1, 0, 0, 0, 1, 0]),
            indices: Uint32Array.from([0, 1, 2]),
        }),
    } as unknown as ViewportApi;
}

let withdraw = () => {};
beforeEach(() => show(model("m.glb", A, B)));
afterEach(() => {
    withdraw();
    withdraw = () => {};
    show(null);
    useSceneFrameStore.setState({offset: null});
});

test("each structure with the ids of every object in it, of every loaded model", () => {
    const sorted = () => listLoadedStructures().map((s) => [s.model, s.name, s.ids.sort()]);
    assert.deepEqual(sorted(), [["m.glb", "A", ["7", "8"]], ["m.glb", "B", ["9"]]]);
    show(row("__roots__", "", [model("m.glb", A), model("n.glb", B)]));
    assert.deepEqual(sorted(), [["m.glb", "A", ["7", "8"]], ["n.glb", "B", ["9"]]]);
    show(null);
    assert.deepEqual(sorted(), []);
});

test("told of a load, and not after unsubscribing", () => {
    let told = 0;
    const off = subscribeLoadedStructures(() => told++);
    show(model("m.glb", A));
    off();
    show(null);
    assert.equal(told, 1);
});

test("the parts of each structure in the tree's order, without what is hidden", () => {
    withdraw = setActiveViewport(viewport(["8"]));
    useSceneFrameStore.setState({offset: [10, 0, 0]});
    const shown = structureGeometry("m.glb")!;
    assert.deepEqual(shown.offset, [10, 0, 0]);
    assert.deepEqual(shown.structures.map((s) => [s.name, s.parts.map((p) => [p.name, p.positions[0]])]), [
        ["A", [["a1", 7]]],
        ["B", [["b1", 9]]],
    ]);
    withdraw();
    withdraw = setActiveViewport(viewport(["7", "8"]));
    assert.deepEqual(structureGeometry("m.glb")!.structures.map((s) => s.name), ["B"]);
});

test("nothing for a model that is not loaded, or on a viewport that cannot read triangles", () => {
    withdraw = setActiveViewport(viewport());
    assert.equal(structureGeometry("other.glb"), null);
    withdraw();
    withdraw = setActiveViewport({} as ViewportApi);
    assert.equal(structureGeometry("m.glb"), null);
});
