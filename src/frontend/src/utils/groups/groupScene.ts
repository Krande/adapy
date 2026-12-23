// Saved groups against the LIVE scene: capture the current selection as members, and select a
// group's members again in whatever is loaded now. The matching itself is pure
// (`./savedGroups`); this file only reads the stores and paints the selection.

import type { TreeNodeData } from "@/components/tree_view/CustomNode";
import { useAssetBrowserStore } from "@/state/assetBrowserStore";
import { useObjectInfoStore } from "@/state/objectInfoStore";
import { useTreeViewStore } from "@/state/treeViewStore";
import { requestRender } from "@/state/perfStore";

import { elementPath, modelRootOf, sceneModelOf } from "@/utils/export/selectionExport";
import { buildTreeIndices, type TreeIndices } from "@/utils/tree_view/treeGraph";
import { activeViewport, type ObjectRef } from "@/viewport/api/viewportApi";

import { isGroupSource, modelRoots, ownElementId } from "./groupModel";
import { documentOf } from "./groupSourceLoad";
import {
  collapseSelectedRows,
  geometryRowsUnder,
  groupScenePartsOf,
  membersForPickedRows,
  membersForRows,
  resolveMembers,
  rootMatchesTarget,
  rowsOutside,
  targetForSource,
  type CapturedMembers,
  type GroupMember,
  type GroupMemberTarget,
  type GroupScenePart,
  type SavedGroup,
} from "./savedGroups";

let cachedRoot: TreeNodeData | null = null;
let cachedIndices: TreeIndices | null = null;

function indices(): TreeIndices | null {
  const root = useTreeViewStore.getState().treeData;
  if (!root) return null;
  if (root !== cachedRoot || !cachedIndices) {
    cachedIndices = buildTreeIndices(root);
    cachedRoot = root;
  }
  return cachedIndices;
}

/** A row that draws geometry of its own, as the viewport knows it. */
const refOf = (row: TreeNodeData): ObjectRef => ({ model: row.model_key as string, id: String(row.rangeId), node: row.node_name });

/** Make `refs` the selection on the viewport on screen (or add them to it), as one undo entry
 *  (Ctrl+Z / Ctrl+Y). Returns how many objects were selected. */
function select(refs: readonly ObjectRef[], add = false): number {
  return activeViewport()?.setSelection(refs, { add }) ?? 0;
}

/** The tree rows behind every selected object, by the unique `(model key, object id)`. */
function selectedRowIds(): Set<string> {
  const tv = useTreeViewStore.getState();
  const ids = new Set<string>();
  for (const ref of activeViewport()?.selection() ?? []) {
    const row = tv.findNodeByRangeId(ref.model, ref.id);
    if (row) ids.add(row.id);
  }
  return ids;
}

/** Objects NOT taken from the selection -- e.g. what a selection box takes on the viewport on
 *  screen -- as group members, folded up to whole levels exactly as `captureSelection` folds a
 *  selection. `refs` is read once and no ref is kept (a viewport may yield one over and over). */
export function captureObjects(refs: Iterable<ObjectRef>): CapturedMembers & { readonly reason: string | null } {
  const idx = indices();
  if (!idx) return { members: [], skipped: [], reason: "The scene tree is not built yet." };
  const tv = useTreeViewStore.getState();
  const ids = new Set<string>();
  for (const ref of refs) {
    const row = tv.findNodeByRangeId(ref.model, ref.id);
    if (row) ids.add(row.id);
  }
  if (ids.size === 0) {
    return { members: [], skipped: [], reason: "Nothing in the box resolves to a row in the scene tree." };
  }
  const captured = membersForRows(collapseSelectedRows(ids, idx), idx, useAssetBrowserStore.getState().loaded);
  return {
    ...captured,
    reason: captured.members.length ? null : "Nothing in the box belongs to a model loaded from storage.",
  };
}

/** How many draw ranges are selected -- what "Group selection…" is enabled by. */
export function selectedRangeCount(selected: ReadonlyMap<unknown, ReadonlySet<string>>): number {
  let n = 0;
  for (const ranges of selected.values()) n += ranges.size;
  return n;
}

/** The current selection as group members, folded up to whole levels. */
export function captureSelection(): CapturedMembers & { readonly reason: string | null } {
  const idx = indices();
  if (!idx) return { members: [], skipped: [], reason: "The scene tree is not built yet." };
  const ids = selectedRowIds();
  if (ids.size === 0) {
    return { members: [], skipped: [], reason: "Nothing selected resolves to a row in the scene tree." };
  }
  const rows = collapseSelectedRows(ids, idx);
  return withReason(membersForRows(rows, idx, useAssetBrowserStore.getState().loaded));
}

function withReason(captured: CapturedMembers): CapturedMembers & { readonly reason: string | null } {
  return {
    ...captured,
    reason: captured.members.length ? null : "None of the selected objects belongs to a model loaded from storage.",
  };
}

/** Tree rows as picked (the Scene menu's rows: levels, leaves or model roots) as group members,
 *  folded up to whole levels exactly as `captureSelection` folds a selection. */
export function captureRows(rows: readonly TreeNodeData[]): CapturedMembers & { readonly reason: string | null } {
  const idx = indices();
  if (!idx) return { members: [], skipped: [], reason: "The scene tree is not built yet." };
  const captured = membersForPickedRows(rows, idx, useAssetBrowserStore.getState().loaded);
  if (captured.members.length === 0 && captured.skipped.length === 0) {
    return { ...captured, reason: "Nothing under the selection is drawn in the scene." };
  }
  return withReason(captured);
}

export interface GroupSelectionOutcome {
  /** Draw ranges selected. */
  readonly ranges: number;
  readonly notLoaded: readonly GroupMember[];
  readonly notFound: readonly GroupMember[];
}

/** The loaded models `members` are in now, each with the element ids under them (`groupScenePartsOf`). */
export function groupSceneParts(members: readonly GroupMember[]): {
  readonly parts: GroupScenePart[];
  readonly notLoaded: readonly GroupMember[];
  readonly notFound: readonly GroupMember[];
} {
  const idx = indices();
  if (!idx) return { parts: [], notLoaded: [...members], notFound: [] };
  return groupScenePartsOf(members, idx, useAssetBrowserStore.getState().loaded);
}

/** Select elements by WHICH MODEL (a member target) and element id (draw-range key), across models
 *  -- a group clash's members, whose names may repeat from one model to the next. Returns how many
 *  draw ranges were selected. */
export function selectModelElements(refs: readonly { readonly source: GroupMemberTarget; readonly element: string }[], label: string): number {
  const idx = indices();
  if (!idx) return 0;
  const loaded = useAssetBrowserStore.getState().loaded;
  const roots = modelRoots(idx.root);
  const byRoot = new Map<string, Map<string, TreeNodeData[]>>();
  const rowsOf = (root: TreeNodeData) => {
    let m = byRoot.get(root.id);
    if (!m) {
      m = new Map();
      for (const row of geometryRowsUnder([root])) {
        const list = m.get(ownElementId(row));
        if (list) list.push(row);
        else m.set(ownElementId(row), [row]);
      }
      byRoot.set(root.id, m);
    }
    return m;
  };
  const wanted: ObjectRef[] = [];
  for (const { source, element } of refs) {
    for (const root of roots) {
      if (!rootMatchesTarget(root, source, loaded)) continue;
      for (const row of rowsOf(root).get(element) ?? []) {
        if (row.rangeId == null || !row.node_name || !row.model_key) continue;
        wanted.push(refOf(row));
      }
    }
  }
  const selected = select(wanted);
  useObjectInfoStore.getState().setName(selected ? label : "");
  requestRender();
  return selected;
}

/** Select draw ranges by the LOADED SOURCE they are in and their element id (draw-range key) -- a
 *  convex-contact run's members, already mapped to what is loaded (`clashContactPlan`). Returns how
 *  many draw ranges were selected. */
export function selectSourceElements(refs: readonly { readonly sourceName: string; readonly element: string }[], label: string): number {
  const idx = indices();
  if (!idx) return 0;
  const wanted = new Map<string, Set<string>>();
  for (const { sourceName, element } of refs) {
    let set = wanted.get(sourceName);
    if (!set) wanted.set(sourceName, (set = new Set()));
    set.add(element);
  }
  const found: ObjectRef[] = [];
  for (const root of modelRoots(idx.root)) {
    const elements = root.source_name ? wanted.get(root.source_name) : undefined;
    if (!elements) continue;
    for (const row of geometryRowsUnder([root])) {
      if (row.rangeId == null || !row.node_name || !row.model_key || !elements.has(ownElementId(row))) continue;
      found.push(refOf(row));
    }
  }
  const selected = select(found);
  useObjectInfoStore.getState().setName(selected ? label : "");
  requestRender();
  return selected;
}

/** Select the elements NAMED one of `names` in every loaded model -- a system's members, related
 *  elements -- by full name, whatever model they were loaded in; with `add`, on top of the current
 *  selection rather than instead of it. An element with geometry of its own is selected alone; a
 *  level without is its subtree. Returns how many draw ranges were selected. */
export function selectNamedElements(names: ReadonlySet<string>, label: string, add = false): number {
  const idx = indices();
  if (!idx || names.size === 0) return 0;
  const hits: TreeNodeData[] = [];
  const stack: TreeNodeData[] = [...(idx.root.children ?? [])];
  while (stack.length) {
    const row = stack.pop()!;
    if (names.has(row.name)) hits.push(row);
    else for (const child of row.children ?? []) stack.push(child);
  }
  const found: ObjectRef[] = [];
  // A named element that draws geometry of its own is that geometry: a deck plate is the plate,
  // not every opening and fitting nested under it. A level that draws nothing itself (an
  // opening, a run) is what is under it.
  const own = hits.filter((r) => r.rangeId != null && r.node_name && r.model_key);
  const levels = hits.filter((r) => !(r.rangeId != null && r.node_name && r.model_key));
  for (const row of [...own, ...geometryRowsUnder(levels)]) {
    if (row.rangeId == null || !row.node_name || !row.model_key) continue;
    found.push(refOf(row));
  }
  const selected = add ? (found.length ? select(found, true) : 0) : select(found);
  if (!add) useObjectInfoStore.getState().setName(selected ? label : "");
  requestRender();
  return selected;
}

/** The loaded model of `target` and its rows NAMED one of `names`, anywhere below its root -- a
 *  selection box's members, by full name, in the model of their whole site. Null while no such
 *  model's tree is built. */
export function namedRowsInModel(
  target: GroupMemberTarget,
  names: ReadonlySet<string>,
): { readonly root: TreeNodeData; readonly rows: TreeNodeData[] } | null {
  const idx = indices();
  if (!idx) return null;
  const root = modelRoots(idx.root).find((r) => rootMatchesTarget(r, target, useAssetBrowserStore.getState().loaded));
  if (!root) return null;
  const rows: TreeNodeData[] = [];
  const stack: TreeNodeData[] = [root];
  while (stack.length) {
    const row = stack.pop()!;
    if (names.has(row.name)) rows.push(row);
    else for (const child of row.children ?? []) stack.push(child);
  }
  return { root, rows };
}

let selectedSavedGroup: { readonly id: string; readonly label: string } | null = null;

/** The saved group the selection is, while the selection is still the one `selectSavedGroup` made
 *  (the panel's name is still the group's): what `SelectionSnapshot.group_id` reports. */
export function savedGroupOfSelection(name: string | null): string | undefined {
  return selectedSavedGroup && name === selectedSavedGroup.label ? selectedSavedGroup.id : undefined;
}

/** Select every member of `group` that is in the scene now, all models together. */
export function selectSavedGroup(group: SavedGroup): GroupSelectionOutcome {
  const idx = indices();
  if (!idx) return { ranges: 0, notLoaded: [...group.members], notFound: [] };
  const { rows, notLoaded, notFound } = resolveMembers(group.members, idx, useAssetBrowserStore.getState().loaded);

  const found: ObjectRef[] = [];
  for (const row of geometryRowsUnder(rows)) {
    if (row.rangeId == null || !row.node_name || !row.model_key) continue;
    found.push(refOf(row));
  }

  // One selection for every member across every model: selecting per member would leave only the
  // last model selected.
  const selected = select(found);
  const info = useObjectInfoStore.getState();
  const label = selected ? `Group: ${group.name}` : "";
  info.setName(label);
  // While the selection is this group (the panel's name says so), sections know which group it is.
  selectedSavedGroup = selected ? { id: group.id, label } : null;
  // No single tree row stands for a group; a stale level id would let the panel claim one.
  info.setSelectedNodeId(rows.length === 1 ? rows[0].id : null);
  requestRender();
  return { ranges: selected, notLoaded, notFound };
}

/** How long a model that was just loaded is waited for in the scene tree: the tree is built after
 *  the model arrives (on the viewport without a three.js scene, after the load call returned). */
const TREE_WAIT_MS = 20_000;
const TREE_POLL_MS = 250;

function rootOfSource(sourceName: string): TreeNodeData | null {
  return (indices()?.root.children ?? []).find((r) => r.source_name === sourceName) ?? null;
}

/** Resolves true once every model loaded under `sourceNames` has its root row in the scene tree;
 *  false when `waitMs` passed first. */
export async function whenSourcesInTree(sourceNames: readonly string[], waitMs = TREE_WAIT_MS): Promise<boolean> {
  for (let waited = 0; ; waited += TREE_POLL_MS) {
    if (sourceNames.every((n) => rootOfSource(n))) return true;
    if (waited >= waitMs) return false;
    await new Promise((r) => setTimeout(r, TREE_POLL_MS));
  }
}

/** Hide everything in the model loaded under `sourceName` that is not one of `members` (their
 *  rows, subtrees included): a document that can only be loaded whole then shows only the members,
 *  the tree marks the rest hidden, and it is one "show" away there. One undo step, on whichever
 *  viewport is on screen. Resolves how many objects were hidden; rejects, with nothing hidden, when
 *  the model's tree did not arrive or none of the members is in it. `reveal`: the model was in the
 *  scene already, so the members themselves may be hidden and are shown. */
export async function showOnlyMembers(sourceName: string, members: readonly GroupMember[], reveal = false): Promise<number> {
  if (!(await whenSourcesInTree([sourceName]))) {
    throw new Error("its scene tree was not built in time, so nothing was hidden");
  }
  const idx = indices();
  const root = rootOfSource(sourceName);
  if (!idx || !root) return 0;
  const { rows } = resolveMembers(members, idx, useAssetBrowserStore.getState().loaded);
  const mine = rows.filter((r) => modelRootOf(r, idx)?.id === root.id);
  if (!mine.length) throw new Error("none of the group's members was found in it, so nothing was hidden");
  const drawn = (list: readonly TreeNodeData[]) => list.filter((r) => r.rangeId != null && !!r.node_name && !!r.model_key).map(refOf);
  if (reveal) activeViewport()?.show(drawn(geometryRowsUnder(mine)));
  const refs = drawn(rowsOutside(root, mine));
  if (refs.length) {
    activeViewport()?.hide(refs);
    requestRender();
  }
  return refs.length;
}

/** The scene name of `target`'s model, when that very model (not a node below it) is loaded. */
export function loadedModelOf(target: GroupMemberTarget): string | null {
  const loaded = useAssetBrowserStore.getState().loaded;
  return (indices()?.root.children ?? []).find((r) => rootMatchesTarget(r, target, loaded))?.source_name ?? null;
}

/** The loaded models that are EXTRACTS of a document `members` come from -- nodes below its top, by
 *  themselves or as one group model -- and draw nothing but `members`. */
export function memberExtracts(members: readonly GroupMember[]): string[] {
  const idx = indices();
  if (!idx) return [];
  const loaded = useAssetBrowserStore.getState().loaded;
  const mine = new Set(geometryRowsUnder(resolveMembers(members, idx, loaded).rows).map((r) => r.id));
  return (idx.root.children ?? [])
    .filter((model) => {
      if (!model.source_name?.startsWith("assets:")) return false;
      if (members.some((m) => rootMatchesTarget(model, documentOf(m.target), loaded))) return false;
      const drawn = geometryRowsUnder([model]);
      return drawn.length > 0 && drawn.every((r) => mine.has(r.id));
    })
    .map((model) => model.source_name as string);
}

/** The names of a node loaded as part of a group model, from below the top of its document down to
 *  the node itself: how it is found in the whole document. Null where the scene does not say. */
export function nodePathInScene(target: GroupMemberTarget): string[] | null {
  const idx = indices();
  if (!idx) return null;
  const loaded = useAssetBrowserStore.getState().loaded;
  const row = modelRoots(idx.root).find((r) => rootMatchesTarget(r, target, loaded));
  const model = row ? sceneModelOf(row, idx) : null;
  if (!row || !model || model.id === row.id) return null;
  // Not the first name: that row is the document's own top, which no member's path has.
  const path = elementPath(row, model, idx).slice(1);
  return path.length ? path : null;
}

/** What is extracted, for a row of the scene: the published node its model was loaded at, when that
 *  is below its document's top; null for a whole document, a file, or anything not published. */
export function extractAt(row: TreeNodeData): { readonly target: Extract<GroupMemberTarget, { kind: "node" }>; readonly model: TreeNodeData } | null {
  const idx = indices();
  const model = idx ? sceneModelOf(row, idx) : null;
  if (!idx || !model) return null;
  // A level above a group model's parts is of the same document as they are.
  const root = isGroupSource(model.source_name) ? (modelRoots({ ...idx.root, children: [model] })[0] ?? null) : modelRootOf(row, idx);
  const target = root?.source_name ? targetForSource(root.source_name, useAssetBrowserStore.getState().loaded) : null;
  return target?.kind === "node" && target.node ? { target, model } : null;
}
