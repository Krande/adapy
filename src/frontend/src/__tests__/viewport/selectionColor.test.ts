// The selection's colour setting on the three.js viewport: every material and uniform that draws the
// selection -- a batched mesh's selected ranges, its overlay over vertex colours, the face highlight,
// selected points, selected result lines -- shows the setting, and a changed setting reaches each of
// them at once, with no rebuild; the outline colour reaches the outline pass.
import {afterEach, test} from "node:test";
import assert from "node:assert/strict";
import * as THREE from "three";

import {useAppearanceStore} from "@/state/appearanceStore";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {selectedMaterial} from "@/utils/default_materials";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {highlightResultLineSegments} from "@/utils/scene/fea/resultLineSegments";
import {enablePointSelectionMask} from "@/utils/scene/pointsImpostor";
import {selectionColor} from "@/utils/default_materials";
import {SelectionOutlinePass} from "@/utils/scene/selectionOutline";
import {makeEdgeShaderMaterial} from "@/utils/mesh_select/EdgeShaderHelper";
import {selectionEdgeColor} from "@/state/appearanceStore";

afterEach(() => {
    useAppearanceStore.getState().reset();
    useSelectedObjectStore.getState().clearSelectedObjects();
});

/** Two ranges of one triangle each. */
function pair(vertexColors = false): CustomBatchedMesh {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0, 2, 0, 0, 3, 0, 0, 2, 1, 0]), 3));
    if (vertexColors) g.setAttribute("color", new THREE.BufferAttribute(new Float32Array(18).fill(0.5), 3));
    g.setIndex(new THREE.BufferAttribute(new Uint32Array([0, 1, 2, 3, 4, 5]), 1));
    const material = new THREE.MeshBasicMaterial({vertexColors});
    return new CustomBatchedMesh(g, material, new Map([["a", [0, 3]], ["b", [3, 3]]]), "m", true, null);
}

const hexOf = (c: THREE.Color) => `#${c.getHexString()}`;

test("the default selection colour is the setting's bright blue", () => {
    assert.equal(useAppearanceStore.getState().selectionColor, "#2f80ff");
    assert.equal(hexOf(selectedMaterial.color), "#2f80ff");
});

test("a changed selection colour reaches every material that draws the selection", () => {
    const plain = pair();
    plain.updateSelectionGroups(["a"]);
    const selectedSlot = (plain.material as THREE.MeshStandardMaterial[])[1];

    const painted = pair(true);
    painted.updateSelectionGroups(["b"]);
    const overlay = painted.children.find((c) => painted.isHighlightOverlay(c)) as THREE.Mesh;
    assert.ok(overlay, "a vertex-coloured mesh draws its selection as an overlay");
    const overlayMaterial = (overlay.material as THREE.MeshStandardMaterial[])[0];

    plain.highlightFaceRange(3, 3);
    const face = plain.children.find((c) => plain.isHighlightOverlay(c)) as THREE.Mesh;
    const faceMaterial = (face.material as THREE.MeshStandardMaterial[])[0];

    const points = new THREE.Points(
        new THREE.BufferGeometry().setAttribute("position", new THREE.BufferAttribute(new Float32Array(6), 3)),
        new THREE.ShaderMaterial({uniforms: {uSelColor: {value: new THREE.Color(1, 1, 1)}}}),
    );
    enablePointSelectionMask(points, selectionColor());
    const pointColor = () => (points.material as THREE.ShaderMaterial).uniforms.uSelColor.value as THREE.Color;

    const host = new THREE.Mesh();
    highlightResultLineSegments(host, new Float32Array([0, 0, 0, 1, 0, 0]), new Float32Array(6), ["e1"], ["e1"]);
    const line = host.children[0] as THREE.Mesh;
    const lineColor = () => (line.material as THREE.ShaderMaterial).uniforms.diffuse.value as THREE.Color;

    const all = () => [selectedSlot.color, overlayMaterial.color, faceMaterial.color, pointColor(), lineColor()].map(hexOf);
    assert.deepEqual(all(), Array(5).fill("#2f80ff"));
    useAppearanceStore.getState().setSelectionColor("#ff8800");
    assert.deepEqual(all(), Array(5).fill("#ff8800"));
    useAppearanceStore.getState().resetSelectionColors();
    assert.deepEqual(all(), Array(5).fill("#2f80ff"));
    // The original material of the mesh is not the selection's.
    assert.notEqual(hexOf((plain.material as THREE.MeshBasicMaterial[])[0].color), "#2f80ff");
});

test("the outline is drawn in the outline colour setting", () => {
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera();
    const mesh = pair();
    scene.add(mesh);
    useSelectedObjectStore.getState().addSelectedObject(mesh, "a");
    const ring: number[][] = [];
    const renderer = {
        autoClear: true,
        info: {autoReset: true},
        getPixelRatio: () => 1,
        getRenderTarget: () => null,
        setRenderTarget: () => {},
        getDrawingBufferSize: (v: THREE.Vector2) => v.set(64, 64),
        getClearColor: (c: THREE.Color) => c,
        getClearAlpha: () => 1,
        setClearColor: () => {},
        render: (s: THREE.Scene) => {
            const m = (s.children[0] as THREE.Mesh).material as THREE.ShaderMaterial;
            if (m.uniforms?.uColor) ring.push((m.uniforms.uColor.value as THREE.Vector3).toArray());
        },
    } as unknown as THREE.WebGLRenderer;
    const pass = new SelectionOutlinePass();
    pass.draw(renderer, scene, camera);
    const near = (got: number[] | undefined, want: number[]) => want.forEach((v, i) => assert.ok(Math.abs(got![i] - v) < 1e-6, `${got} vs ${want}`));
    near(ring.pop(), [1, 1, 1]); // white by default
    useAppearanceStore.getState().setSelectionOutlineColor("#ff0000");
    pass.draw(renderer, scene, camera);
    // Onto the canvas: the sRGB values as they are.
    near(ring.pop(), [1, 0, 0]);
});

test("the selected part's own edges are a darker shade of the selection colour, and follow it", () => {
    assert.equal(selectionEdgeColor(), "#1a468c");
    const renderer = {capabilities: {maxTextureSize: 4096}} as unknown as THREE.WebGLRenderer;
    const edges = makeEdgeShaderMaterial(renderer, 4);
    const colour = () => hexOf(edges.uniforms.uHighlightColor.value as THREE.Color);
    assert.equal(colour(), "#1a468c");
    useAppearanceStore.getState().setSelectionColor("#ff8800");
    assert.equal(colour(), "#8c4b00");
    assert.ok(/uniform vec3 uHighlightColor/.test(edges.fragmentShader) && !/vec4\(0,0,1,1\)/.test(edges.fragmentShader), "no fixed blue left in the shader");
});
