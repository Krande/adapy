// "Load source model": the whole documents a saved group's members are extracted from, in the scene
// with everything but the members hidden -- the rest of the model is then one "show" away. The
// other way round from "Load into scene" (`./groupLoadRun`), which brings in the members alone.
//
// Store-free and network-free (`SourceLoadEnv`), so it runs under `node --test` against fakes;
// `./groupLoad` assembles the live environment.
//
// THE EXTRACT GOES ONLY WHEN THE SOURCE HAS TAKEN ITS PLACE. The members' own models are unloaded,
// since the source draws them too -- but not before the source is in and the members were found in
// it. Where that fails the extract stays, and nothing of the source is hidden.

import { LoadCancelled } from "@/assets/delivery";

import type { GroupLoadOutcome } from "./groupLoadRun";
import type { GroupSelectionOutcome } from "./groupScene";
import type { GroupMember, GroupMemberTarget, SavedGroup } from "./savedGroups";

/** One document members are extracted from: a published subject (never a node below it) or a file. */
export interface SourceDocument {
  readonly key: string;
  readonly target: GroupMemberTarget;
  readonly members: readonly GroupMember[];
}

/** The document `t` is in: the subject for a node of it, a file itself. */
export function documentOf(t: GroupMemberTarget): GroupMemberTarget {
  return t.kind === "node" ? { ...t, node: null } : t;
}

/** The documents `members` come from, in first-seen order. Two revisions of one subject are one
 *  document, at the first member's: the scene holds a subject once, and members are found by name. */
export function sourceDocuments(members: readonly GroupMember[]): SourceDocument[] {
  const out = new Map<string, { key: string; target: GroupMemberTarget; members: GroupMember[] }>();
  for (const m of members) {
    const t = m.target;
    const key = t.kind === "file" ? `file:${t.source_key}` : `node:${t.provider}/${t.collection}/${t.subject}`;
    const entry = out.get(key);
    if (entry) entry.members.push(m);
    else out.set(key, { key, target: documentOf(t), members: [m] });
  }
  return [...out.values()];
}

/** `m` as a member of its whole document. A node stored as a whole model says nothing of its name
 *  there: `named` supplies it (and the names above it, as far as known). Null when it is not known. */
export function memberInDocument(m: GroupMember, named?: readonly string[] | null): GroupMember | null {
  const target = documentOf(m.target);
  if (m.element !== null) return { target, element: m.element, path: m.path };
  if (m.target.kind === "file" || !m.target.node || m.target.node === m.target.subject) return { target, element: null, path: [] };
  return named?.length ? { target, element: named[named.length - 1], path: named } : null;
}

export interface SourceLoadEnv {
  /** Each member as one of its whole document (`memberInDocument`); null where its name there is
   *  not known. */
  inDocument(members: readonly GroupMember[]): Promise<readonly (GroupMember | null)[]>;
  /** The scene name of the document when it is loaded whole already; null when it is not. */
  loadedAs(target: GroupMemberTarget): string | null;
  loadWhole(target: GroupMemberTarget): Promise<string | null>;
  /** Show `members` of the model loaded under `sourceName` and hide the rest of it. Resolves how
   *  many objects it hid; rejects, with nothing hidden, when none of the members is in it. */
  showOnly(sourceName: string, members: readonly GroupMember[]): Promise<number>;
  /** The loaded models that hold nothing but `members`, drawn from a document of theirs. */
  extracts(members: readonly GroupMember[]): readonly string[];
  unload(sourceName: string): Promise<void>;
  select(group: SavedGroup): GroupSelectionOutcome;
  sceneEmpty(): boolean;
  holdCamera(): Promise<() => void>;
  frameSelection(): void;
  onStage?(stage: string): void;
  reasonFor?(e: unknown): string;
}

export async function runSourceLoad(group: SavedGroup, env: SourceLoadEnv): Promise<GroupLoadOutcome> {
  const reasonFor = env.reasonFor ?? ((e: unknown) => (e instanceof Error ? e.message : String(e)));
  const documents = sourceDocuments(group.members);
  const wasEmpty = env.sceneEmpty();
  const release = await env.holdCamera();
  const failed: { source: string; members: readonly GroupMember[]; reason: string }[] = [];
  const found: GroupMember[] = [];
  let loaded = 0;
  let already = 0;
  let hidden = 0;
  let cancelled = false;
  try {
    for (const doc of documents) {
      env.onStage?.(documents.length > 1 ? `loading source model ${documents.indexOf(doc) + 1} of ${documents.length}` : "loading the source model");
      const inside = await env.inDocument(doc.members);
      const members = inside.filter((m): m is GroupMember => m !== null);
      const unnamed = doc.members.filter((_, i) => inside[i] === null);
      if (unnamed.length) failed.push({ source: doc.key, members: unnamed, reason: "its name in the source model is not known" });
      if (!members.length) continue;
      const extracts = env.extracts(doc.members);
      try {
        let name = env.loadedAs(doc.target);
        if (name) already += 1;
        else {
          name = await env.loadWhole(doc.target);
          if (!name) throw new Error("the source model has nothing to draw");
          loaded += 1;
        }
        if (members.every((m) => m.element !== null)) hidden += await env.showOnly(name, members);
      } catch (e) {
        if (e instanceof LoadCancelled) {
          cancelled = true;
          break;
        }
        failed.push({ source: doc.key, members, reason: reasonFor(e) });
        continue;
      }
      found.push(...members);
      // A member that is not known by name in the source is only in its extract: that one stays.
      if (!unnamed.length) for (const name of extracts) await env.unload(name);
    }
  } finally {
    release();
  }
  const selection = env.select(found.length ? { ...group, members: found } : group);
  const framed = wasEmpty && !cancelled && loaded > 0 && selection.ranges > 0;
  if (framed) env.frameSelection();
  return { loaded, already, hidden, failed, selection, framed };
}
