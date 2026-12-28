// The section planes on the three.js viewport: what costs something (a walk of the scene, a shader
// recompile) happens only while a plane exists, and a model or a mesh that arrives while one does is
// cut at once. Mounted for real, with a stand-in renderer.
import assert from "node:assert/strict";
import {test} from "node:test";
import * as THREE from "three";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {default: SectionPlanesController} = await import("@/components/viewer/SectionPlanesController");
const {AdaViewerProvider} = await import("@/state/AdaViewerContext");
const {getViewerRuntime} = await import("@/state/viewerRuntime");
const {useSectionStore} = await import("@/state/sectionStore");
const {createThreeViewport} = await import("@/viewport/api/threeViewport");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {addThreeModelBox, refreshThreeModelBox} = await import("@/utils/scene/threeModelBox");
const {clipWithModel} = await import("@/utils/scene/section_clipping");

async function controller(run: (v: {scene: THREE.Scene; renderer: {localClippingEnabled: boolean}; walks: () => number; add: (x: number) => THREE.Mesh}) => Promise<void>) {
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera();
    const renderer = {domElement: dom.container(), localClippingEnabled: false};
    let walks = 0;
    const traverse = scene.traverse.bind(scene);
    scene.traverse = (f) => (walks++, traverse(f));
    const release = setActiveViewport(createThreeViewport({scene, camera, controls: {} as never}));
    const root = createRoot(dom.container() as unknown as Element);
    try {
        // The provider brings a runtime of its own; the canvas fills it before the controller starts.
        await act(async () => root.render(React.createElement(AdaViewerProvider)));
        const runtime = getViewerRuntime();
        runtime.scene.current = scene;
        runtime.camera.current = camera as never;
        runtime.renderer.current = renderer as never;
        await act(async () => root.render(React.createElement(AdaViewerProvider, null, React.createElement(SectionPlanesController))));
        await run({
            scene, renderer, walks: () => walks,
            add: (x) => {
                const mesh = new THREE.Mesh(new THREE.BoxGeometry(2, 2, 2), new THREE.MeshBasicMaterial());
                mesh.position.x = x;
                clipWithModel(mesh);
                scene.add(mesh);
                addThreeModelBox(mesh);
                return mesh;
            },
        });
    } finally {
        useSectionStore.setState({planes: [], activeId: null});
        await act(async () => root.unmount());
        release();
        scene.clear();
        refreshThreeModelBox();
    }
}

const material = (m: THREE.Mesh) => m.material as THREE.Material;

test("while no plane exists nothing walks the scene and no material is touched", async () => {
    await controller(async ({scene, renderer, walks, add}) => {
        const a = add(0), b = add(10);
        scene.remove(b);
        refreshThreeModelBox();
        assert.equal(walks(), 0);
        assert.equal(material(a).version, 0, "no shader recompile");
        assert.equal(renderer.localClippingEnabled, false);
        useSectionStore.getState().addPlane("x");
        assert.ok(walks() > 0, "a plane is what starts it");
        assert.equal(material(a).clippingPlanes?.length, 1);
    });
});

test("a model that arrives while a plane exists is cut as it arrives", async () => {
    await controller(async ({scene, add}) => {
        add(0);
        useSectionStore.getState().addPlane("x");
        const visual = scene.getObjectByName("__section_planes__")!;
        assert.equal(visual.children.length, 1, "the plane is drawn");
        // Tagged only: the walk that follows the change of the box is what cuts it.
        const late = new THREE.LineSegments(new THREE.BufferGeometry(), new THREE.LineBasicMaterial());
        late.userData.__clipWithModel = true;
        scene.add(late);
        addThreeModelBox(late, new THREE.Box3(new THREE.Vector3(5, 0, 0), new THREE.Vector3(6, 1, 1)));
        assert.equal((late.material as THREE.Material).clippingPlanes?.length, 1);
    });
});

test("with the last model gone the plane is kept and nothing is drawn for it", async () => {
    await controller(async ({scene, add}) => {
        const a = add(0);
        useSectionStore.getState().addPlane("x");
        scene.remove(a);
        refreshThreeModelBox();
        assert.equal(scene.getObjectByName("__section_planes__")!.children.length, 0);
        assert.equal(useSectionStore.getState().planes.length, 1);
        const b = add(4);
        assert.equal(scene.getObjectByName("__section_planes__")!.children.length, 1);
        assert.equal(material(b).clippingPlanes?.length, 1, "the next model is cut");
    });
});

test("nothing drawn for a plane has its material changed by being drawn", async () => {
    await controller(async ({scene, add}) => {
        add(0);
        useSectionStore.getState().addPlane("x");
        const drawn: THREE.Material[] = [];
        scene.getObjectByName("__section_planes__")!.traverse((o) => {
            if ((o as THREE.Mesh).material) drawn.push(...[(o as THREE.Mesh).material].flat());
        });
        assert.ok(drawn.length > 0);
        // three.js draws a transparent two-sided material as two passes, each a new version of it.
        for (const m of drawn) assert.ok(!(m.transparent && m.side === THREE.DoubleSide) || m.forceSinglePass);
    });
});
