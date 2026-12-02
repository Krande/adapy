/**
 * One shared react-dnd `DragDropManager`, for every `react-arborist` `<Tree>` in core.
 *
 * `<Tree>` mounts its OWN `DndProvider(HTML5Backend)` internally whenever it is not given a
 * `dndManager` prop (react-arborist's `TreeProvider`, `components/provider.js`) -- harmless with
 * one tree on screen, but the HTML5 backend attaches its native drag listeners to `window` once
 * per manager, and a second one throws "Cannot have two HTML5 backends at the same time" the
 * moment two Trees are mounted together (core's own model tree and the asset browser's systems
 * tree, both at once in the full layout). Passing this one manager -- created once, as a module
 * singleton, from the exact `dnd-core` + `react-dnd-html5-backend` copies `react-arborist` itself
 * depends on -- makes every Tree share the one backend instead.
 */

import { createDragDropManager, type DragDropManager } from "dnd-core";
import { HTML5Backend } from "react-dnd-html5-backend";

/** The one shared manager, built once at module load. Safe with no DOM (`node --test`): the
 *  backend reads `window`/`document` lazily, through getters, only once a `<Tree>` actually
 *  mounts its `DndProvider` -- construction here touches neither. */
export const sharedTreeDndManager: DragDropManager = createDragDropManager(HTML5Backend);
