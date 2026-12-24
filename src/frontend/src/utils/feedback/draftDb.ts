// Where the Feedback draft is kept between visits: one IndexedDB table of values by key (a screen
// recording is too large for localStorage). Every call may reject -- no IndexedDB, a full disk, a
// browser that refuses storage -- and `./draftKeeper` then leaves the draft in memory.

export interface DraftBackend {
    get(key: string): Promise<unknown>;
    /** Store all of `values`, or none: a value by key, undefined to remove it. */
    write(values: Readonly<Record<string, unknown>>): Promise<void>;
}

const DB_NAME = "ada-feedback-draft";
const TABLE = "drafts";

export function indexedDbBackend(): DraftBackend {
    let db: Promise<IDBDatabase> | null = null;

    const open = () =>
        (db ??= new Promise<IDBDatabase>((resolve, reject) => {
            // Throws where there is no IndexedDB, or access to it is denied.
            const r = indexedDB.open(DB_NAME, 1);
            r.onupgradeneeded = () => void r.result.createObjectStore(TABLE);
            r.onerror = () => reject(r.error);
            r.onsuccess = () => {
                // The browser may close it (storage cleared, a newer page): open it again next time.
                r.result.onclose = () => (db = null);
                r.result.onversionchange = () => {
                    r.result.close();
                    db = null;
                };
                resolve(r.result);
            };
        }).catch((err) => {
            db = null;
            throw err;
        }));

    const run = async <T>(mode: IDBTransactionMode, ask: (s: IDBObjectStore) => T): Promise<T> => {
        const tx = (await open()).transaction(TABLE, mode);
        return new Promise<T>((resolve, reject) => {
            // Done when the transaction is, not the request: a full disk shows only then.
            tx.oncomplete = () => resolve(asked);
            tx.onabort = tx.onerror = () => reject(tx.error);
            const asked = ask(tx.objectStore(TABLE));
            // Without waiting for the requests' answers: a page that is going away never gets them,
            // and an open transaction is then undone.
            tx.commit?.();
        });
    };

    return {
        get: async (key) => (await run("readonly", (s) => s.get(key))).result as unknown,
        write: (values) =>
            run("readwrite", (s) => {
                for (const [k, v] of Object.entries(values)) {
                    if (v === undefined) s.delete(k);
                    else s.put(v, k);
                }
            }),
    };
}
