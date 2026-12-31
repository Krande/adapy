// Normals of a model that carries none: the typed-array loop gives three.js's own, and a mesh gets
// them only when something smooth is drawn with its vertices.
import assert from "node:assert/strict";
import test from "node:test";
import * as THREE from "three";
import {CustomBatchedMesh} from "../../utils/mesh_select/CustomBatchedMesh";
import {ensureNormals} from "../../utils/scene/ensureIndexed";
import {vertexNormals} from "../../utils/scene/vertexNormals";

/** A lattice bent in two directions, its vertices shared; ends in a triangle of no area. */
function bent(n = 12): THREE.BufferGeometry {
  const pos: number[] = [], index: number[] = [];
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) pos.push(x, y, Math.sin(x) * Math.cos(y * 1.7) * 3);
  for (let y = 0; y + 1 < n; y++) for (let x = 0; x + 1 < n; x++) {
    const a = y * n + x;
    index.push(a, a + 1, a + n, a + 1, a + n + 1, a + n);
  }
  index.push(3, 3, 9);
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(pos), 3));
  g.setIndex(index);
  return g;
}

test("the typed loop gives the bits three.js gives", () => {
  const g = bent();
  const mine = vertexNormals(g.getAttribute("position").array as Float32Array, g.index!.array);
  g.computeVertexNormals();
  assert.deepEqual(mine, g.getAttribute("normal").array);
});

test("normals that are there stay", () => {
  const g = bent();
  ensureNormals(g);
  const normal = g.getAttribute("normal");
  ensureNormals(g);
  assert.equal(g.getAttribute("normal"), normal);
});

function mesh(): CustomBatchedMesh {
  const ranges = new Map<string, [number, number]>([["a", [0, 30]], ["b", [30, 30]]]);
  return new CustomBatchedMesh(bent(), new THREE.MeshStandardMaterial({flatShading: true}), ranges, "k", true, null);
}

test("selecting and hiding make no normals, selecting on a recoloured mesh does", () => {
  const m = mesh();
  m.updateSelectionGroups(["a"]);
  m.hideBatchDrawRange(["b"]);
  m.updateSelectionGroups([]);
  m.setUserColors(["b"], 0x3377cc);
  assert.equal(m.geometry.getAttribute("normal"), undefined);
  m.updateSelectionGroups(["a"]);
  assert.ok(m.geometry.getAttribute("normal"));
  const overlay = m.children.find((c) => m.isHighlightOverlay(c)) as THREE.Mesh;
  assert.equal(overlay.geometry.getAttribute("normal"), m.geometry.getAttribute("normal"));
});

test("the face highlight makes them", () => {
  const m = mesh();
  m.highlightFaceRange(0, 6);
  assert.ok(m.geometry.getAttribute("normal"));
});

test("a selection overlay kept through a change of the mesh's vertices has normals of its own to read", () => {
  const m = mesh();
  m.setUserColors(["b"], 0x3377cc);
  m.updateSelectionGroups(["a"]);
  const other = bent();
  other.setAttribute("color", new THREE.BufferAttribute(new Float32Array(144 * 3), 3));
  m.geometry.deleteAttribute("normal");
  m.geometry.setAttribute("position", other.getAttribute("position"));
  m.updateSelectionGroups(["b"]);
  const overlay = m.children.find((c) => m.isHighlightOverlay(c)) as THREE.Mesh;
  assert.ok(overlay.geometry.getAttribute("normal"));
});

// Answers vite's `?worker` imports (the picker's).
await import("../fixtures/panelRealm");
const {convert_to_custom_batch_mesh} = await import("../../utils/scene/convert_to_custom_batch_mesh");
const {usePerfStore} = await import("../../state/perfStore");

function converted(beamSolid: boolean): CustomBatchedMesh {
  const source = new THREE.Mesh(bent(), new THREE.MeshStandardMaterial());
  if (beamSolid) source.userData.feaBeamSolids = true;
  return convert_to_custom_batch_mesh(source, new Map([["a", [0, 30] as [number, number]]]), "k");
}

test("a mesh is given normals when it is made only if one of its materials reads them", () => {
  const cases: [Partial<ReturnType<typeof usePerfStore.getState>>, boolean, boolean][] = [
    [{}, false, false],
    [{}, true, false],
    [{solidsSmoothShading: true}, false, false],
    [{solidsSmoothShading: true}, true, true],
    [{materialMode: "lambert"}, false, false],
    [{materialMode: "lambert"}, true, true],
  ];
  const before = usePerfStore.getState();
  for (const [options, beamSolid, expected] of cases) {
    usePerfStore.setState({materialMode: "standard", solidsSmoothShading: false, ...options});
    const m = converted(beamSolid);
    const smooth = [m.material].flat().some((x) => !(x instanceof THREE.MeshBasicMaterial) && !(x as THREE.MeshStandardMaterial).flatShading);
    assert.equal(smooth, expected, JSON.stringify([options, beamSolid]));
    assert.equal(!!m.geometry.getAttribute("normal"), expected, JSON.stringify([options, beamSolid]));
  }
  usePerfStore.setState(before);
});
