// A plugin's own world-space 3D annotation lines with labels (registerSceneAnnotations): the
// LINE itself (dashed, arrowheaded) drawn in a managed `THREE.Group`, never picked, redrawn on
// request and whenever `when()` flips; every LABEL drawn through the viewport's own billboard
// layer instead (`viewport/api/billboards.ts`, the SAME manager load markers and FEA number
// labels use) -- a constant screen size and real declutter, not a sprite of sceneAnnotations.ts'
// own. See src/utils/scene/sceneAnnotations.ts' own header note.

import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "three";

// Enough of a browser for document.createElement("canvas") to not throw.
await import("../fixtures/panelRealm");

const SA = await import("@/utils/scene/sceneAnnotations");
const { useModelState } = await import("@/state/modelState");
const { consumeDirty } = await import("@/state/perfStore");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");
const { projectToView } = await import("@/viewport/api/billboards");
import type { Billboard, BillboardLayer, BillboardCamera } from "@/viewport/api/billboards";
import type { ViewportApi, ViewportCameraPose } from "@/viewport/api/viewportApi";

const ROOT_NAME = "__scene_annotations__";
const TICKER_NAME = "__scene_annotations_ticker__";
const BILLBOARD_LAYER_NAME = "scene-annotations";

function tick(scene: THREE.Scene): void {
  const ticker = scene.getObjectByName(TICKER_NAME) as THREE.Points | undefined;
  (ticker?.onBeforeRender as (() => void) | undefined)?.();
}

function mount(): { scene: THREE.Scene; unmount: () => void } {
  const scene = new THREE.Scene();
  const unmount = SA.mountSceneAnnotations(scene);
  return { scene, unmount };
}

function reset(): void {
  useModelState.setState({ translation: null });
}

/** A fake viewport whose camera, billboard layers and screen projection are plain data: enough
 *  for `sceneAnnotations.ts` to draw labels through and for a test to read back what it drew,
 *  with no three.js renderer or real canvas involved. `projectToScreen` reuses the SAME pure
 *  `projectToView` the real billboard layers project with, so a test's camera behaves exactly
 *  as a real one would. */
function fakeViewport(pose: ViewportCameraPose, width = 800, height = 600, startHandle = 1) {
  let current = pose;
  const cameraListeners = new Set<() => void>();
  const layers = new Map<string, Map<number, Billboard>>();
  let nextHandle = startHandle;
  const layerFor = (name: string): BillboardLayer => {
    let map = layers.get(name);
    if (!map) {
      map = new Map();
      layers.set(name, map);
    }
    const m = map;
    return {
      add: (b) => {
        const h = nextHandle++;
        m.set(h, b);
        return h;
      },
      update: (h, b) => {
        m.set(h, b);
      },
      remove: (h) => {
        m.delete(h);
      },
      clear: () => m.clear(),
      onClick: () => () => {},
      dispose: () => m.clear(),
    };
  };
  const viewport = {
    kind: "three",
    cameraPose: () => current,
    onCameraChange: (listener: () => void) => {
      cameraListeners.add(listener);
      return () => cameraListeners.delete(listener);
    },
    billboards: (name: string) => layerFor(name),
    projectToScreen: (world: Float32Array, count: number, out: Float32Array) => {
      const camera: BillboardCamera = { eye: current.eye, target: current.target, up: current.up, fovDeg: current.fovDeg };
      for (let i = 0; i < count; i++) {
        const p: [number, number, number] = [world[i * 3], world[i * 3 + 1], world[i * 3 + 2]];
        const at = projectToView(camera, width, height, p);
        out[i * 3] = at ? at.x : NaN;
        out[i * 3 + 1] = at ? at.y : NaN;
        out[i * 3 + 2] = at && at.depth > 0 ? 0.5 : NaN; // any representative in-range value
      }
      return { width, height };
    },
  } as unknown as ViewportApi;
  return {
    viewport,
    setPose(next: ViewportCameraPose) {
      current = next;
      for (const l of cameraListeners) l();
    },
    rawLayer(name: string = BILLBOARD_LAYER_NAME): Map<number, Billboard> {
      let map = layers.get(name);
      if (!map) {
        map = new Map();
        layers.set(name, map);
      }
      return map;
    },
  };
}

const TOP: ViewportCameraPose = { eye: [0, 0, 50], target: [0, 0, 0], up: [0, 1, 0], fovDeg: 50 };
const OBLIQUE: ViewportCameraPose = { eye: [30, 30, 30], target: [0, 0, 0], up: [0, 0, 1], fovDeg: 50 };

test("a spec registered before anything mounts is drawn once a viewport does", () => {
  reset();
  try {
    const off = SA.registerSceneAnnotations(
      { id: "a", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0] }] },
      "test",
    );
    try {
      const { scene, unmount } = mount();
      try {
        const root = scene.getObjectByName(ROOT_NAME) as THREE.Group;
        assert.ok(root, "the container is added on mount");
        const own = root.getObjectByName("__scene_annotation__a") as THREE.Group;
        assert.ok(own, "the registered spec is drawn immediately");
        assert.equal(own.children.filter((c) => c instanceof THREE.Line).length, 1);
        assert.equal(own.visible, true);
      } finally {
        unmount();
      }
    } finally {
      off();
    }
  } finally {
    reset();
  }
});

test("colour and dash default; a line's own group never carries a sprite -- a label is the billboard layer's", () => {
  reset();
  const { scene, unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      {
        id: "b",
        lines: () => [
          { id: "l1", from: [0, 0, 0], to: [10, 0, 0], label: "10m" },
          { id: "l2", from: [0, 0, 0], to: [0, 0, 1], label: "1m", labelAt: [5, 5, 5], dashed: false, color: 0xff0000 },
        ],
      },
      "test",
    );
    try {
      const group = scene.getObjectByName("__scene_annotation__b") as THREE.Group;
      const lines = group.children.filter((c) => c instanceof THREE.Line) as THREE.Line[];
      const sprites = group.children.filter((c) => c instanceof THREE.Sprite);
      assert.equal(lines.length, 2);
      assert.equal(sprites.length, 0, "no sprite of this module's own any more");
      assert.ok(lines[0].material instanceof THREE.LineDashedMaterial, "dashed by default");
      assert.equal((lines[0].material as THREE.LineDashedMaterial).color.getHex(), 0x9ca3af, "default colour");
      assert.ok(lines[1].material instanceof THREE.LineBasicMaterial, "dashed: false honoured");
      assert.ok(!(lines[1].material instanceof THREE.LineDashedMaterial));
      assert.equal((lines[1].material as THREE.LineBasicMaterial).color.getHex(), 0xff0000);
    } finally {
      off();
    }
  } finally {
    unmount();
  }
});

test("arrows: none by default; 'both'/'start'/'end' add one or two cone heads, pointing out of the ends, never picked", () => {
  reset();
  const { scene, unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      {
        id: "c",
        lines: () => [
          { id: "none", from: [0, 0, 0], to: [1, 0, 0] },
          { id: "both", from: [0, 0, 0], to: [1, 0, 0], arrows: "both" },
          { id: "start", from: [0, 0, 0], to: [1, 0, 0], arrows: "start" },
          { id: "end", from: [0, 0, 0], to: [0, 1, 0], arrows: "end", color: 0x00ff00 },
        ],
      },
      "test",
    );
    try {
      const group = scene.getObjectByName("__scene_annotation__c") as THREE.Group;
      const lines = group.children.filter((c) => c instanceof THREE.Line) as THREE.Line[];
      const cones = group.children.filter((c) => c instanceof THREE.Mesh) as THREE.Mesh[];
      assert.equal(lines.length, 4, "every line is still drawn");
      assert.equal(cones.length, 0 + 2 + 1 + 1, "none/both/start/end: 0, 2, 1, 1 cone heads");
      for (const cone of cones) {
        assert.ok(cone.geometry instanceof THREE.ConeGeometry);
        assert.notEqual(cone.raycast, THREE.Object3D.prototype.raycast, "overridden to a no-op, same as the line");
        assert.equal(cone.userData.__excludeFromFit, true);
      }
      const endCone = cones[cones.length - 1];
      assert.ok(endCone.position.y > 0 && endCone.position.y < 1, "the cone sits near the line's end, not past it");
      assert.equal((endCone.material as THREE.MeshBasicMaterial).color.getHex(), 0x00ff00, "the arrowhead takes the line's own colour");
    } finally {
      off();
    }
  } finally {
    unmount();
  }
});

test("lines never intercept a pick", () => {
  reset();
  const { scene, unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      { id: "c", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0], label: "x" }] },
      "test",
    );
    try {
      const group = scene.getObjectByName("__scene_annotation__c") as THREE.Group;
      for (const o of group.children) {
        const hits: unknown[] = [];
        o.raycast(new THREE.Raycaster(), hits as never);
        assert.equal(hits.length, 0, `${o.type} reports no intersections`);
      }
    } finally {
      off();
    }
  } finally {
    unmount();
  }
});

test("when() gates drawing; a flip is caught on the next render frame, not before", () => {
  reset();
  const { scene, unmount } = mount();
  try {
    let on = false;
    let pulls = 0;
    const off = SA.registerSceneAnnotations(
      {
        id: "d",
        when: () => on,
        lines: () => {
          pulls++;
          return [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0] }];
        },
      },
      "test",
    );
    try {
      const group = () => scene.getObjectByName("__scene_annotation__d") as THREE.Group;
      assert.equal(group().visible, false, "when() false: drawn hidden, nothing pulled");
      assert.equal(pulls, 0);
      on = true;
      assert.equal(group().visible, false, "no redraw yet: the flip has not been noticed");
      tick(scene);
      assert.equal(group().visible, true, "caught on the next render frame");
      assert.equal(pulls, 1, "lines() pulled once it actually needs drawing");
      on = false;
      tick(scene);
      assert.equal(group().visible, false);
      assert.equal(pulls, 1, "hiding again does not re-pull lines()");
    } finally {
      off();
    }
  } finally {
    unmount();
  }
});

test("requestSceneAnnotationsRedraw pulls lines() again even though when() never changed", () => {
  reset();
  const { scene, unmount } = mount();
  try {
    let x = 1;
    const off = SA.registerSceneAnnotations(
      { id: "e", lines: () => [{ id: "l1", from: [0, 0, 0], to: [x, 0, 0] }] },
      "test",
    );
    try {
      const group = () => scene.getObjectByName("__scene_annotation__e") as THREE.Group;
      const line = () => group().children.find((c) => c instanceof THREE.Line) as THREE.Line;
      assert.equal(line().geometry.getAttribute("position").getX(1), 1);
      x = 7;
      SA.requestSceneAnnotationsRedraw("e");
      assert.equal(line().geometry.getAttribute("position").getX(1), 7, "the new endpoint is drawn");
    } finally {
      off();
    }
  } finally {
    unmount();
  }
});

test("the container carries the scene's current translation, kept in step while it changes", () => {
  reset();
  const { scene, unmount } = mount();
  try {
    const root = scene.getObjectByName(ROOT_NAME) as THREE.Group;
    assert.deepEqual(root.position.toArray(), [0, 0, 0]);
    useModelState.getState().setTranslation(new THREE.Vector3(-13, -6.5, 0.65));
    assert.deepEqual(root.position.toArray(), [-13, -6.5, 0.65]);
  } finally {
    unmount();
  }
});

test("a translation already set before mount is applied at once", () => {
  reset();
  useModelState.getState().setTranslation(new THREE.Vector3(2, 3, 4));
  const { scene, unmount } = mount();
  try {
    const root = scene.getObjectByName(ROOT_NAME) as THREE.Group;
    assert.deepEqual(root.position.toArray(), [2, 3, 4]);
  } finally {
    unmount();
    reset();
  }
});

test("unregister disposes its own group; a later registration under the same id replaces it, and the earlier unregister is a no-op against it", () => {
  reset();
  const { scene, unmount } = mount();
  try {
    const offFirst = SA.registerSceneAnnotations(
      { id: "f", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0] }] },
      "owner-1",
    );
    const offSecond = SA.registerSceneAnnotations(
      { id: "f", lines: () => [{ id: "l1", from: [0, 0, 0], to: [2, 0, 0] }] },
      "owner-2",
    );
    const group = () => scene.getObjectByName("__scene_annotation__f") as THREE.Group | undefined;
    assert.ok(group(), "the second registration redrew under the same id");
    offFirst(); // stale: owner-1's own registration was already replaced
    assert.ok(group(), "owner-1's unregister did not touch owner-2's drawing");
    const line = group()!.children.find((c) => c instanceof THREE.Line) as THREE.Line;
    assert.equal(line.geometry.getAttribute("position").getX(1), 2, "owner-2's line, untouched");
    offSecond();
    assert.equal(group(), undefined, "owner-2's own unregister disposes it");
  } finally {
    unmount();
  }
});

test("mountSceneAnnotations' own cleanup removes the container and the ticker, and disposes every drawn group", () => {
  reset();
  const scene = new THREE.Scene();
  const unmount = SA.mountSceneAnnotations(scene);
  const off = SA.registerSceneAnnotations(
    { id: "g", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0] }] },
    "test",
  );
  assert.ok(scene.getObjectByName(TICKER_NAME));
  unmount();
  assert.equal(scene.getObjectByName(ROOT_NAME), undefined);
  assert.equal(scene.getObjectByName(TICKER_NAME), undefined);
  off(); // already unmounted: a no-op (registered.get === entry still true, but root is null)
});

const tickers = (scene: THREE.Scene) => scene.children.filter((c) => c.name === TICKER_NAME).length;

test("the ticker is in the scene from the first registration to the last removal, and each asks for a frame", () => {
  reset();
  const { scene, unmount } = mount();
  const lines = () => [{ id: "l1", from: [0, 0, 0] as const, to: [1, 0, 0] as const }];
  try {
    assert.equal(tickers(scene), 0, "nothing registered: nothing to ask, nothing to draw");
    consumeDirty();
    const offA = SA.registerSceneAnnotations({ id: "t1", lines }, "test");
    assert.equal(tickers(scene), 1);
    assert.equal(consumeDirty(), true, "the first one is drawn without the view moving");
    const offReplaced = SA.registerSceneAnnotations({ id: "t2", lines }, "test");
    const offB = SA.registerSceneAnnotations({ id: "t2", lines }, "test");
    assert.equal(tickers(scene), 1, "one, however many are registered");
    offA();
    offReplaced();
    assert.equal(tickers(scene), 1, "the one that replaced t2 is still registered");
    consumeDirty();
    offB();
    assert.equal(tickers(scene), 0);
    assert.equal(consumeDirty(), true, "the last one goes without the view moving");
  } finally {
    unmount();
  }
});

test("a registered spec that is hidden is asked every frame, and appears when its when() turns true", () => {
  reset();
  let shown = false;
  let asked = 0;
  const off = SA.registerSceneAnnotations(
    {
      id: "hidden",
      lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0] }],
      when: () => {
        asked++;
        return shown;
      },
    },
    "test",
  );
  try {
    // Before the view is there, and again in the next one (a renderer switch).
    for (let view = 0; view < 2; view++) {
      shown = false;
      const { scene, unmount } = mount();
      try {
        const group = () => scene.getObjectByName("__scene_annotation__hidden") as THREE.Group;
        assert.equal(tickers(scene), 1, "nothing is visible, but something is registered");
        const before = asked;
        tick(scene);
        tick(scene);
        assert.equal(asked, before + 2);
        assert.equal(group().visible, false);
        shown = true;
        tick(scene);
        assert.equal(group().visible, true);
        assert.equal(group().children.length, 1);
      } finally {
        unmount();
      }
      assert.equal(tickers(scene), 0);
    }
  } finally {
    off();
  }
});

// A label goes through the viewport's own billboard layer: constant screen size (its `height`
// is the request's own pixel height, never adjusted for distance) and real cross-registration
// declutter -- see utils/scene/labelDeclutter.ts for the maths this exercises end to end.

test("a labelled line draws its label as a billboard in the viewer's own label manager, not a sprite of this module's", () => {
  reset();
  const fv = fakeViewport(TOP);
  const withdraw = setActiveViewport(fv.viewport);
  const { scene, unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      { id: "h", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0], label: "X1", labelPixelHeight: 12 }] },
      "test",
    );
    try {
      const layer = fv.rawLayer();
      assert.equal(layer.size, 1, "exactly one billboard for the one labelled line");
      const [billboard] = [...layer.values()];
      assert.equal(billboard.sizing, "screen", "constant screen size, the manager's own job");
      assert.equal(billboard.height, 12, "the requested pixel height, unchanged");
      assert.equal(billboard.clipped, true, "cut by the section planes like any other overlay");
      const group = scene.getObjectByName("__scene_annotation__h") as THREE.Group;
      assert.equal(group.children.filter((c) => c instanceof THREE.Sprite).length, 0);
    } finally {
      off();
    }
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("two labels at very different depths get the SAME pixel size -- the billboard's own height, never distance-adjusted", () => {
  reset();
  const fv = fakeViewport(TOP);
  const withdraw = setActiveViewport(fv.viewport);
  const { unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      {
        id: "i",
        lines: () => [
          { id: "near", from: [0, 0, 0], to: [1, 0, 0], label: "near", labelAt: [0, 0, 0] },
          // Far in DEPTH (z) and offset in x too, so it does not project to the same screen spot
          // as "near" and get hidden by declutter instead -- this test is about SIZE, not which
          // of two overlapping labels survives (that is the next test's own job).
          { id: "far", from: [5000, 0, -5000], to: [5001, 0, -5000], label: "far", labelAt: [5000, 0, -5000] },
        ],
      },
      "test",
    );
    try {
      const heights = [...fv.rawLayer().values()].map((b) => b.height);
      assert.deepEqual(heights.sort(), [20, 20], "both at the same default pixel height regardless of their very different depths");
    } finally {
      off();
    }
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("two labels that project to the same spot on screen -- the lower-priority one (spacing) is hidden, the line's own survives", () => {
  reset();
  const fv = fakeViewport({ eye: [0, 0, 50], target: [0, 0, 0], up: [0, 1, 0], fovDeg: 50 });
  const withdraw = setActiveViewport(fv.viewport);
  const { unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      {
        id: "j",
        lines: () => [
          { id: "line", from: [0, 0, 0], to: [1, 0, 0], label: "X1", labelAt: [5, 0, 0], priority: 2 },
          { id: "spacing", from: [0, 1, 0], to: [1, 1, 0], label: "4m", labelAt: [5, 0, 0], priority: 1 },
        ],
      },
      "test",
    );
    try {
      const layer = fv.rawLayer();
      assert.equal(layer.size, 1, "only the higher-priority label survives declutter");
      const [billboard] = [...layer.values()];
      assert.ok(billboard.image.key.includes("X1"), "the line's own label, not the spacing figure");
    } finally {
      off();
    }
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("declutter re-runs on a camera change: a label that scrolls behind another on screen is then hidden", () => {
  reset();
  const fv = fakeViewport(TOP);
  const withdraw = setActiveViewport(fv.viewport);
  const { unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      {
        id: "k",
        lines: () => [
          { id: "a", from: [0, 0, 0], to: [1, 0, 0], label: "A", labelAt: [0, 0, 0], priority: 1 },
          { id: "b", from: [0, 0, 0], to: [1, 0, 0], label: "B", labelAt: [20, 0, 0], priority: 2 },
        ],
      },
      "test",
    );
    try {
      assert.equal(fv.rawLayer().size, 2, "far apart on screen at first: both shown");
      // Pull the camera much farther back, still looking straight down Z: A and B stay the
      // same 20m apart in the world, but that is now a much smaller SCREEN distance -- the same
      // perspective shrink `gridOverlay.ts`'s own regression test relies on.
      fv.setPose({ eye: [0, 0, 2000], target: [0, 0, 0], up: [0, 1, 0], fovDeg: 50 });
      assert.equal(fv.rawLayer().size, 1, "the camera move alone triggered a fresh declutter pass");
      const [billboard] = [...fv.rawLayer().values()];
      assert.ok(billboard.image.key.includes("B"), "B (higher priority) kept");
    } finally {
      off();
    }
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("currentViewAxis: null before any viewport reports a camera, then the axis a Top-looking camera reads, then null again once it orbits oblique", () => {
  reset();
  assert.equal(SA.currentViewAxis(), null);
  const fv = fakeViewport(TOP);
  const withdraw = setActiveViewport(fv.viewport);
  const { unmount } = mount();
  try {
    const axis = SA.currentViewAxis();
    assert.ok(axis && axis.axis === "z", "looking straight down +Z reads as the z plane");
    fv.setPose(OBLIQUE);
    assert.equal(SA.currentViewAxis(), null, "an oblique orbit drops back out of plane mode");
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("currentViewAxis: a change of axis redraws every registered spec, so lines() sees the new axis at once", () => {
  reset();
  const fv = fakeViewport(OBLIQUE);
  const withdraw = setActiveViewport(fv.viewport);
  const { unmount } = mount();
  try {
    let pulls = 0;
    const off = SA.registerSceneAnnotations(
      {
        id: "m",
        lines: () => {
          pulls++;
          return [];
        },
      },
      "test",
    );
    try {
      const pullsAfterRegister = pulls;
      fv.setPose(TOP); // oblique -> z: the axis changes
      assert.ok(pulls > pullsAfterRegister, "lines() was pulled again once the view axis changed");
    } finally {
      off();
    }
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("a label's billboard adds the scene's own translation, the same as the line it belongs to", () => {
  reset();
  const fv = fakeViewport(TOP);
  const withdraw = setActiveViewport(fv.viewport);
  const { unmount } = mount();
  try {
    useModelState.getState().setTranslation(new THREE.Vector3(5, 0, 0));
    const off = SA.registerSceneAnnotations(
      { id: "n", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0], label: "X1", labelAt: [0, 0, 0] }] },
      "test",
    );
    try {
      const [billboard] = [...fv.rawLayer().values()];
      assert.deepEqual(billboard.position, [5, 0, 0], "model-space (0,0,0) plus the 5 on X translation");
    } finally {
      off();
    }
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("moving the translation after the label is already drawn redraws it at the new scene position, not just the line", () => {
  reset();
  const fv = fakeViewport(TOP);
  const withdraw = setActiveViewport(fv.viewport);
  const { unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      { id: "o", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0], label: "X1", labelAt: [0, 0, 0] }] },
      "test",
    );
    try {
      assert.deepEqual([...fv.rawLayer().values()][0].position, [0, 0, 0]);
      useModelState.getState().setTranslation(new THREE.Vector3(0, 7, 0));
      assert.deepEqual([...fv.rawLayer().values()][0].position, [0, 7, 0], "re-synced on the translation change, not stuck at the old spot");
    } finally {
      off();
    }
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("a spec that goes invisible (when() false) removes its billboard from the layer, not just forgets the handle", () => {
  reset();
  const fv = fakeViewport(TOP);
  const withdraw = setActiveViewport(fv.viewport);
  const { scene, unmount } = mount();
  try {
    let on = true;
    const off = SA.registerSceneAnnotations(
      {
        id: "p",
        when: () => on,
        lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0], label: "X1", labelAt: [0, 0, 0] }],
      },
      "test",
    );
    try {
      assert.equal(fv.rawLayer().size, 1, "drawn while visible");
      on = false;
      tick(scene); // the next render frame catches the when() flip
      // The bug this guards: the old code only cleared this module's OWN bookkeeping map
      // (`billboardHandles.clear()`), never telling the layer itself to remove the billboard --
      // it stayed drawn there, stale, with nothing left on this module's side to ever remove it.
      assert.equal(fv.rawLayer().size, 0, "removed from the layer itself, not just forgotten here");
    } finally {
      off();
    }
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("unregistering the last visible spec removes its billboard from the layer too", () => {
  reset();
  const fv = fakeViewport(TOP);
  const withdraw = setActiveViewport(fv.viewport);
  const { unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      { id: "q", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0], label: "X1", labelAt: [0, 0, 0] }] },
      "test",
    );
    assert.equal(fv.rawLayer().size, 1);
    off();
    assert.equal(fv.rawLayer().size, 0, "the billboard left with its line, not stranded in the layer");
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("a renderer switch hands the label to the NEW layer through add(), never a stale handle left over from the old one", () => {
  reset();
  // Two distinct fake viewports/layers, with handle numbering that cannot coincide, so reusing a
  // stale handle id from the first layer against the second would land under a telltale wrong key.
  const fvA = fakeViewport(TOP, 800, 600, 1);
  const fvB = fakeViewport(TOP, 800, 600, 500);
  const withdrawA = setActiveViewport(fvA.viewport);
  const { unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      { id: "r", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0], label: "X1", labelAt: [0, 0, 0] }] },
      "test",
    );
    try {
      assert.deepEqual([...fvA.rawLayer().keys()], [1], "added through layer A's own add()");
      const withdrawB = setActiveViewport(fvB.viewport);
      try {
        fvB.setPose(TOP); // a camera event on the now-active viewport is what re-syncs the labels
        assert.deepEqual([...fvA.rawLayer().keys()], [], "layer A's billboard went with it (disposed on detach)");
        assert.deepEqual(
          [...fvB.rawLayer().keys()],
          [500],
          "layer B's own freshly-added handle -- not handle 1 reused from layer A, which would silently " +
            "corrupt whatever layer B already had under that key",
        );
      } finally {
        withdrawB();
      }
    } finally {
      off();
    }
  } finally {
    unmount();
    withdrawA();
    reset();
  }
});

test("a section plane tags the annotation's lines and arrowheads to clip with the model, like its label", () => {
  reset();
  const { scene, unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      { id: "s", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0], arrows: "both" }] },
      "test",
    );
    try {
      const group = scene.getObjectByName("__scene_annotation__s") as THREE.Group;
      assert.ok(group.children.length >= 3, "a line plus two arrowheads");
      for (const child of group.children) {
        assert.equal(child.userData.__clipWithModel, true, `${child.type} is tagged to clip with the model`);
      }
    } finally {
      off();
    }
  } finally {
    unmount();
  }
});

test("a label's plate widens for a longer label instead of a fixed box that clips or wastes space", () => {
  reset();
  // Far apart in x and both near the camera, so neither declutters the other away.
  const fv = fakeViewport(TOP);
  const withdraw = setActiveViewport(fv.viewport);
  const { unmount } = mount();
  try {
    const off = SA.registerSceneAnnotations(
      {
        id: "t",
        lines: () => [
          { id: "short", from: [0, 0, 0], to: [1, 0, 0], label: "X1", labelAt: [0, 0, 0] },
          { id: "long", from: [0, 0, 0], to: [1, 0, 0], label: "a much longer dimension label", labelAt: [10, 0, 0] },
        ],
      },
      "test",
    );
    try {
      const billboards = [...fv.rawLayer().values()];
      assert.equal(billboards.length, 2);
      const widthOf = (text: string): number => {
        const b = billboards.find((bb) => bb.image.key.includes(text));
        assert.ok(b, `a billboard for "${text}"`);
        return b!.image.draw().width;
      };
      assert.ok(widthOf("a much longer dimension label") > widthOf("X1"), "the longer label gets a wider plate, not the same fixed box");
    } finally {
      off();
    }
  } finally {
    unmount();
    withdraw();
    reset();
  }
});

test("declutter uses the measured plate width: two labels that only overlap by the estimate both show", () => {
  reset();
  // 20 canvas px per character: a 10-character plate is 232 x 64, aspect 3.6 (the estimate: 4.85).
  const realCreateElement = document.createElement;
  let measurements = 0;
  document.createElement = (() => ({
    style: {},
    getContext: () => ({
      measureText: (text: string) => {
        measurements++;
        return { width: text.length * 20 };
      },
    }),
  })) as unknown as typeof document.createElement;
  const fv = fakeViewport(TOP);
  const withdraw = setActiveViewport(fv.viewport);
  const { unmount } = mount();
  try {
    // Centres 85 screen px apart at 20 px tall: plates are 72.5 px wide, the estimates 97 px.
    const camera: BillboardCamera = { eye: TOP.eye, target: TOP.target, up: TOP.up, fovDeg: TOP.fovDeg };
    const pxPerUnit = projectToView(camera, 800, 600, [1, 0, 0])!.x - projectToView(camera, 800, 600, [0, 0, 0])!.x;
    const at = 85 / pxPerUnit;
    const off = SA.registerSceneAnnotations(
      {
        id: "width",
        lines: () => [
          { id: "a", from: [0, 0, 0], to: [1, 0, 0], label: "AAAAAAAAAA", labelAt: [0, 0, 0] },
          { id: "b", from: [0, 0, 0], to: [1, 0, 0], label: "BBBBBBBBBB", labelAt: [at, 0, 0] },
        ],
      },
      "test",
    );
    try {
      assert.equal(fv.rawLayer().size, 2, "the plates do not overlap");
      fv.setPose({ ...TOP });
      assert.equal(measurements, 2, "each text is measured once, not on every camera change");
    } finally {
      off();
    }
  } finally {
    unmount();
    withdraw();
    reset();
    document.createElement = realCreateElement;
  }
});
