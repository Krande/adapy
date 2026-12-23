// A GROUP MODEL: several nodes of one published subject in the scene as ONE model (the server's
// `POST /assets/build` with `nodes`, `ada/assets/parts.py`) -- how a saved group's load brings its
// members in, instead of one download and one model per member.
//
// WHAT STAYS TRUE OF EACH PART. A part is still the published node it is: its row in the Scene tree
// carries the source name that node has when it is loaded by itself (`assetSourceName`), so whatever
// asks "which model is this row in" (`modelRootOf`) or walks the models (`modelRoots`) gets the part,
// and a saved group, a download or an attribute lookup names the same node either way.
//
// WHAT DOES NOT. The SCENE holds one model, under the group's name and with ids of its own. So a
// part's name and its elements' ids in its own GLB (what a clash run stores) are translated to the
// scene's where the scene is asked for something: `holderOf`, `sceneTargets`, `ownElementId`.
//
// The GLB says all this itself (`ada_parts` in its scene extras), so it holds however it is loaded.
// Types only are imported, so this runs under `node --test`.

import type { NodeRef } from "@/assets/delivery";
import type { TreeNodeData } from "@/components/tree_view/CustomNode";

const PREFIX = "assets:group/";

export const isGroupSource = (sourceName: string | null | undefined): boolean => !!sourceName?.startsWith(PREFIX);

/** The scene name of the model holding `nodes` of `ref`'s subject: the same for the same set, so a
 *  second load of it is found in the scene and a reload restores its view. Not a node's name
 *  (`parseAssetSourceName` refuses it). */
export function groupSourceName(ref: NodeRef, nodes: Iterable<string>): string {
  // FNV-1a over two lanes: synchronous, and 64 bits wide.
  const text = [...new Set(nodes)].sort().join("\n");
  let a = 0x811c9dc5;
  let b = 0x050c5d1f;
  for (let i = 0; i < text.length; i++) {
    const c = text.charCodeAt(i);
    a = Math.imul(a ^ c, 0x01000193) >>> 0;
    b = Math.imul(b ^ c, 0x01000193) >>> 0;
  }
  const hash = a.toString(16).padStart(8, "0") + b.toString(16).padStart(8, "0");
  return `${PREFIX}${ref.provider}/${ref.collection}/${ref.subject}@${ref.revision}/${hash}`;
}

/** The subject a group model's parts are of, from its scene name; null for any other name. */
export function groupSubjectRef(sourceName: string): NodeRef | null {
  const m = /^assets:group\/([^/]+)\/([^/]+)\/([^/@]+)@([^/]+)\/[^/]+$/.exec(sourceName);
  return m ? { provider: m[1], collection: m[2], subject: m[3], revision: m[4] } : null;
}

export interface GroupPart {
  /** The node's own source name. */
  readonly sourceName: string;
  readonly node: string;
  /** Its row in the merged tree, by element id. */
  readonly row: string;
  /** Element id in the merged model -> the element's id in the node's own GLB. */
  readonly ids: ReadonlyMap<string, string>;
}

const partsBySource = new Map<string, readonly GroupPart[]>();
const labelsBySource = new Map<string, ReadonlyMap<string, string>>();

/** What the parts of the model about to load under `sourceName` are called, by node: a saved group
 *  finds a member by the name it was stored under. */
export function nameGroupParts(sourceName: string, labels: ReadonlyMap<string, string>): void {
  labelsBySource.set(sourceName, labels);
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

/** The parts a GLB's scene extras name, remembered for the model loaded under `sourceName`. Null
 *  for any other GLB. */
export function readGroupParts(extras: Record<string, unknown>, sourceName: string | undefined): readonly GroupPart[] | null {
  const doc = extras.ada_parts;
  if (!sourceName || !isGroupSource(sourceName) || !isRecord(doc) || !Array.isArray(doc.parts)) return null;
  const subject = String(doc.subject);
  const base = `assets:${doc.provider}/${doc.collection}/${subject}@${doc.revision}`;
  const parts = doc.parts.filter(isRecord).map((p): GroupPart => {
    const node = String(p.node);
    const ids = isRecord(p.ids) ? Object.entries(p.ids).map(([k, v]) => [k, String(v)] as const) : [];
    return { sourceName: node === subject ? base : `${base}#${node}`, node, row: String(p.row), ids: new Map(ids) };
  });
  partsBySource.set(sourceName, parts);
  return parts;
}

/** Mark each part's row in the tree just built from its GLB: its source name, what it is called,
 *  and its elements' own ids. */
export function markGroupParts(root: TreeNodeData, sourceName: string, parts: readonly GroupPart[]): void {
  const rows = new Map<string, TreeNodeData>();
  const stack = [root];
  for (let row = stack.pop(); row; row = stack.pop()) {
    if (row.rangeId != null) rows.set(String(row.rangeId), row);
    for (const child of row.children ?? []) stack.push(child);
  }
  const labels = labelsBySource.get(sourceName);
  for (const part of parts) {
    const row = rows.get(part.row);
    if (!row) continue;
    row.source_name = part.sourceName;
    row.top_name = labels?.get(part.node) || row.name;
    for (const [id, own] of part.ids) {
      const element = rows.get(id);
      if (element) element.own_id = own;
    }
  }
}

/** The loaded models' root rows, a group model's parts in its place: what code that treats each
 *  published node as a model walks. (`container.children` is what the SCENE holds.) */
export function modelRoots(container: TreeNodeData | null | undefined): TreeNodeData[] {
  const out: TreeNodeData[] = [];
  for (const model of container?.children ?? []) {
    if (!isGroupSource(model.source_name)) {
      out.push(model);
      continue;
    }
    // Pre-order, in tree order; a part is never inside another.
    const stack = [...(model.children ?? [])].reverse();
    for (let row = stack.pop(); row; row = stack.pop()) {
      if (row.source_name) out.push(row);
      else for (let i = (row.children ?? []).length - 1; i >= 0; i--) stack.push(row.children[i]);
    }
  }
  return out;
}

/** An element row's id in its own node's GLB -- its draw-range id, except in a group model. */
export const ownElementId = (row: TreeNodeData): string => row.own_id ?? String(row.rangeId);

/** The published nodes and files on screen: `live` (the scene's models) with a group model's parts
 *  in its place. */
export function sourcesInScene(live: Iterable<string>): string[] {
  const out = new Set<string>();
  for (const name of live) {
    if (!isGroupSource(name)) out.add(name);
    else for (const part of partsBySource.get(name) ?? []) out.add(part.sourceName);
  }
  return [...out];
}

/** The scene's model that `sourceName` is in: itself, or the group model it is a part of. */
export function holderOf(sourceName: string, live: Iterable<string>): string {
  let holder: string | null = null;
  for (const name of live) {
    if (name === sourceName) return name;
    if (!holder && isGroupSource(name) && partsBySource.get(name)?.some((p) => p.sourceName === sourceName)) holder = name;
  }
  return holder ?? sourceName;
}

/** `targets` (elements by their own ids, per published node) as the scene's models and ids: a group
 *  model's parts become one target, whose `keep` is all of theirs. */
export function sceneTargets(
  targets: readonly { readonly sourceName: string; readonly keep: ReadonlySet<string> }[],
  live: Iterable<string>,
): { sourceName: string; keep: Set<string> }[] {
  const names = [...live];
  const out = new Map<string, Set<string>>();
  for (const { sourceName, keep } of targets) {
    const holder = holderOf(sourceName, names);
    let ids = out.get(holder);
    if (!ids) out.set(holder, (ids = new Set()));
    const part = holder === sourceName ? null : partsBySource.get(holder)?.find((p) => p.sourceName === sourceName);
    if (!part) for (const id of keep) ids.add(id);
    else if (keep.size) for (const [id, own] of part.ids) if (keep.has(own)) ids.add(id);
  }
  return [...out].map(([sourceName, keep]) => ({ sourceName, keep }));
}
