import {createJSONStorage} from "zustand/middleware";

const kept = new Map<string, string>();
const pageStorage = {
    getItem: (key: string) => kept.get(key) ?? null,
    setItem: (key: string, value: string) => void kept.set(key, value),
    removeItem: (key: string) => void kept.delete(key),
};

const held = new Set<string>();

/** Keep what is stored under `names` as it is until the returned release is called: a store may then
 *  show settings that are not the user's own without losing theirs. */
export function holdKept(names: readonly string[]): () => void {
    for (const n of names) held.add(n);
    return () => {
        for (const n of names) held.delete(n);
    };
}

function holding(storage: typeof pageStorage | Storage) {
    return {
        getItem: (key: string) => storage.getItem(key),
        setItem: (key: string, value: string) => {
            if (!held.has(key)) storage.setItem(key, value);
        },
        removeItem: (key: string) => storage.removeItem(key),
    };
}

/** Where a persisted store keeps its settings: the browser's storage, or, where there is none (a worker, a
 *  test), the page's memory. */
export const browserStorage = <T>() => createJSONStorage<T>(() => holding(typeof localStorage === "undefined" ? pageStorage : localStorage));
