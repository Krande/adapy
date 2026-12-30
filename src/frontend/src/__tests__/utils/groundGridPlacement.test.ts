// The ground grid's place (utils/scene/groundGridPlacement): under the body of what is loaded, not under
// the first model or under geometry stray from it, and placed once a bulk load is over.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

const memory = new Map<string, string>();
const globals = globalThis as unknown as Record<string, unknown>;
globals.localStorage = {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => void memory.set(k, String(v)),
    removeItem: (k: string) => void memory.delete(k),
};
let frames: (() => void)[] = [];
globals.requestAnimationFrame = (f: () => void) => frames.push(f);
globals.cancelAnimationFrame = (id: number) => void (frames[id - 1] = () => {});
const nextFrame = () => {
    const due = frames;
    frames = [];
    for (const f of due) f();
};

const THREE = await import("three");
const {bindGroundGrid, groundGridCentre} = await import("@/utils/scene/groundGridPlacement");
const {threeObjectBoxes} = await import("@/components/viewer/sceneHelpers/threeObjectBoxes");
const {groundGridLines} = await import("@/viewport/api/groundGrid");
const {recentreTranslation} = await import("@/viewport/api/sceneFrame");
const {setBulkLoadActive} = await import("@/state/bulkLoadStore");
const {useGroundGridStore} = await import("@/state/groundGridStore");
const {useSceneExtentsStore} = await import("@/state/sceneExtentsStore");
type Box6 = import("@/utils/scene/sceneExtents").Box6;

/** A block of `n`^3 unit cubes from (x, y, z). */
function block(x: number, y: number, z: number, n = 5): number[] {
    const out: number[] = [];
    for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) for (let k = 0; k < n; k++) out.push(x + i, y + j, z + k, x + i + 1, y + j + 1, z + k + 1);
    return out;
}
const under = (boxes: number[], extents: Box6 | null = null) => groundGridCentre({boxes, bounds: null, extents, zIsUp: true});

beforeEach(() => {
    frames = [];
    setBulkLoadActive(false);
    useGroundGridStore.setState({visible: true});
    useSceneExtentsStore.setState({enabled: false, box: null, auto: true});
});

test("a single model as the scene frame places it keeps the grid at the origin", () => {
    const box: Box6 = [100, 200, 10, 140, 230, 50];
    const t = recentreTranslation(box, true);
    const placed = box.map((v, i) => v + t[i % 3]);
    const at = under(placed);
    assert.deepEqual(at.slice(0, 2), [0, 0]);
    assert.ok(Math.abs(at[2]) < 1e-9);
    assert.deepEqual(under([]), [0, 0, 0], "nothing loaded");
});

test("the grid lies under the lowest model of the body, and under its middle", () => {
    // The first model at the origin, the rest stacked below and to one side of it.
    const at = under([...block(0, 0, 0), ...block(5, 0, -5), ...block(10, 0, -10)]);
    assert.ok(at[2] < -10 && at[2] > -11.5, `level ${at[2]}`);
    assert.deepEqual(at.slice(0, 2), [8, 3]);
});

test("geometry far from the model does not take the grid with it", () => {
    const model = [...block(0, 0, 0), ...block(5, 0, -5)];
    const want = under(model);
    assert.deepEqual(under([...model, ...block(0, 0, -500, 2)]), want, "far below");
    assert.deepEqual(under([...block(900, 0, -300, 2), ...model]), want, "far to the side, loaded first");
});

test("extents set by hand decide what the grid lies under", () => {
    const boxes = [...block(0, 0, 0), ...block(5, 0, -5)];
    const at = under(boxes, [-1, -1, 0.5, 4.5, 6, 6]);
    assert.ok(at[2] <= 0.5 && at[2] > 0, `level ${at[2]}`);
});

test("content without objects is lain under by its box; a Y-up world has its level on Y", () => {
    const at = groundGridCentre({boxes: [], bounds: [0, -20, 0, 10, 0, 10], extents: null, zIsUp: false});
    assert.deepEqual(at, [5, -21, 5]);
    const {centre} = groundGridLines(false, undefined, at);
    for (let i = 1; i < centre.length; i += 3) assert.equal(centre[i], -21);
});

test("during a bulk load the grid stays; it is placed once when the load is over", () => {
    let boxes: number[] = [];
    let changed = () => {};
    const placed: number[][] = [];
    const release = bindGroundGrid({
        objectBoxes: () => boxes,
        bounds: () => null,
        zIsUp: true,
        place: (c) => void placed.push([...c]),
        onModels: (l) => {
            changed = l;
            return () => void (changed = () => {});
        },
    });
    nextFrame();
    placed.length = 0;
    setBulkLoadActive(true);
    for (const z of [0, -5, -10]) {
        boxes = [...boxes, ...block(0, 0, z)];
        changed();
        nextFrame();
    }
    assert.equal(placed.length, 0);
    setBulkLoadActive(false);
    nextFrame();
    assert.equal(placed.length, 1);
    assert.ok(placed[0][2] < -10);

    // A single load outside a bulk load; then nothing while the grid is hidden, until it is shown.
    boxes = [...boxes, ...block(0, 0, -15)];
    changed();
    changed();
    nextFrame();
    assert.equal(placed.length, 2);
    useGroundGridStore.setState({visible: false});
    boxes = [...boxes, ...block(0, 0, -20)];
    changed();
    nextFrame();
    assert.equal(placed.length, 2);
    useGroundGridStore.setState({visible: true});
    nextFrame();
    assert.equal(placed.length, 3);
    assert.ok(placed[2][2] < -20);
    release();
    changed();
    nextFrame();
    assert.equal(placed.length, 3);
});

test("three.js: a merged mesh gives a box per draw range, where the model is placed", () => {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0, 1, 0, 0, 0, 1, 1, 50, 0, 0, 51, 0, 0, 50, 1, 1], 3));
    geometry.setIndex([0, 1, 2, 3, 4, 5]);
    const mesh = Object.assign(new THREE.Mesh(geometry), {drawRanges: new Map<string, [number, number]>([["a", [0, 3]], ["b", [3, 3]]])});
    const root = new THREE.Group();
    root.position.set(0, 0, -7);
    root.add(mesh);
    const boxes = [0, 0, -7, 1, 1, -6, 50, 0, -7, 51, 1, -6];
    assert.deepEqual(threeObjectBoxes([root]), boxes);
    // The pick mesh and the overlays hang on the mesh, and arrive when they are ready: no objects.
    mesh.add(new THREE.Mesh(geometry.clone()));
    assert.deepEqual(threeObjectBoxes([root]), boxes);
});
