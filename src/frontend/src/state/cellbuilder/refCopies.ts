/**
 * Which rows are which, after rows were added to a plugin's lists.
 *
 * A duplicate can copy the same row twice over: a plugin's duplicate rider copies the rows of a copied
 * space, and the provider's own `duplicate` copies the rows that are selected. Neither says which rows
 * it covers, so it is read off the refs the provider projects before and after. A ref's key cannot
 * settle that: it may be the row's position in its list, which moves when a row is put in before it.
 *
 * Owns: following refs through such a change (`followRefs`), and telling which of the refs on a space
 * already have their copy on the copied space (`pairSpaceCopies`). Pure: no store, no provider.
 */

import type {BuilderRef} from "./refsSlice";

const boxOf = (r: BuilderRef): string => JSON.stringify([r.kindLabel, r.origin, r.size]);
const rowOf = (r: BuilderRef): string => JSON.stringify([r.name, r.structure ?? null, boxOf(r)]);
const rowOnSpace = (r: BuilderRef): string => JSON.stringify([r.space ?? null, rowOf(r)]);

/** Match `from` with `to` one to one wherever `same` agrees, the first with the first, taking the
 *  matched ones out of both. */
function take(from: Set<BuilderRef>, to: Set<BuilderRef>, same: (r: BuilderRef) => string, matched: (a: BuilderRef, b: BuilderRef) => void): void {
  const waiting = new Map<string, BuilderRef[]>();
  for (const b of to) {
    const key = same(b);
    const list = waiting.get(key);
    if (list) list.push(b);
    else waiting.set(key, [b]);
  }
  for (const a of [...from]) {
    const b = waiting.get(same(a))?.shift();
    if (!b) continue;
    from.delete(a);
    to.delete(b);
    matched(a, b);
  }
}

/** Where each of one owner's refs is after rows were added: its id before -> the ref now. `added` are
 *  the refs that were not there before.
 *
 *  A ref is recognised by its row: name, kind, structure, box and space. Rows added on a copied space
 *  differ in the space at least, so they are never taken for the row they were copied from, wherever
 *  in the list they went. One that cannot be recognised is left out, never guessed at. */
export function followRefs(before: readonly BuilderRef[], after: readonly BuilderRef[]): {now: Map<string, BuilderRef>; added: BuilderRef[]} {
  const now = new Map<string, BuilderRef>();
  const from = new Set(before);
  const to = new Set(after);
  const matched = (a: BuilderRef, b: BuilderRef) => void now.set(a.id, b);
  // The same row under the same id first: refs that look alike keep their own.
  take(from, to, (r) => `${r.id} ${rowOnSpace(r)}`, matched);
  take(from, to, rowOnSpace, matched);
  // A provider that finds a row's space by its box may now name the copied space, which is in the
  // same place: the row itself did not move, so its id did not either.
  take(from, to, (r) => `${r.id} ${rowOf(r)}`, matched);
  // Nothing was added: every ref is what its id says, however else it reads now.
  if (before.length === after.length) take(from, to, (r) => r.id, matched);
  return {now, added: [...to]};
}

/** Which of the refs `on` a space have a copy among the refs `added` on its copy: id -> the copy.
 *  A copy in place has the kind and the box of its source; where a provider draws it elsewhere, what
 *  is left of a kind is matched in order. */
export function pairSpaceCopies(on: readonly BuilderRef[], added: readonly BuilderRef[]): Map<string, BuilderRef> {
  const pairs = new Map<string, BuilderRef>();
  const from = new Set(on);
  const to = new Set(added);
  const matched = (a: BuilderRef, b: BuilderRef) => void pairs.set(a.id, b);
  take(from, to, (r) => JSON.stringify([r.name, boxOf(r)]), matched);
  take(from, to, boxOf, matched);
  take(from, to, (r) => r.kindLabel, matched);
  return pairs;
}
