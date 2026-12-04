// A plugin's own world-space 3D annotation lines with labels (registerSceneAnnotations): drawn
// in the cell-dimension look, carrying the scene's current recentring translation, never picked,
// redrawn on request and whenever `when()` flips. See src/utils/scene/sceneAnnotations.ts.

import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "three";

// Enough of a browser for CanvasTexture/document.createElement to not throw.
await import("../fixtures/panelRealm");

const SA = await import("@/utils/scene/sceneAnnotations");
const { useModelState } = await import("@/state/modelState");

const ROOT_NAME = "__scene_annotations__";
const TICKER_NAME = "__scene_annotations_ticker__";

function tick(scene: THREE.Scene): void {
  const ticker = scene.getObjectByName(TICKER_NAME) as THREE.Points | undefined;
  (ticker?.onBeforeRender as (() => void) | undefined)?.();
}

function mount(): { scene: THREE.Scene; unmount: () => void } {
  const scene = new THREE.Scene();
  const unmount = SA.mountSceneAnnotations(scene);
  return { scene, unmount };
}

/** A camera looking down +Z from the origin, far enough back that every label this file's own
 *  tests place sits comfortably in front of it. */
function straightCamera(z: number): THREE.PerspectiveCamera {
  const camera = new THREE.PerspectiveCamera(50, 1, 0.1, 10000);
  camera.position.set(0, 0, z);
  camera.lookAt(0, 0, 0);
  camera.updateMatrixWorld(true);
  return camera;
}

function mountWithCamera(camera: THREE.PerspectiveCamera): { scene: THREE.Scene; unmount: () => void } {
  const scene = new THREE.Scene();
  const unmount = SA.mountSceneAnnotations(scene, () => camera);
  return { scene, unmount };
}

function reset(): void {
  useModelState.setState({ translation: null });
}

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

test("colour and dash default; a labelled line gets a sprite at the midpoint unless labelAt says otherwise", () => {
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
      const sprites = group.children.filter((c) => c instanceof THREE.Sprite) as THREE.Sprite[];
      assert.equal(lines.length, 2);
      assert.equal(sprites.length, 2, "both lines are labelled");
      assert.ok(lines[0].material instanceof THREE.LineDashedMaterial, "dashed by default");
      assert.equal((lines[0].material as THREE.LineDashedMaterial).color.getHex(), 0x9ca3af, "default colour");
      assert.ok(lines[1].material instanceof THREE.LineBasicMaterial, "dashed: false honoured");
      assert.ok(!(lines[1].material instanceof THREE.LineDashedMaterial));
      assert.equal((lines[1].material as THREE.LineBasicMaterial).color.getHex(), 0xff0000);
      assert.deepEqual(sprites[0].position.toArray(), [5, 0, 0], "the line's own midpoint");
      assert.deepEqual(sprites[1].position.toArray(), [5, 5, 5], "labelAt wins over the midpoint");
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
        assert.notEqual(cone.raycast, THREE.Object3D.prototype.raycast, "overridden to a no-op, same as the line and its label");
        assert.equal(cone.userData.__excludeFromFit, true);
      }
      // The "end" line runs from [0,0,0] to [0,1,0] along +Y: its cone tip sits just short of
      // the endpoint, pointing further out along the same direction (the cellDimensions.ts look).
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

test("lines and labels never intercept a pick", () => {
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

// Labels shrink with camera distance (world-space size) and decluttering hides the
// lower-priority one of two that still overlap once sized -- see utils/scene/labelDeclutter.ts
// for the maths this exercises end to end, through the real camera/sprite plumbing.

test("a label farther from the camera is drawn smaller (world-space size, not a fixed on-screen one)", () => {
  reset();
  const near = straightCamera(20);
  const { scene, unmount } = mountWithCamera(near);
  try {
    const off = SA.registerSceneAnnotations(
      { id: "h", lines: () => [{ id: "l1", from: [0, 0, 0], to: [1, 0, 0], label: "near" }] },
      "test",
    );
    try {
      const sprite = (scene.getObjectByName("__scene_annotation__h") as THREE.Group).children.find(
        (c) => c instanceof THREE.Sprite,
      ) as THREE.Sprite;
      const nearHeight = sprite.scale.y;
      // Pull the camera much farther back and let the ticker's own throttled pass catch up --
      // the real path a camera move takes (`mountSceneAnnotations`'s own `maybeUpdateLabelLayout`).
      near.position.set(0, 0, 2000);
      near.updateMatrixWorld(true);
      tick(scene);
      assert.ok(sprite.scale.y > nearHeight, `label grew from ${nearHeight} to ${sprite.scale.y} as the camera pulled back`);
      // Still shrinks relative to the much bigger distance (the "even if they get very small"
      // trade-off this behaviour accepts) -- the SCREEN size (world height / distance) fell.
      assert.ok(sprite.scale.y / 2000 < nearHeight / 20, "screen-space size fell even though the world size grew");
    } finally {
      off();
    }
  } finally {
    unmount();
    reset();
  }
});

test("two labels that project to the same spot on screen -- the lower-priority one (spacing) is hidden, the line's own survives", () => {
  reset();
  const camera = straightCamera(50);
  const { scene, unmount } = mountWithCamera(camera);
  try {
    const off = SA.registerSceneAnnotations(
      {
        id: "i",
        lines: () => [
          { id: "line", from: [0, 0, 0], to: [1, 0, 0], label: "X1", labelAt: [5, 0, 0], priority: 2 },
          { id: "spacing", from: [0, 1, 0], to: [1, 1, 0], label: "4m", labelAt: [5, 0, 0], priority: 1 },
        ],
      },
      "test",
    );
    try {
      const group = scene.getObjectByName("__scene_annotation__i") as THREE.Group;
      const sprites = group.children.filter((c) => c instanceof THREE.Sprite) as THREE.Sprite[];
      assert.equal(sprites.length, 2);
      // Both sit at the exact same world point: `buildLine` draws the two lines' own sprites in
      // `lines()`'s own order, so sprites[0] is "line"'s (priority 2) and sprites[1] "spacing"'s
      // (priority 1).
      assert.equal(sprites[0].visible, true, "the higher-priority (line) label stays visible");
      assert.equal(sprites[1].visible, false, "the lower-priority (spacing) label at the same spot is hidden");
    } finally {
      off();
    }
  } finally {
    unmount();
    reset();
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
  unmount();
  assert.equal(scene.getObjectByName(ROOT_NAME), undefined);
  assert.equal(scene.getObjectByName(TICKER_NAME), undefined);
  off(); // already unmounted: a no-op (registered.get === entry still true, but root is null)
});
