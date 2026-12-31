// The mass-and-COG overview: whether the overlay is on, and which categories count toward the
// total/COG (`included`, per `@/utils/scene/massTakeoff`'s six categories). The include ticks are
// remembered per browser/viewer in localStorage (`legacyAwareStorage`'s own try/catch, like
// `kindVisibilityStore.ts`); whether the overlay itself is on is session-only -- the user turns it
// on from the toolbar or "Centre of gravity..." each time, the same as every other viewport overlay.
//
// `massTakeoffNow()` is the glue: it gathers the raw mass data the scene holds (loaded models'
// object_metadata + FemConcepts masses/equipment) and the current 3D selection (resolved to names,
// `@/utils/scene/massSelection`), and hands both to the pure take-off function. Kept here, not in
// the pure module, so that one stays free of zustand/three and is unit-testable on its own.

import {create} from "zustand";
import {persist} from "zustand/middleware";

import {useFemConceptsStore} from "@/state/femConceptsStore";
import {useLineageStore, type LineageEntry} from "@/state/lineageStore";
import {legacyAwareStorage} from "@/state/legacyPersist";
import {equipmentBox, equipmentCog} from "@/utils/fem/femTakeoff";
import {
    MASS_CATEGORY_DEFS,
    massTakeoff,
    type EquipmentEntry,
    type MassCategoryKey,
    type MassGlyphEntry,
    type MassObjectEntry,
    type MassTakeoffInput,
    type MassTakeoffResult,
    type Vec3,
} from "@/utils/scene/massTakeoff";
import {hasActiveSelection, selectedObjectNames} from "@/utils/scene/massSelection";

export const MASS_OVERLAY_STORAGE_KEY = "ada:mass-overlay";

interface MassOverlayState {
    enabled: boolean;
    /** A category missing here is on (`massIncluded`'s own default) -- same "absence is on,
     *  written only on the first untick" shape as `kindVisibilityStore`'s. */
    included: Partial<Record<MassCategoryKey, boolean>>;
    setEnabled(v: boolean): void;
    toggle(): void;
    setIncluded(key: MassCategoryKey, included: boolean): void;
}

export const useMassOverlayStore = create<MassOverlayState>()(
    persist(
        (set, get) => ({
            enabled: false,
            included: {},
            setEnabled: (v) => set({enabled: v}),
            toggle: () => set((s) => ({enabled: !s.enabled})),
            setIncluded: (key, included) => {
                const next = {...get().included};
                if (included) delete next[key];
                else next[key] = false;
                set({included: next});
            },
        }),
        {
            name: MASS_OVERLAY_STORAGE_KEY,
            version: 1,
            storage: legacyAwareStorage<Pick<MassOverlayState, "included">>(() => null),
            // `enabled` is deliberately NOT persisted: the overlay starts off every session, like
            // every other viewport overlay (the colour legend, the FEM concepts picker).
            partialize: (s) => ({included: s.included}),
        },
    ),
);

/** `key`'s own tick, read without a React subscription. */
export function massIncluded(key: MassCategoryKey): boolean {
    return useMassOverlayStore.getState().included[key] !== false;
}

function toVec3(v: readonly number[] | null | undefined): Vec3 | null {
    if (!v || v.length < 3) return null;
    return [v[0], v[1], v[2]];
}

/** Every loaded CAD model's object_metadata entries that carry a resolved mass + cog (written at
 *  compile time -- see `ada.visit.scene_handling.scene_from_part`). Entries with no mass (a weld, a
 *  PlateCurved with no mass/cog producer yet, ...) are left out: there is nothing for the take-off
 *  to add. */
function objectMassEntries(): MassObjectEntry[] {
    const out: MassObjectEntry[] = [];
    // Deduped by object name, across every lineage entry together: a companion/compare copy of
    // the SAME model (loaded a second time, as a side-by-side result or an older snapshot kept
    // on screen for a diff) registers its own lineage entry with the same object names as the
    // model being edited. Without this, the overlay's total silently doubled whenever one was
    // on screen -- first entry seen for a name wins, same convention a Map/Set de-dup always
    // uses, so the PRIMARY (first-registered) copy's own numbers are the ones kept.
    const seen = new Set<string>();
    for (const entry of useLineageStore.getState().entries.values()) {
        const cad = entry.cad;
        if (!cad) continue;
        for (const [name, meta] of cad.metadataByName) {
            if (seen.has(name)) continue;
            const cog = toVec3(meta?.cog);
            const mass = typeof meta?.mass === "number" ? meta.mass : null;
            if (cog === null || mass === null) continue;
            seen.add(name);
            const n1 = toVec3(meta?.axis?.n1), n2 = toVec3(meta?.axis?.n2);
            out.push({
                name,
                type: typeof meta?.type === "string" ? meta.type : undefined,
                mass,
                cog,
                source: cad.fileName,
                axis: n1 && n2 ? [n1, n2] : undefined,
            });
        }
    }
    return out;
}

/** Whether a recompile would add missing beam/plate mass: some loaded model has a "Beam" or
 *  "Plate" and no beam or plate anywhere carries a numeric mass. Other kinds (shapes, welds,
 *  "PlateCurved") may have none in a current file either, so they count neither way. */
export function needsMassRecompile(entries: ReadonlyMap<string, LineageEntry>): boolean {
    let found = false;
    for (const entry of entries.values()) {
        for (const meta of entry.cad?.metadataByName.values() ?? []) {
            if (meta?.type !== "Beam" && meta?.type !== "Plate") continue;
            if (typeof meta.mass === "number") return false;
            found = true;
        }
    }
    return found;
}

function massGlyphEntries(): MassGlyphEntry[] {
    return useFemConceptsStore.getState().masses.map((m) => ({
        name: m.name,
        kind: m.kind,
        mass: m.mass,
        cog: [m.position[0], m.position[1], m.position[2]],
    }));
}

function equipmentGlyphEntries(): EquipmentEntry[] {
    return useFemConceptsStore.getState().equipment.map((e) => ({name: e.name, mass: e.mass, cog: equipmentCog(e), box: equipmentBox(e)}));
}

/** Which categories count, by the stored ticks. */
export function massIncludedNow(): Partial<Record<MassCategoryKey, boolean>> {
    const included: Partial<Record<MassCategoryKey, boolean>> = {};
    for (const {key} of MASS_CATEGORY_DEFS) included[key] = massIncluded(key);
    return included;
}

/** Everything in the scene that has a mass, whatever is selected or ticked. */
export function massEntriesNow(): Pick<MassTakeoffInput, "objects" | "massGlyphs" | "equipmentGlyphs"> {
    return {objects: objectMassEntries(), massGlyphs: massGlyphEntries(), equipmentGlyphs: equipmentGlyphEntries()};
}

/** The names the take-off is scoped to: those of the 3D selection, null when nothing is selected. */
export function massScopeNow(): ReadonlySet<string> | null {
    // Scoped by WHETHER something is selected (`hasActiveSelection`), never by whether that
    // selection happened to resolve to any names. A selection of draw ranges `massSelection.ts`
    // cannot name at all (no `id_hierarchy` entry) used to fall through to `null` here --
    // "nothing selected" -- which silently showed the WHOLE model's mass instead of the
    // selection's (here: none). `massTakeoff` already renders an empty-but-scoped take-off
    // correctly (every category at zero, `scoped: true`); the overlay is the one that turns
    // that into "selection has no mass data" (see `MassOverlay.tsx`).
    return hasActiveSelection() ? selectedObjectNames() : null;
}

/** The take-off now: gathers the scene's current mass data and selection, and runs
 *  `massTakeoff` over them with the stored include ticks. Not reactive on its own -- a caller
 *  (the overlay, the COG marker) re-runs it from whatever makes it re-render. */
export function massTakeoffNow(): MassTakeoffResult {
    return massTakeoff({...massEntriesNow(), selectedNames: massScopeNow(), included: massIncludedNow()});
}
