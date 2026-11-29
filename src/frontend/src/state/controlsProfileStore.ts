// The controls profiles (utils/camera/controlProfiles.ts): the user's own, and which profile is chosen,
// kept across reloads. The settings a profile holds stay where they always were -- the camera mapping in
// the camera controls store, the keys in the layout prefs -- so everything that reads them is unchanged:
// choosing a profile writes them there. While one of the user's own profiles is chosen, changing the
// camera controls (or, when the profile has keys, a shortcut) changes the profile: that is how a profile is
// edited. A built-in profile never changes; edited, it shows as modified, to be saved as a new profile.
import {create} from "zustand";
import {persist} from "zustand/middleware";

import {layoutStore} from "@/layout/layoutStore";
import {useCameraControlsStore} from "@/state/cameraControlsStore";
import {cloneMapping} from "@/utils/camera/cameraMapping";
import {
    BUILT_IN_PROFILES, DEFAULT_PROFILE_ID, cleanProfileName, importProfiles, sameKeys, sanitizeKeys, sanitizeProfile, uniqueProfileName,
    type ControlsProfile, type KeyOverrides,
} from "@/utils/camera/controlProfiles";

interface ControlsProfileState {
    /** The user's own profiles, in the order made. */
    custom: ControlsProfile[];
    /** The profile chosen last: a built-in's id or one of `custom`'s. */
    activeId: string;
    /** The keys this mechanism itself last wrote into the layout prefs for the active profile
     *  (`choose()`, or a hydrate that found them stale/empty): lets a later hydrate tell "no one
     *  has touched these since" (safe to refresh) from "the user changed them here since"
     *  (left alone; `profileMatches` already shows that as "modified"). Undefined: the active
     *  profile holds no keys, or none has been applied yet this page. */
    appliedKeys?: KeyOverrides;
    /** Choose a profile: its mapping and (when it has them) its keys take effect. */
    choose: (id: string) => void;
    /** A new profile from the settings in force, chosen. `withKeys`: it holds the keys too. Returns its id. */
    createFromCurrent: (name: string, withKeys: boolean) => string;
    /** Rename one of the user's profiles. Returns why not, or null. */
    rename: (id: string, name: string) => string | null;
    /** Delete one of the user's profiles. Deleting the chosen one chooses Default (and applies it). */
    remove: (id: string) => void;
    /** Add the profiles of an exported file. Returns how many; throws with what is wrong with the file. */
    importText: (text: string) => number;
}

const newId = (): string => `p-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

/** Every profile: the built-in ones first. */
export function allProfiles(custom: readonly ControlsProfile[] = useControlsProfileStore.getState().custom): ControlsProfile[] {
    return [...BUILT_IN_PROFILES, ...custom];
}

/** The profile with this id, or null. */
export function profileById(id: string, custom?: readonly ControlsProfile[]): ControlsProfile | null {
    return allProfiles(custom).find((p) => p.id === id) ?? null;
}

/** The keys in force now (the shortcut overrides). */
export function currentKeys(): KeyOverrides {
    return {...(layoutStore.getState().prefs.keyOverrides ?? {})};
}

/** Write a profile's settings where they are read from, and remember the keys as this
 *  mechanism's own (`appliedKeys`), so a later hydrate can tell them from a user edit. */
function applyProfile(p: ControlsProfile): void {
    useCameraControlsStore.getState().setMapping(cloneMapping(p.mapping));
    if (p.keys !== undefined) {
        layoutStore.getState().replaceKeyOverrides(p.keys);
        useControlsProfileStore.setState({appliedKeys: {...p.keys}});
    } else {
        useControlsProfileStore.setState({appliedKeys: undefined});
    }
}

/**
 * The layout prefs (where the keys live, `currentKeys()`) are hydrated from the server
 * AFTER this store's own `activeId` (the browser's), and a local launcher may give each document
 * its own fresh server-side storage -- so a profile chosen before comes back with no keys there
 * yet, and must be re-applied once hydrate has run, without the user choosing it again.
 *
 * Also fixes the second bug the same hydrate caused: `follow()` (below) used to run on this very
 * change and overwrite a custom profile's own `keys` with whatever the server just loaded (often
 * empty). The hydrate subscription below calls this INSTEAD of `follow()`, so hydrating never
 * edits a profile; only a later, real key edit does.
 *
 * Safe to refresh (the server's copy is stale or missing) is told from "the user changed the keys
 * here since the last apply" by comparing against `appliedKeys`: equal (or never applied) is safe;
 * different is a live edit, left alone -- `profileMatches` already shows it as "modified". But an
 * EMPTY `loaded` (no keys recorded server-side at all) is always safe to refresh, whatever
 * `appliedKeys` says: a document that gets its own fresh storage (every workbook does) comes back
 * this way, and `appliedKeys` is kept in the BROWSER, so it can easily outlive that one document --
 * it may still hold the profile's keys from the last document that used this browser/origin. With
 * no bytes at all from the server, there is no edit to protect; without this, the profile's keys
 * would stay unapplied until the user chose it again (GeniE -> Default -> GeniE).
 */
function reapplyKeysAfterHydrate(): void {
    const {activeId, custom, appliedKeys} = useControlsProfileStore.getState();
    const p = profileById(activeId, custom);
    if (!p || p.keys === undefined) return;
    const loaded = currentKeys();
    const freshAndEmpty = Object.keys(loaded).length === 0;
    if (!freshAndEmpty && appliedKeys !== undefined && !sameKeys(loaded, appliedKeys)) return;
    if (sameKeys(loaded, p.keys)) {
        useControlsProfileStore.setState({appliedKeys: {...p.keys}});
        return;
    }
    layoutStore.getState().replaceKeyOverrides(p.keys);
    useControlsProfileStore.setState({appliedKeys: {...p.keys}});
}

export const useControlsProfileStore = create<ControlsProfileState>()(
    persist(
        (set, get) => ({
            custom: [],
            activeId: DEFAULT_PROFILE_ID,
            choose: (id) => {
                const p = profileById(id, get().custom);
                if (!p) return;
                set({activeId: id});
                applyProfile(p);
            },
            createFromCurrent: (name, withKeys) => {
                const taken = allProfiles(get().custom).map((p) => p.name);
                const clean = uniqueProfileName(cleanProfileName(name) ?? "My controls", taken);
                const profile: ControlsProfile = {
                    id: newId(),
                    name: clean,
                    mapping: cloneMapping(useCameraControlsStore.getState().mapping),
                    ...(withKeys ? {keys: currentKeys()} : {}),
                };
                set((s) => ({custom: [...s.custom, profile], activeId: profile.id}));
                return profile.id;
            },
            rename: (id, name) => {
                const clean = cleanProfileName(name);
                if (!clean) return "A profile needs a name.";
                const custom = get().custom;
                if (!custom.some((p) => p.id === id)) return "Only your own profiles can be renamed.";
                if (allProfiles(custom).some((p) => p.id !== id && p.name.toLowerCase() === clean.toLowerCase())) return `There is already a profile called "${clean}".`;
                set({custom: custom.map((p) => (p.id === id ? {...p, name: clean} : p))});
                return null;
            },
            remove: (id) => {
                const custom = get().custom;
                if (!custom.some((p) => p.id === id)) return;
                set({custom: custom.filter((p) => p.id !== id)});
                if (get().activeId === id) get().choose(DEFAULT_PROFILE_ID);
            },
            importText: (text) => {
                const incoming = importProfiles(text, newId);
                const taken = allProfiles(get().custom).map((p) => p.name);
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
            name: "ada-controls-profiles",
            version: 1,
            partialize: (s) => ({custom: s.custom, activeId: s.activeId, appliedKeys: s.appliedKeys}),
            merge: (persisted, current) => {
                const p = (persisted ?? {}) as {custom?: unknown; activeId?: unknown; appliedKeys?: unknown};
                const custom = Array.isArray(p.custom)
                    ? p.custom.map((x) => sanitizeProfile(x, newId())).filter((x): x is ControlsProfile => x !== null)
                    : [];
                const activeId = typeof p.activeId === "string" && profileById(p.activeId, custom) ? p.activeId : DEFAULT_PROFILE_ID;
                return {...current, custom, activeId, appliedKeys: sanitizeKeys(p.appliedKeys)};
            },
        },
    ),
);

// Editing: while one of the user's own profiles is chosen, it follows the settings.
function follow(change: (p: ControlsProfile) => ControlsProfile | null): void {
    const {custom, activeId} = useControlsProfileStore.getState();
    const i = custom.findIndex((p) => p.id === activeId);
    if (i < 0) return;
    const next = change(custom[i]);
    if (!next) return;
    useControlsProfileStore.setState({custom: custom.map((p, k) => (k === i ? next : p))});
}
useCameraControlsStore.subscribe((s, prev) => {
    if (s.mapping !== prev.mapping) follow((p) => ({...p, mapping: cloneMapping(s.mapping)}));
});
layoutStore.subscribe((s, prev) => {
    // A hydrate (the server's layout prefs arriving, however late) never edits a profile --
    // it re-applies the active one's keys instead (`reapplyKeysAfterHydrate`), whatever the prefs
    // just came back with. Only a later, real change (the shortcuts dialog, another `choose()`)
    // runs `follow()`, which is what keeps a custom profile in step with the user's own edits.
    if (!prev.hydrated && s.hydrated) {
        reapplyKeysAfterHydrate();
        return;
    }
    if (s.prefs.keyOverrides !== prev.prefs.keyOverrides) follow((p) => (p.keys === undefined ? null : {...p, keys: {...(s.prefs.keyOverrides ?? {})}}));
});
