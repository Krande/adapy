// The settings profiles (utils/settings/settingsProfile.ts): the user's own, which one is
// chosen, and the one built-in section every page already has -- the cell builder's grid step
// and snap distance, which (unlike the camera mapping and the shortcut keys) nothing else
// persists. Kept across reloads the same way utils/camera/controlProfiles.ts's own profiles are
// (one localStorage key, zustand's `persist`).
//
// The camera mapping and the shortcut keys are NOT a section here: `state/controlsProfileStore.ts`
// is their one owner (its own "controls and shortcuts profile"). An earlier version of this store
// also registered a "controls" section and applied EVERY registered section at boot for whichever
// settings profile was active -- including the Default one, meaning "apply today's hard-coded
// mapping and no keys" -- which clobbered a persisted controls profile (e.g. GeniE's) on every
// single page load. This store still registers no "controls" section (a profile made before that
// fix may still carry one; `sanitizeSections` drops an id nothing has registered for, so it is
// silently ignored, never applied) and still never touches `state/controlsProfileStore.ts` at all.
//
// It does, however, apply its OWN "grid" section at boot -- see the block right after the store
// is created below -- because the grid step / snap distance have no persistence of their own
// (`cellbuilder/cellsSlice.ts`'s store): without this, a profile the user explicitly chose would
// never survive a reload. Three things keep this from repeating the old bug: (1) it uses
// `applySection("grid", ...)`, never the generic `applySections`, so a future section registered
// here is never auto-applied just because grid is; (2) it only fires for a profile the user
// EXPLICITLY chose (`explicit`, persisted alongside `activeId` -- see the state below), never for
// the implicit Default a fresh install starts on; (3) it only ever reads from THIS store's own
// persisted state, never imports or touches `controlsProfileStore.ts` / `cameraControlsStore.ts`.
//
// Short of that boot step, a chosen section is applied only on an explicit user action --
// `choose()` (the dropdown) or a freshly imported profile the user then chooses. An edit made
// after choosing a profile is live-only: it is not written back to the stored profile until
// "Save as new…" (a new profile) or "Update" (this one, in place) -- see
// `components/options/ControlsProfileOptions.tsx`.
import {create} from "zustand";
import {persist} from "zustand/middleware";

import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {
    DEFAULT_SETTINGS_PROFILE_ID, applySection, applySections, captureSections, cleanProfileName, defaultSections,
    exportSettingsProfiles, importSettingsProfiles, registerSettingsSection, sanitizeSettingsProfile, uniqueProfileName,
    type SettingsProfile,
} from "@/utils/settings/settingsProfile";

export {exportSettingsProfiles, DEFAULT_SETTINGS_PROFILE_ID, type SettingsProfile} from "@/utils/settings/settingsProfile";

/** The settings today's defaults have (cellbuilder/cellsSlice.ts's own initial state): what a
 *  fresh load already shows, and what the "grid" section's `sanitize(undefined)` answers with. */
const DEFAULT_GRID_STEP = 0.1;
const DEFAULT_SNAP_THRESHOLD = 0.25;

interface GridSectionValue {
    gridStep: number;
    snapThreshold: number;
}

/** The cell builder's grid step and snap distance (`cellbuilder/cellsSlice.ts`'s `gridStep` /
 *  `snapThreshold`, `GridSnappingOptions.tsx`). Read and written through their store's own public
 *  getter/setter (`gridStep`/`setGridStep`, `snapThreshold`/`setSnapThreshold` on
 *  `useCellBuilderStore`) -- the interface a future dedicated one only needs to keep satisfying
 *  for this section to need no change. */
registerSettingsSection<GridSectionValue>({
    id: "grid",
    get: () => {
        const s = useCellBuilderStore.getState();
        return {gridStep: s.gridStep, snapThreshold: s.snapThreshold};
    },
    apply: (v) => {
        useCellBuilderStore.getState().setGridStep(v.gridStep);
        useCellBuilderStore.getState().setSnapThreshold(v.snapThreshold);
    },
    sanitize: (raw) => {
        const r = raw && typeof raw === "object" ? (raw as {gridStep?: unknown; snapThreshold?: unknown}) : {};
        const num = (v: unknown, dflt: number) => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : dflt);
        return {gridStep: num(r.gridStep, DEFAULT_GRID_STEP), snapThreshold: num(r.snapThreshold, DEFAULT_SNAP_THRESHOLD)};
    },
});

export const BUILT_IN_SETTINGS_PROFILES: readonly SettingsProfile[] = [
    {id: DEFAULT_SETTINGS_PROFILE_ID, name: "Default", sections: {}, builtIn: true},
];

interface SettingsProfileState {
    /** The user's own profiles, in the order made. */
    custom: SettingsProfile[];
    /** The profile chosen last: the built-in's id, or one of `custom`'s. */
    activeId: string;
    /** Whether `activeId` got there through an explicit user action (`choose()` or
     *  `createFromCurrent()`, which chooses the profile it just made) rather than just being
     *  whatever a fresh install or a stale persisted value defaults to. Default false, so a
     *  brand-new/never-touched install has it false. Only this flag decides whether boot applies
     *  the active profile's "grid" section -- see the block right after the store below. */
    explicit: boolean;
    /** Choose a profile: every registered section is applied (Default: each one's own default). */
    choose: (id: string) => void;
    /** A new profile from the settings in force (every registered section), chosen. Returns its id. */
    createFromCurrent: (name: string) => string;
    /** Overwrite the ACTIVE custom profile's own stored sections with the settings in force now
     *  (mirrors `createFromCurrent`, but replaces that profile in place instead of appending a
     *  new one, and keeps its name). A no-op if the active profile is not one of the user's own
     *  (Default, or nothing active). */
    updateActive: () => void;
    /** Rename one of the user's profiles. Returns why not, or null. */
    rename: (id: string, name: string) => string | null;
    /** Delete one of the user's profiles. Deleting the chosen one chooses Default (and applies it). */
    remove: (id: string) => void;
    /** Add the profiles of an exported file. Returns how many; throws with what is wrong with the file. */
    importText: (text: string) => number;
}

const newId = (): string => `sp-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

/** Every profile: the built-in one first. */
export function allSettingsProfiles(custom: readonly SettingsProfile[] = useSettingsProfileStore.getState().custom): SettingsProfile[] {
    return [...BUILT_IN_SETTINGS_PROFILES, ...custom];
}

export function settingsProfileById(id: string, custom?: readonly SettingsProfile[]): SettingsProfile | null {
    return allSettingsProfiles(custom).find((p) => p.id === id) ?? null;
}

function applyProfile(p: SettingsProfile): void {
    applySections(p.id === DEFAULT_SETTINGS_PROFILE_ID ? defaultSections() : p.sections);
}

export const useSettingsProfileStore = create<SettingsProfileState>()(
    persist(
        (set, get) => ({
            custom: [],
            activeId: DEFAULT_SETTINGS_PROFILE_ID,
            explicit: false,
            choose: (id) => {
                const p = settingsProfileById(id, get().custom);
                if (!p) return;
                set({activeId: id, explicit: true});
                applyProfile(p);
            },
            createFromCurrent: (name) => {
                const taken = allSettingsProfiles(get().custom).map((p) => p.name);
                const clean = uniqueProfileName(cleanProfileName(name) ?? "My settings", taken);
                const profile: SettingsProfile = {id: newId(), name: clean, sections: captureSections()};
                set((s) => ({custom: [...s.custom, profile], activeId: profile.id, explicit: true}));
                return profile.id;
            },
            updateActive: () => {
                const id = get().activeId;
                const custom = get().custom;
                if (!custom.some((p) => p.id === id)) return;
                set({custom: custom.map((p) => (p.id === id ? {...p, sections: captureSections()} : p))});
            },
            rename: (id, name) => {
                const clean = cleanProfileName(name);
                if (!clean) return "A profile needs a name.";
                const custom = get().custom;
                if (!custom.some((p) => p.id === id)) return "Only your own profiles can be renamed.";
                if (allSettingsProfiles(custom).some((p) => p.id !== id && p.name.toLowerCase() === clean.toLowerCase())) return `There is already a profile called "${clean}".`;
                set({custom: custom.map((p) => (p.id === id ? {...p, name: clean} : p))});
                return null;
            },
            remove: (id) => {
                const custom = get().custom;
                if (!custom.some((p) => p.id === id)) return;
                set({custom: custom.filter((p) => p.id !== id)});
                if (get().activeId === id) get().choose(DEFAULT_SETTINGS_PROFILE_ID);
            },
            importText: (text) => {
                const incoming = importSettingsProfiles(text, newId);
                const taken = allSettingsProfiles(get().custom).map((p) => p.name);
                const added = incoming.map((p) => {
                    const name = uniqueProfileName(p.name, taken);
                    taken.push(name);
                    return {...p, name};
                });
                set((s) => ({custom: [...s.custom, ...added]}));
                return added.length;
            },
        }),
        {
            name: "ada-settings-profiles",
            version: 1,
            partialize: (s) => ({custom: s.custom, activeId: s.activeId, explicit: s.explicit}),
            merge: (persisted, current) => {
                const p = (persisted ?? {}) as {custom?: unknown; activeId?: unknown; explicit?: unknown};
                const custom = Array.isArray(p.custom)
                    ? p.custom.map((x) => sanitizeSettingsProfile(x, newId())).filter((x): x is SettingsProfile => x !== null)
                    : [];
                const activeId = typeof p.activeId === "string" && settingsProfileById(p.activeId, custom) ? p.activeId : DEFAULT_SETTINGS_PROFILE_ID;
                // Anything but a real boolean -- missing (an older persisted document), or foreign
                // -- is not an explicit choice. If `activeId` above turned out invalid or Default,
                // this flag ends up not mattering anyway: the boot step below only ever looks at
                // it together with `activeId !== DEFAULT_SETTINGS_PROFILE_ID`.
                const explicit = typeof p.explicit === "boolean" ? p.explicit : false;
                return {...current, custom, activeId, explicit};
            },
        },
    ),
);

// Boot: apply ONLY the "grid" section of a settings profile the user EXPLICITLY chose -- never
// the implicit Default, and never any section but "grid" (see this module's header). This is
// actual top-level/import-time code, not a function some caller must remember to invoke -- the
// same way `cameraControlsStore.ts`'s own persisted mapping is already in force as soon as IT is
// imported (zustand's `persist` hydrates synchronously inside `create()`, above).
const bootState = useSettingsProfileStore.getState();
if (bootState.explicit && bootState.activeId !== DEFAULT_SETTINGS_PROFILE_ID) {
    const bootProfile = settingsProfileById(bootState.activeId, bootState.custom);
    if (bootProfile) applySection("grid", bootProfile.sections.grid);
}
