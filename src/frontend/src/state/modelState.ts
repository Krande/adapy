// modelStore.ts
import {create} from 'zustand';
import * as THREE from 'three';
import {SceneOperations} from "../flatbuffers/scene/scene-operations";
import {FilePurpose} from "../flatbuffers/base/file-purpose";
import {useLineageStore} from './lineageStore';
import {loadedSourceGroups, useModelSessionStore} from './modelSession';
import {noteSceneContent, setSceneOffset, useSceneFrameStore, type SceneOffset} from './sceneFrameStore';
import {setSourceExtension} from './sourceExtensions';
import {emitCoreEvent} from '@/coreState/events';

export interface ModelState {
    modelUrl: string | null;
    scene_action: SceneOperations | null;
    model_type: FilePurpose | null;
    userdata: any;
    /** The scene frame's offset (world = model + translation), mirrored from state/sceneFrameStore,
     *  which owns it. Read it there (`sceneOffset()`); place content with `placeInSceneFrame`. */
    translation: THREE.Vector3 | null;
    boundingBox: THREE.Box3 | null;
    zIsUp: boolean;
    defaultOrbitController: boolean;
    // Source key (storage filename) currently rendered in the viewer.
    // Tracked separately from `modelUrl` because that one's a transient
    // blob: URL and the storage browser needs the durable name to
    // render its "loaded" marker.
    loadedSourceName: string | null;
    // All source keys currently overlaid in the scene. The set
    // grows as the user toggles checkboxes in StorageBrowser; the
    // group references live on `loadedSourceGroups` (kept off the
    // store to avoid stuffing THREE.Object3D refs into zustand).
    loadedSourceNames: ReadonlySet<string>;

    // A source's glTF `asset.extras`, by source name: whatever a procedural engine
    // embedded in the compiled GLB that core itself does not interpret (e.g. an engine's
    // generated grid, under the `generated_grid` key) — core only carries it, keyed by
    // the source name setupModelLoaderAsync loaded it under, for a plugin to read back
    // (see `getAssetExtras` on `@/viewer-core/scene`). Cleared when the source unloads.
    assetExtrasByName: Readonly<Record<string, Readonly<Record<string, unknown>>>>;

    // Functions to set the state
    setModelUrl: (
        url: string | null,
        scene_action: SceneOperations | null,
    ) => void;
    /** Sets the frame's offset outright (handed to state/sceneFrameStore). Older code and tests;
     *  work that holds the frame on purpose pins it there instead (`pinSceneFrame`). */
    setTranslation: (translation: THREE.Vector3) => void;
    setBoundingBox: (boundingBox: THREE.Box3) => void;
    setUserData: (userdata: any) => void;
    setZIsUp: (zIsUp: boolean) => void;
    setDefaultOrbitController: (OrbitController: boolean) => void;
    setLoadedSourceName: (name: string | null) => void;
    /** Record (or, with `null`/an empty object, clear) `sourceName`'s glTF `asset.extras`. */
    setAssetExtras: (sourceName: string, extras: Record<string, unknown> | null | undefined) => void;
    // Multi-model overlay tracking
    registerLoadedSource: (name: string, group: THREE.Group) => void;
    /** A source whose model a viewport holds itself, with no three.js group to keep: it is listed as
     *  loaded, and what works by a source's name (export, unload) works for it. */
    registerLoadedSourceName: (name: string) => void;
    unregisterLoadedSource: (name: string) => THREE.Group | null;
    clearLoadedSources: () => void;
}

// Source-name → THREE.Group lookup. The map itself belongs to the open
// ``ModelSession`` now (state/modelSession) — so a closed session drops the
// group pointers along with the rest of the model's identity, instead of
// leaving them for the next teardown path to remember. Still exported from
// here, and still outside the zustand store, because the reasons for both are
// unchanged: eight modules import it by this name, and nothing re-renders off
// THREE.Object3D pointers. The store carries the *names* (so React re-renders
// the storage list checkboxes) and the session carries the pointers.
export { loadedSourceGroups } from './modelSession';

export const useModelState = create<ModelState>((set) => ({
    modelUrl: null,
    scene_action: null,
    userdata: null,
    translation: null,
    boundingBox: null,
    zIsUp: true, // default to Z being up
    defaultOrbitController: true,
    model_type: null,
    loadedSourceName: null,
    loadedSourceNames: new Set<string>(),
    assetExtrasByName: {},

    setModelUrl: (url, scene_action) =>
        set({
            modelUrl: url,
            scene_action: scene_action,
        }),
    setTranslation: (translation) => set({translation}),
    setBoundingBox: (boundingBox) => set({boundingBox}),
    setUserData: (userdata) => set({userdata}),
    setZIsUp: (zIsUp) => set({zIsUp}),
    setDefaultOrbitController: (OrbitController) => set({defaultOrbitController: OrbitController}),
    setLoadedSourceName: (name) => {
        // Replace semantic: this is what the legacy single-model
        // load path (view_file_object_from_server / replace_model)
        // calls on success. Wipes any prior overlay set so the
        // storage list checkboxes only show the single just-loaded
        // file as active. Opening a session is what drops the group
        // refs — the previous models are about to leave the scene
        // anyway — and it is the point at which the viewer knows
        // which model it is showing.
        if (name === null) {
            useModelSessionStore.getState().close();
        } else {
            useModelSessionStore.getState().open({sourceName: name});
        }
        set({
            loadedSourceName: name,
            loadedSourceNames: name === null ? new Set<string>() : new Set([name]),
        });
    },
    setAssetExtras: (sourceName, extras) =>
        set((s) => {
            if (!extras || Object.keys(extras).length === 0) {
                if (!(sourceName in s.assetExtrasByName)) return {};
                const {[sourceName]: _dropped, ...next} = s.assetExtrasByName;
                return {assetExtrasByName: next};
            }
            return {assetExtrasByName: {...s.assetExtrasByName, [sourceName]: extras}};
        }),
    registerLoadedSource: (name, group) => {
        // Opens a session when there is none: the websocket REPLACE path
        // registers its group without naming the model first, and an overlay
        // can be the first thing in an empty scene.
        const session = useModelSessionStore.getState().ensure();
        session.groups.set(name, group);
        session.identity.sourceName ??= name;
        // Trigger lineage registration if the loader stashed extension
        // data on this group. Dynamic import avoids a require cycle
        // (lineage helpers also reach into modelState for the active
        // file). Fire-and-forget; the lineage map is non-critical so a
        // failure here mustn't block the source registration.
        const ext = (group as any)?.children?.[0]?.userData?.__adaExt
            ?? (group as any)?.userData?.__adaExt;
        const gltf = (group as any)?.children?.[0]?.userData?.__adaGltf
            ?? (group as any)?.userData?.__adaGltf;
        if (ext && gltf) {
            void import('@/utils/lineage/registerLineageFromExtension').then(({registerLineageFromExtension}) =>
                registerLineageFromExtension({
                    // three's GLTFLoader hands a buffer view back as its own ArrayBuffer.
                    bufferView: async (index) => {
                        const buf = await gltf.parser.getDependency('bufferView', index);
                        return buf instanceof ArrayBuffer ? buf : null;
                    },
                    extension: ext,
                    fileName: name,
                    root: group,
                }),
            ).catch((err) => console.warn('lineage: register failed for', name, err))
                .finally(() => {
                    // Lineage was the last consumer of the GLTFLoader parser. Dropping
                    // the stashed reference releases the parser's caches INCLUDING the
                    // raw GLB body ArrayBuffer (the geometry attributes own their own
                    // copies) — on a multi-hundred-MB model this is the difference
                    // between the binary staying resident forever and being GC'd.
                    const holders = [(group as any)?.children?.[0]?.userData, (group as any)?.userData];
                    for (const ud of holders) {
                        if (ud && '__adaGltf' in ud) delete ud.__adaGltf;
                    }
                });
            // Build the reverse member→connection index so the
            // selection inspector can show "Connections (N)" for a
            // clicked beam/plate without re-reading the GLB.
            // Synchronous + cheap (small dict walk); kept as this
            // source's, beside the other loaded sources' connections.
            void import('@/state/connectionGraphStore').then(({useConnectionGraphStore}) => {
                useConnectionGraphStore.getState().register(name, ext);
            }).catch((err) => console.warn('connection graph: build failed for', name, err));
        }
        set((s) => {
            const next = new Set(s.loadedSourceNames);
            next.add(name);
            return {loadedSourceNames: next, loadedSourceName: name};
        });
    },
    registerLoadedSourceName: (name) => {
        const session = useModelSessionStore.getState().ensure();
        session.identity.sourceName ??= name;
        set((s) => {
            if (s.loadedSourceNames.has(name) && s.loadedSourceName === name) return {};
            const next = new Set(s.loadedSourceNames);
            next.add(name);
            return {loadedSourceNames: next, loadedSourceName: name};
        });
    },
    unregisterLoadedSource: (name) => {
        const group = loadedSourceGroups.get(name) ?? null;
        loadedSourceGroups.delete(name);
        // Drop this file's lineage entries so a future click in another
        // file doesn't try to jump to a model that's no longer in the
        // scene. Symmetric to register-on-load in setupModelLoaderAsync.
        useLineageStore.getState().unregister(name);
        setSourceExtension(name, null);
        set((s) => {
            let extrasByName = s.assetExtrasByName;
            if (name in extrasByName) {
                const {[name]: _dropped, ...rest} = extrasByName;
                extrasByName = rest;
            }
            if (!s.loadedSourceNames.has(name)) return {assetExtrasByName: extrasByName};
            const next = new Set(s.loadedSourceNames);
            next.delete(name);
            // If the just-removed name was the highlighted one, fall
            // back to whatever's still loaded (Set iteration order
            // is insertion order in modern JS).
            const newHighlight =
                s.loadedSourceName === name
                    ? (next.size ? Array.from(next).pop() ?? null : null)
                    : s.loadedSourceName;
            return {loadedSourceNames: next, loadedSourceName: newHighlight, assetExtrasByName: extrasByName};
        });
        return group;
    },
    clearLoadedSources: () => {
        // Ends the session outright: its one caller (clearScene, which
        // every clear and replace takes) is tearing the scene down, and goes on to
        // call clearActiveFeaStreaming, which closes it too. Closing here as
        // well keeps the group refs from outliving the model by those few
        // lines.
        useModelSessionStore.getState().close();
        useLineageStore.getState().clear();
        set({loadedSourceNames: new Set<string>(), loadedSourceName: null, assetExtrasByName: {}});
    },
}));

// `translation` MIRRORS the scene frame (state/sceneFrameStore), which owns the offset and its
// lifecycle: the frame's changes are copied here, and a write here (older code, a test) is handed to
// the frame. Compared by value both ways, so neither copy echoes back.
const sameOffset = (t: THREE.Vector3 | null, o: SceneOffset | null): boolean =>
    t === null ? o === null : o !== null && t.x === o[0] && t.y === o[1] && t.z === o[2];

useSceneFrameStore.subscribe((s, prev) => {
    if (s.offset === prev.offset) return;
    if (sameOffset(useModelState.getState().translation, s.offset)) return;
    useModelState.setState({translation: s.offset ? new THREE.Vector3(s.offset[0], s.offset[1], s.offset[2]) : null});
});

useModelState.subscribe((s, prev) => {
    if (s.translation !== prev.translation && !sameOffset(s.translation, useSceneFrameStore.getState().offset)) {
        setSceneOffset(s.translation ? [s.translation.x, s.translation.y, s.translation.z] : null);
    }
    // The frame lasts as long as content placed in it is on screen (unless pinned): the last loaded
    // source leaving, by whatever route, releases it.
    if (s.loadedSourceNames !== prev.loadedSourceNames && (s.loadedSourceNames.size > 0) !== (prev.loadedSourceNames.size > 0)) {
        noteSceneContent(s.loadedSourceNames.size > 0);
    }
    // `model.loaded` (@/viewer-core/state): every load path -- a replace, an overlay, a viewport
    // that holds its models itself -- ends by adding the source's name here, so this is the one
    // place that sees them all. Once per name that joins the set.
    if (s.loadedSourceNames !== prev.loadedSourceNames) {
        const count = s.loadedSourceNames.size;
        for (const name of s.loadedSourceNames) {
            if (!prev.loadedSourceNames.has(name)) emitCoreEvent('model.loaded', {sourceName: name, count});
        }
    }
});

/** `sourceName`'s glTF `asset.extras`, or undefined when none were read (no extras, or
 * the source hasn't loaded through `setupModelLoaderAsync`). Re-exported on
 * `@/viewer-core/scene` for a plugin that reads an engine-specific key out of it (e.g.
 * an engine's `generated_grid`), which core itself does not interpret. */
export function getAssetExtras(sourceName: string): Readonly<Record<string, unknown>> | undefined {
    return useModelState.getState().assetExtrasByName[sourceName];
}
