// The procedural builder's sequence channels (./sequenceChannels.ts): what an animated sequence
// records of a model being built, at the layer the edits are made -- the builder's store, which every
// edit goes through (a sheet row, a placed space, a rename, a side left out, a door, an equipment, a
// P&ID applied, an undo), not the clicks that made them.
//
//   builder-model  the model as its document (`toDoc`): every edit a step. A drag records at most ten
//                  steps a second. Put back by setting the model from the document, as an undo puts a
//                  snapshot back (the session, the undo stack and the camera are left alone).
//   builder-result the compiled result on screen: its stored key per level of detail. Put back by
//                  loading that stored result (what a compile showed, from the scope's storage, so the
//                  same result whenever it plays); a result built in the browser and never stored is
//                  built again.
//   builder-view   topology / result view, superimpose, side by side, the selection, hidden cells.
//   shell-mode     the UI's mode (a shell's Input / Output, say).
//
// Applied in that order: the model, the mode, the result, then the view over them.

import {activeShellMode, setShellMode, subscribeShellModes} from "@/layout/shellModes";
import {hasEmbeddedDoc, useCellBuilderStore, type CellBuilderState} from "@/state/cellBuilderStore";
import {cellsFromDoc, docExtras, groupsFromDoc, loftMembersFromDoc, systemsFromDoc, unplacedOpeningsFromDoc} from "@/state/cellbuilder/docCodec";
import type {ProceduralDoc} from "@/services/viewerApi";

import {registerSequenceChannel, sequenceAssetScope, type SequenceChannel} from "./sequenceChannels";
import {isSequenceModel, openedSequenceModel, SEQUENCE_MODEL_ID, sequenceModelKey, type SequenceModelRef} from "./sequenceModel";
import {currentScopePart} from "@/state/cellbuilder/shared";
import {sequenceStarterSpaces, withoutStarterSpaces} from "./starterCells";

/** The model's state: its document, the session's name and revision and whether it has edits not
 *  committed (what the builder's header shows); null with no model open. */
export interface BuilderModelValue {
    name: string | null;
    doc: ProceduralDoc;
    revision?: number;
    dirty?: boolean;
    /** The stored model this was the state of (none: a document with no stored model behind it, or
     *  a sequence recorded before the references): the replay opens it and shows the step under its
     *  id (./sequenceModel.ts). */
    ref?: SequenceModelRef;
}

/** The stored models the model channel's states name, each once (the first state's name and
 *  revision): what a sequence was recorded on. */
export function referencedModels(values: readonly (BuilderModelValue | null | undefined)[]): SequenceModelRef[] {
    const out = new Map<string, SequenceModelRef>();
    for (const v of values) if (v?.ref && !out.has(sequenceModelKey(v.ref))) out.set(sequenceModelKey(v.ref), v.ref);
    return [...out.values()];
}

export {SEQUENCE_MODEL_ID};

/** The result on screen per level of detail: its stored key ("" when it is not stored), or null. */
export interface BuilderResultValue {
    sim: string | null;
    detail: string | null;
}

export interface BuilderViewValue {
    repMode: CellBuilderState["repMode"];
    superimpose: boolean;
    sideBySide: boolean;
    cellsVisible: boolean;
    hiddenCellIds: string[];
    selectedCellIds: string[];
    selection: CellBuilderState["selection"];
    /** The hidden and the selected cells, and the picked one, by NAME: a model put back from its
     *  document has new cell ids, so the ids above name nothing there. Put back by name when these
     *  are present (a sequence recorded before them: by id). */
    hiddenCells?: string[];
    selectedCells?: string[];
    selectionCell?: string | null;
}

const namesOf = (cells: CellBuilderState["cells"], ids: readonly string[]): string[] => ids.map((id) => cells[id]?.name).filter((n): n is string => typeof n === "string");

/** The current ids of the cells named `names` (one each, the first with that name). */
function idsOf(cells: CellBuilderState["cells"], names: readonly string[]): string[] {
    const byName = new Map<string, string>();
    for (const c of Object.values(cells)) if (!byName.has(c.name)) byName.set(c.name, c.id);
    return names.map((n) => byName.get(n)).filter((id): id is string => typeof id === "string");
}

const store = () => useCellBuilderStore.getState();

/** The fields that make up the model (a snapshot's, historySlice.ts), and the session. */
const MODEL_FIELDS = ["cells", "loftMembers", "systems", "blueprintOptions", "equipmentCad", "designRules", "groups", "docExtras", "active", "selectedBlueprint", "selectedDetailing"] as const;

const countOf = (doc: ProceduralDoc | undefined, key: string): number => {
    const v = (doc as Record<string, unknown> | undefined)?.[key];
    return Array.isArray(v) ? v.length : 0;
};

/** What changed between two models, in words: "+1 space", "2 equipments", "renamed". */
export function describeModelChange(value: BuilderModelValue | null, previous: BuilderModelValue | null | undefined): string {
    if (!value) return "no model";
    if (!previous) return `model ${value.name ?? ""}`.trim();
    const parts: string[] = [];
    for (const [key, word] of [["spaces", "space"], ["equipments", "equipment"], ["openings", "opening"], ["systems", "system"], ["loft_members", "loft"]] as const) {
        const d = countOf(value.doc, key) - countOf(previous.doc, key);
        if (d) parts.push(`${d > 0 ? "+" : ""}${d} ${word}${Math.abs(d) === 1 ? "" : "s"}`);
    }
    return parts.length ? parts.join(", ") : "edit";
}

/** The model's fields as `doc` has them (what `loadFromDoc` sets), for a store update. */
export function modelFieldsFromDoc(doc: ProceduralDoc): Partial<CellBuilderState> {
    return {
        cells: cellsFromDoc(doc),
        loftMembers: loftMembersFromDoc(doc),
        systems: systemsFromDoc(doc),
        groups: groupsFromDoc(doc),
        docExtras: docExtras(doc),
        unplacedOpenings: unplacedOpeningsFromDoc(doc),
        blueprintOptions: doc.blueprint ?? {},
        equipmentCad: Boolean(doc.equipment_cad),
        designRules: doc.design_rules ?? "standard",
        selectedBlueprint: doc.blueprint_name ?? "steel_stru",
        selectedDetailing: doc.detailing ?? "none",
    } as Partial<CellBuilderState>;
}

const EMPTY_MODEL: Partial<CellBuilderState> = {
    cells: {},
    loftMembers: [],
    systems: {},
    groups: [],
    docExtras: {},
    unplacedOpenings: [],
    selection: null,
    selectedCellIds: [],
};

export const builderModelChannel: SequenceChannel<BuilderModelValue | null> = {
    id: "builder-model",
    label: "Model",
    order: 0,
    capture: () => {
        const s = store();
        if (!s.active && !hasEmbeddedDoc(s)) return null;
        // A stored model (not a sequence's own replay): named, so the replay opens it.
        const ref: SequenceModelRef | undefined =
            s.active && !isSequenceModel(s.active) ? {scope: currentScopePart(), modelId: s.active.modelId, name: s.active.name, revision: s.active.revision} : undefined;
        return {name: s.active?.name ?? null, doc: s.toDoc(), revision: s.active?.revision ?? 0, dirty: s.dirty, ...(ref ? {ref} : {})};
    },
    subscribe: (onChange) => {
        // A drag changes the model every frame inside one transaction: ten steps a second of it, and
        // its end.
        let last = 0;
        let trailing: ReturnType<typeof setTimeout> | null = null;
        const off = useCellBuilderStore.subscribe((s, prev) => {
            if (!MODEL_FIELDS.some((k) => s[k] !== prev[k])) {
                if (s.txDepth === 0 && prev.txDepth > 0) onChange();
                return;
            }
            if (s.txDepth === 0) return onChange();
            const now = Date.now();
            if (now - last >= 100) {
                last = now;
                onChange();
            } else if (!trailing) {
                trailing = setTimeout(() => {
                    trailing = null;
                    last = Date.now();
                    onChange();
                }, 100);
            }
        });
        return () => {
            off();
            if (trailing) clearTimeout(trailing);
        };
    },
    apply: (value) => {
        // Not an edit: nothing goes on the undo stack. The builder draws and lists a model only for
        // a session (`active`), so the sequence's model is shown as one of its own, under an id
        // nothing is stored under; the user's own session is given back when the sequence is closed
        // (captureBuilderSession / restoreBuilderSession).
        const before = store().active;
        if (!value) {
            useCellBuilderStore.setState({...EMPTY_MODEL, active: null, dirty: false});
            return;
        }
        // Recorded on a stored model the sequence opened: shown under that model's own id, marked as a
        // replay (read-only, nothing commits to it). One it could not open, or a step naming none:
        // under the placeholder id. Recorded with no session (a document read off the scene): shown
        // so too, read-only -- never under the user's own model, where an edit or a commit would
        // write the recording over it.
        const opened = openedSequenceModel(value.ref);
        const active =
            value.name === null
                ? null
                : opened
                  ? {modelId: opened.ref.modelId, name: opened.name ?? value.name, revision: value.revision ?? opened.ref.revision ?? 0, replay: true}
                  : {modelId: SEQUENCE_MODEL_ID, name: value.name, revision: value.revision ?? 0};
        // The cells come back with new ids: what is selected and hidden stays so, by name (the view's
        // channel puts its own back only at its own steps).
        const s = store();
        // A shell's starter space the user never built on is not shown (./starterCells.ts): a
        // sequence saved before it was left out of recordings still has it.
        const fields = modelFieldsFromDoc(withoutStarterSpaces(value.doc, sequenceStarterSpaces()));
        const cells = fields.cells ?? {};
        const picked = s.selection?.cellId ? s.cells[s.selection.cellId]?.name : undefined;
        const [pickedId] = picked ? idsOf(cells, [picked]) : [];
        useCellBuilderStore.setState({
            ...fields,
            active,
            dirty: value.dirty ?? false,
            hiddenCellIds: idsOf(cells, namesOf(s.cells, s.hiddenCellIds)),
            selectedCellIds: idsOf(cells, namesOf(s.cells, s.selectedCellIds)),
            selection: s.selection?.cellId ? (pickedId ? {...s.selection, cellId: pickedId} : null) : s.selection,
        });
        // A model opened: framed from its own cells, as opening one does.
        if (!before && active) store().recenterModel();
    },
    describe: describeModelChange,
};

export const builderResultChannel: SequenceChannel<BuilderResultValue> = {
    id: "builder-result",
    label: "Compiled result",
    order: 10,
    capture: () => {
        const s = store();
        return {sim: s.resultSourceName ? (s.resultKey ?? "") : null, detail: s.detailSourceName ? (s.detailKey ?? "") : null};
    },
    subscribe: (onChange) =>
        useCellBuilderStore.subscribe((s, prev) => {
            if (s.resultSourceName !== prev.resultSourceName || s.resultKey !== prev.resultKey || s.detailSourceName !== prev.detailSourceName || s.detailKey !== prev.detailKey) onChange();
        }),
    apply: async (value) => {
        const levels: ["sim" | "detail", string | null][] = [["sim", value?.sim ?? null], ["detail", value?.detail ?? null]];
        for (const [lod, key] of levels) {
            const s = store();
            const shown = lod === "sim" ? s.resultSourceName : s.detailSourceName;
            const shownKey = lod === "sim" ? s.resultKey : s.detailKey;
            if (key === null) {
                if (shown) (lod === "sim" ? s.hideResult : s.hideDetail)();
                continue;
            }
            if (shown && key && shownKey === key) continue;
            // Stored: the same result, loaded. Not stored (built in the browser, never uploaded): built again.
            if (key) await s.viewResult(key, lod, undefined, sequenceAssetScope() ?? undefined);
            else await s.compilePreview(false, lod);
        }
    },
    describe: (value) => (value.sim === null && value.detail === null ? "no result" : "result shown"),
    assets: (value) => [value?.sim, value?.detail].filter((k): k is string => !!k),
    withAssets: (value, rename) => ({sim: value.sim ? rename(value.sim) : value.sim, detail: value.detail ? rename(value.detail) : value.detail}),
    // A result built in the browser is stored a moment after it is shown: the step that showed it
    // takes the key it got, so playing it loads the stored result instead of building it again.
    finalize: (track) => {
        const steps = track.steps.map((s) => ({...s, value: {...s.value}}));
        for (let i = 0; i < steps.length; i++) {
            for (const lod of ["sim", "detail"] as const) {
                if (steps[i].value[lod] !== "") continue;
                for (let j = i + 1; j < steps.length; j++) {
                    const later = steps[j].value[lod];
                    if (later === null) break;
                    if (later) {
                        steps[i].value[lod] = later;
                        break;
                    }
                }
            }
        }
        const kept = steps.filter((s, i) => i === 0 || JSON.stringify(s.value) !== JSON.stringify(steps[i - 1].value));
        return {initial: track.initial, steps: kept};
    },
};

export const builderViewChannel: SequenceChannel<BuilderViewValue> = {
    id: "builder-view",
    label: "Builder view",
    order: 20,
    capture: () => {
        const s = store();
        const picked = s.selection?.cellId ? s.cells[s.selection.cellId]?.name : undefined;
        return {
            repMode: s.repMode,
            superimpose: s.superimpose,
            sideBySide: s.sideBySide,
            cellsVisible: s.cellsVisible,
            hiddenCellIds: s.hiddenCellIds,
            selectedCellIds: s.selectedCellIds,
            selection: s.selection,
            hiddenCells: namesOf(s.cells, s.hiddenCellIds),
            selectedCells: namesOf(s.cells, s.selectedCellIds),
            selectionCell: picked ?? null,
        };
    },
    subscribe: (onChange) =>
        useCellBuilderStore.subscribe((s, prev) => {
            if (
                s.repMode !== prev.repMode || s.superimpose !== prev.superimpose || s.sideBySide !== prev.sideBySide ||
                s.cellsVisible !== prev.cellsVisible || s.hiddenCellIds !== prev.hiddenCellIds ||
                s.selectedCellIds !== prev.selectedCellIds || s.selection !== prev.selection
            ) onChange();
        }),
    apply: (value) => {
        // The fields as they were, not the actions that set them: those build a result where none is
        // shown, and the result is the result channel's.
        const s = store();
        if (value.sideBySide !== s.sideBySide) s.setSideBySide(value.sideBySide);
        // The cells by name where the value has them: the model on screen has ids of its own.
        let {hiddenCellIds, selectedCellIds, selection} = value;
        if (value.selectedCells) {
            hiddenCellIds = idsOf(s.cells, value.hiddenCells ?? []);
            selectedCellIds = idsOf(s.cells, value.selectedCells);
            if (selection?.cellId) {
                const [id] = value.selectionCell ? idsOf(s.cells, [value.selectionCell]) : [];
                selection = id ? {...selection, cellId: id} : null;
            }
        }
        useCellBuilderStore.setState({
            repMode: value.repMode,
            superimpose: value.superimpose,
            cellsVisible: value.cellsVisible,
            hiddenCellIds,
            selectedCellIds,
            selection,
        });
    },
    describe: (value) => `${value.repMode}${value.sideBySide ? ", side by side" : ""}${value.superimpose ? ", superimposed" : ""}`,
};

export const shellModeChannel: SequenceChannel<string | null> = {
    id: "shell-mode",
    label: "Mode",
    order: 5,
    capture: () => activeShellMode(),
    subscribe: (onChange) => subscribeShellModes(onChange),
    apply: (value) => {
        if (value && value !== activeShellMode()) setShellMode(value);
    },
    describe: (value) => `mode ${value ?? "none"}`,
};

/** The builder as the user had it before a sequence was put on the clock: given back when it is closed. */
export type BuilderSession = Partial<CellBuilderState>;

/** Take a sequence's replayed model out of the builder, as closing a model does (its results too),
 *  without the replay's own Close (which would end the sequence again): for a sequence ended by the
 *  scene being emptied, where the user's own model is not put back. */
export function clearReplayedModel(): void {
    if (!store().active && !hasEmbeddedDoc(store())) return;
    useCellBuilderStore.setState({active: null});
    store().close();
}

const SESSION_FIELDS = [
    "active", "cells", "loftMembers", "systems", "groups", "docExtras", "unplacedOpenings", "blueprintOptions", "equipmentCad",
    "designRules", "selectedBlueprint", "selectedDetailing", "dirty", "past", "future", "selection", "selectedCellIds",
    "repMode", "superimpose", "sideBySide", "cellsVisible", "hiddenCellIds",
] as const;

export function captureBuilderSession(): BuilderSession {
    const s = store() as unknown as Record<string, unknown>;
    return Object.fromEntries(SESSION_FIELDS.map((k) => [k, s[k]])) as BuilderSession;
}

/** Put the user's builder back: their model and session, and no result a sequence showed. */
export function restoreBuilderSession(session: BuilderSession): void {
    const s = store();
    if (s.resultSourceName) s.hideResult();
    if (s.detailSourceName) s.hideDetail();
    useCellBuilderStore.setState(session);
}

let registered = false;

/** Register the builder's channels (idempotent). */
export function registerBuilderChannels(): void {
    if (registered) return;
    registered = true;
    registerSequenceChannel(builderModelChannel);
    registerSequenceChannel(builderResultChannel);
    registerSequenceChannel(builderViewChannel);
    registerSequenceChannel(shellModeChannel);
}
