/**
 * Multi-selection TRANSLATE: G on 2+ selected items moves them all together, as
 * one undo step.
 *
 * Owns: the pure "movable set" rules (what actually moves, what rides along for free, what
 * cannot move at all) and the world-space centre they are dragged from. The actual per-tick
 * writes are cellGizmo.ts's: each item keeps the SAME math a picked structure's own G already
 * uses (structureFrames.ts `movedStructureOrigin`) -- structures only translate, so one world
 * delta applies in every item's own frame unchanged.
 */

import {useCellBuilderStore, type BuilderCell} from "@/state/cellBuilderStore";
import type {Vec3} from "@/utils/cellbuilder/snap";
import {equipmentRiders, openingRiders} from "@/utils/cellbuilder/spaceRiders";
import {structureOrigin} from "@/utils/cellbuilder/groups";
import {boxStructure} from "./structureFrames";

type St = Pick<
    ReturnType<typeof useCellBuilderStore.getState>,
    "cells" | "refs" | "groups" | "loftMembers" | "selectedCellIds" | "selectedRefIds" | "moveRidersWithCell" | "placingCopyIds"
>;

/** One plain cell or ref the group moves as itself. */
export interface MovableEntry {
    kind: "cell" | "ref";
    id: string;
}

export interface MovableSet {
    /** Plain cells (space/equipment/opening) and refs, each moved as itself. */
    entries: MovableEntry[];
    /** Loft MEMBER names with one or more selected bay -- a loft moves as a whole, never one bay
     *  (duplicate bays of the same member collapse to one entry here). */
    loftMembers: string[];
    /** Equipment AND openings riding along with a selected space (moveRidersWithCell,
     *  utils/cellbuilder/spaceRiders.ts): moved by the same delta, but not independently
     *  counted towards `movableCount` -- they are "free" for whichever space carries them,
     *  exactly as a single selected space's own G already carries them. */
    riderIds: string[];
    /** Selected refs whose plugin does not allow a move: left exactly where they are. */
    blockedRefIds: string[];
}

/** The movable set for the CURRENT selection: `selectedCellIds` plus `selectedRefIds`. Call this,
 *  not `movableCount(movableSet(st)) >= 2` ad hoc, everywhere the multi-item G is gated or driven --
 *  one rule, shared by the keyboard shortcut, the gizmo sync and the drag handlers. */
export function movableSet(st: St): MovableSet {
    const selectedCells = st.selectedCellIds
        .map((id) => st.cells[id])
        .filter((c): c is BuilderCell => !!c);
    const riderIds = new Set<string>();
    if (st.moveRidersWithCell) {
        for (const c of selectedCells) {
            if (c.kind !== "cell") continue;
            for (const id of equipmentRiders(st, c)) riderIds.add(id);
            for (const id of openingRiders(st, c).keys()) riderIds.add(id);
        }
    }
    const entries: MovableEntry[] = [];
    const loftMembers: string[] = [];
    const seenMembers = new Set<string>();
    for (const c of selectedCells) {
        if (riderIds.has(c.id)) continue; // moves for free with its space
        if (c.kind === "loft" && c.loft) {
            if (!seenMembers.has(c.loft.member)) {
                seenMembers.add(c.loft.member);
                loftMembers.push(c.loft.member);
            }
            continue;
        }
        entries.push({kind: "cell", id: c.id});
    }
    const blockedRefIds: string[] = [];
    for (const id of st.selectedRefIds) {
        const ref = st.refs[id];
        if (!ref) continue;
        if (ref.edit.move) entries.push({kind: "ref", id});
        else blockedRefIds.push(id);
    }
    return {entries, loftMembers, riderIds: [...riderIds], blockedRefIds};
}

/** How many INDEPENDENT things `set` would move: riders ride for free (they don't add to the
 *  count), and a loft counts once per member, however many of its bays are selected. See
 *  `multiMoveActive` for whether 2+ SELECTED items actually arms the multi-item G: that is not
 *  simply "this is 2 or more" -- a selection can be 2+ items with only one of them able to
 *  move independently (the rest ride for free, or cannot move at all) and still belongs on the
 *  multi path, not fall back to the single-item path on whichever happens to be primary. */
export const movableCount = (set: MovableSet): number => set.entries.length + set.loftMembers.length;

/** Whether G should arm the MULTI-item gizmo for the current selection: 2 or more items
 *  are actually SELECTED (cells and/or refs -- riders are not separately selected, so they are
 *  not counted here either) and at least one of them can actually move. This is deliberately
 *  looser than `movableCount(movableSet(st)) >= 2`: a selected space plus its own (also selected)
 *  equipment is 2 selections but 1 movable entry (the equipment rides for free) -- the single-item
 *  path on whichever is primary would otherwise move only that one, dropping the other; a selected
 *  space plus a support that cannot move is the same shape (1 movable, 1 blocked) -- G must still
 *  arm so the move happens and the blocked item's hint can show, rather than G doing nothing. */
export function multiMoveActive(st: St): boolean {
    return st.selectedCellIds.length + st.selectedRefIds.length >= 2 && movableCount(movableSet(st)) >= 1;
}

/** The world-space centre of everything `set` would move (its entries, its riders and its loft
 *  members' own bays) -- each box in ITS OWN structure's frame, offset to world. [0, 0, 0] for an
 *  empty set (never shown: the caller gates on `movableCount(set) >= 2`). */
export function movableWorldCentre(st: St, set: MovableSet): Vec3 {
    const min: Vec3 = [Infinity, Infinity, Infinity];
    const max: Vec3 = [-Infinity, -Infinity, -Infinity];
    const add = (origin: readonly number[], size: readonly number[], off: readonly number[]) => {
        for (let a = 0; a < 3; a++) {
            min[a] = Math.min(min[a], origin[a] + off[a], origin[a] + size[a] + off[a]);
            max[a] = Math.max(max[a], origin[a] + off[a], origin[a] + size[a] + off[a]);
        }
    };
    const addCell = (c: BuilderCell) => add(c.origin, c.size, structureOrigin(st.groups, boxStructure(st, {cell: c})));
    for (const e of set.entries) {
        if (e.kind === "cell") {
            const c = st.cells[e.id];
            if (c) addCell(c);
        } else {
            const ref = st.refs[e.id];
            if (ref) add(ref.origin, ref.size, structureOrigin(st.groups, boxStructure(st, {ref})));
        }
    }
    for (const member of set.loftMembers) {
        for (const c of Object.values(st.cells)) if (c.kind === "loft" && c.loft?.member === member) addCell(c);
    }
    for (const id of set.riderIds) {
        const c = st.cells[id];
        if (c) addCell(c);
    }
    if (!Number.isFinite(min[0])) return [0, 0, 0];
    return [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2];
}

/** Translate every movable item in the current multi-selection along `axis` by `delta` in a
 *  single undo transaction, using the same safe write order as a gizmo drag (`spaces ->
 *  equipment -> openings -> refs`, plus whole loft members). Returns how many independent items
 *  moved. */
export function translateSelectionAlongAxis(axis: 0 | 1 | 2, delta: number): number {
    if (!Number.isFinite(delta) || delta === 0) return 0;
    const st = useCellBuilderStore.getState();
    const set = movableSet(st);
    const count = movableCount(set);
    if (count === 0) return 0;

    const vec: Vec3 = [0, 0, 0];
    vec[axis] = delta;

    // Write spaces first, then equipment, then openings, then refs (matching cellGizmo.ts),
    // so global openings/equipment re-home against their moved space rather than its old position.
    const rank = (item: {kind: "cell" | "ref"; id: string}): number => {
        if (item.kind === "ref") return 3;
        const k = st.cells[item.id]?.kind;
        return k === "cell" ? 0 : k === "opening" ? 2 : 1;
    };
    const ordered = [
        ...set.entries,
        ...set.riderIds.map((id) => ({kind: "cell" as const, id})),
    ].sort((a, b) => rank(a) - rank(b));

    st.beginTransaction();
    try {
        for (const item of ordered) {
            const cur = useCellBuilderStore.getState();
            if (item.kind === "ref") {
                const ref = cur.refs[item.id];
                if (!ref) continue;
                const origin: Vec3 = [ref.origin[0] + vec[0], ref.origin[1] + vec[1], ref.origin[2] + vec[2]];
                cur.writeRef(item.id, {origin, size: ref.size});
            } else {
                const cell = cur.cells[item.id];
                if (!cell) continue;
                const origin: Vec3 = [cell.origin[0] + vec[0], cell.origin[1] + vec[1], cell.origin[2] + vec[2]];
                cur.updateCell(item.id, {origin});
            }
        }
        for (const member of set.loftMembers) {
            useCellBuilderStore.getState().moveLoftMember(member, vec);
        }
        if (set.blockedRefIds.length) {
            useCellBuilderStore
                .getState()
                .setToolHint(`${set.blockedRefIds.length} item${set.blockedRefIds.length > 1 ? "s" : ""} not moved`);
        }
    } finally {
        useCellBuilderStore.getState().endTransaction();
    }
    return count;
}
