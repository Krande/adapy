// react-arborist's <Tree> mounts its own DndProvider(HTML5Backend) whenever it is not given a
// `dndManager` prop (components/provider.js); the HTML5 backend's setup() throws "Cannot have
// two HTML5 backends at the same time" the moment a SECOND one tries to attach its listeners to
// the same root (window, by default) -- which is exactly what two independently-created Trees
// do. sharedDndManager.ts fixes it with one shared manager; these tests drive dnd-core's own
// registry (the exact mechanism `useDrag`/`useDrop` -- and so react-arborist's rows -- register
// through) to prove both the bug (without the fix) and the fix, without mounting a real Tree.

import assert from "node:assert/strict";
import { test, afterEach } from "node:test";

import type { DragDropManager, DropTarget } from "dnd-core";

await import("../fixtures/panelRealm");

const { createDragDropManager } = await import("dnd-core");
const { HTML5Backend } = await import("react-dnd-html5-backend");
const { sharedTreeDndManager } = await import("@/utils/dnd/sharedDndManager");

const stubTarget: DropTarget = { canDrop: () => true, hover: () => {}, drop: () => undefined };

/** Registers a drop target -- the same dnd-core call `useDrop` makes -- which bumps the
 *  manager's refCount from 0 to 1 and, on that transition, runs the backend's ONE-TIME
 *  setup() (dnd-core's DragDropManagerImpl.handleRefCountChange). */
function registerADropTarget(manager: DragDropManager): void {
  manager.getRegistry().addTarget("test", stubTarget);
}

// The HTML5 backend's "two backends" flag lives on the root element (window, by default) --
// a real global, shared across this whole process. Clear it after every test so one test's
// manager never fails (or passes) because of an earlier one's setup().
afterEach(() => {
  delete (globalThis.window as unknown as Record<string, unknown>).__isReactDndBackendSetUp;
});

test("two independently-created managers (what every Tree built before this fix): the SECOND one's setup() throws", () => {
  const a = createDragDropManager(HTML5Backend);
  const b = createDragDropManager(HTML5Backend);
  assert.doesNotThrow(() => registerADropTarget(a)); // the first Tree: fine on its own
  assert.throws(() => registerADropTarget(b), /Cannot have two HTML5 backends at the same time/);
});

test("sharedTreeDndManager is a module singleton: the same manager on every import", async () => {
  const again = await import("@/utils/dnd/sharedDndManager");
  assert.equal(again.sharedTreeDndManager, sharedTreeDndManager);
});

test("both Trees sharing sharedTreeDndManager: a second registration never throws (one backend, set up once)", () => {
  // Simulates TreeViewComponent's Scene tree AND SystemsTab's Systems tree both mounted at
  // once, each registering its own rows against the SAME manager -- react-arborist's `manager`
  // prop path (react-dnd's DndProvider, given an existing manager, never creates a backend of
  // its own: see DndProvider.js's getDndContextValue), so there is only ever the one backend,
  // set up exactly once no matter how many Trees use it.
  assert.doesNotThrow(() => {
    registerADropTarget(sharedTreeDndManager); // "TreeViewComponent"'s row
    registerADropTarget(sharedTreeDndManager); // "SystemsTab"'s row
  });
});

test("sharedTreeDndManager resolves from the SAME dnd-core/react-dnd-html5-backend copies react-arborist depends on (no duplicate install)", async () => {
  // If this worktree ever ended up with a SECOND copy of either package (a nested
  // node_modules under react-arborist, say), the singleton here and the backend
  // react-arborist's own TreeProvider creates would be two different classes entirely --
  // `manager instanceof` checks and the HTML5 backend's module-level "two backends" flag are
  // both per-copy -- and passing `dndManager` would not help at all. Resolve both package
  // entry points as Node itself would (from this file, and from inside react-arborist's own
  // package directory) and compare the real file each resolves to.
  const { createRequire } = await import("node:module");
  const requireHere = createRequire(import.meta.url);
  const arboristPkg = requireHere.resolve("react-arborist/package.json");
  const requireFromArborist = createRequire(arboristPkg);
  for (const pkg of ["dnd-core", "react-dnd-html5-backend"]) {
    assert.equal(requireFromArborist.resolve(pkg), requireHere.resolve(pkg), `one copy of ${pkg} in node_modules`);
  }
});
