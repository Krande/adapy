// The models open in the viewer, as a feedback item refers to them: each with the scope it was loaded
// from (not the one the storage browser is in now) and what the storage listing said of it when it
// was opened.

import {sourceOrigin} from "@/hooks/fileUrlSync";
import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {useModelState} from "@/state/modelState";
import {useServerInfoStore} from "@/state/serverInfoStore";
import {isLocalSource, localSourceSize, useSourceMarks} from "@/utils/groups/localSources";
import {readSceneRecord, recordedSourceName} from "@/utils/scene/sceneRecord";

import type {ModelRef} from "./modelChoice";

/** A listing read this long after a model was opened no longer tells which version that was. */
const LISTING_TELLS_MS = 60_000;

/** Every name loaded on this page, with when it was and the time storage listed for the file then. */
const opened = new Map<string, {at: number; listed: string | null}>();

const listedTime = (name: string) => useServerInfoStore.getState().serverFileObjects.find((f) => f.name === name)?.lastModified || null;

let following: (() => void) | null = null;

/** Note the version of each model as it is opened, from now on. Idempotent; returns the stop. */
export function followOpenedModels(): () => void {
    if (following) return following;
    const note = (names: ReadonlySet<string>, before: ReadonlySet<string>) => {
        for (const name of names) if (!before.has(name)) opened.set(name, {at: Date.now(), listed: listedTime(name)});
    };
    note(useModelState.getState().loadedSourceNames, new Set());
    const offs = [
        useModelState.subscribe((s, prev) => {
            if (s.loadedSourceNames !== prev.loadedSourceNames) note(s.loadedSourceNames, prev.loadedSourceNames);
        }),
        useServerInfoStore.subscribe((s, prev) => {
            if (s.serverFileObjects === prev.serverFileObjects) return;
            for (const [name, o] of opened) {
                if (o.listed === null && Date.now() - o.at < LISTING_TELLS_MS) o.listed = listedTime(name);
            }
        }),
    ];
    following = () => {
        for (const off of offs) off();
        opened.clear();
        following = null;
    };
    return following;
}

/** The names of every model loaded on this page, closed ones too. */
export const openedNames = (): string[] => [...opened.keys()];

function refOf(name: string): ModelRef {
    if (isLocalSource(name)) {
        const size = localSourceSize(name);
        return {kind: "local", path: name, ...(size === null ? {} : {claimed: {size}})};
    }
    const origin = sourceOrigin(name);
    // Listed once and no longer is: still that file. Restored before storage was listed: on record.
    const recorded = () => readSceneRecord(origin!.scope).models.some((m) => m.kind === "file" && recordedSourceName(m) === name);
    if (origin && (origin.linkable || origin.listed || recorded())) {
        const listed = opened.get(name)?.listed;
        return {kind: "stored", path: name, scope: origin.scope, ...(listed ? {claimed: {last_modified: listed}} : {})};
    }
    return {kind: "other", path: name};
}

/** What is open now: the model on top first, then the others, then the builder's. */
export function openModels(): ModelRef[] {
    const {loadedSourceNames, loadedSourceName} = useModelState.getState();
    const names = [...loadedSourceNames].reverse();
    if (loadedSourceName !== null && loadedSourceNames.has(loadedSourceName)) names.unshift(...names.splice(names.indexOf(loadedSourceName), 1));
    const builder = useCellBuilderStore.getState().active;
    return [...names.map(refOf), ...(builder ? [{kind: "builder" as const, path: builder.name || builder.modelId}] : [])];
}

/** `openModels`, re-rendering when what is open changes. */
export function useOpenModels(): ModelRef[] {
    useModelState((s) => s.loadedSourceNames);
    useModelState((s) => s.loadedSourceName);
    useSourceMarks();
    // (a listing tells which of them are stored)
    useServerInfoStore((s) => s.serverFileObjects);
    useCellBuilderStore((s) => s.active);
    return openModels();
}
