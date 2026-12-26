import {createJSONStorage} from "zustand/middleware";

const kept = new Map<string, string>();
const pageStorage = {
    getItem: (key: string) => kept.get(key) ?? null,
    setItem: (key: string, value: string) => void kept.set(key, value),
    removeItem: (key: string) => void kept.delete(key),
};

/** Where a persisted store keeps its settings: the browser's storage, or, where there is none (a worker, a
 *  test), the page's memory. */
export const browserStorage = <T>() => createJSONStorage<T>(() => (typeof localStorage === "undefined" ? pageStorage : localStorage));
