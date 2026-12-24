// The model cache's entries in IndexedDB, and whose they are. The database is shared by every tab of
// this origin and outlives them, while an entry is of use only to the page that wrote it (a model's
// key is made up per load). So each page writes under a name of its own and holds a Web Lock of that
// name for as long as it is open: the browser releases it when the page goes, however it goes. An
// entry whose lock nobody holds was left behind, and the next page to start deletes it.
import type {ModelData} from "./modelCache.worker";

/** The table of entries (Dexie's `Table`, as far as it is used here). */
export interface RecordTable {
    get(key: string): Promise<ModelData | undefined>;
    put(entry: ModelData): Promise<unknown>;
    delete(key: string): Promise<unknown>;
    bulkDelete(keys: string[]): Promise<unknown>;
    keys(): Promise<string[]>;
}

/** What is used of `navigator.locks`. */
export interface Locks {
    request(name: string, callback: () => Promise<unknown>): Promise<unknown>;
    query(): Promise<{held?: {name?: string}[]}>;
}

const LOCK_PREFIX = "ada-model-cache:";
/** Between the page's name and the model's key; not in the former. */
const SEPARATOR = "|";

export class ModelRecords {
    private readonly prefix: string;
    /** Whether this page may write: it holds its lock, so no other page takes its entries for left ones. */
    private readonly owned: Promise<boolean>;
    /** One operation after another: a model's removal must not overtake the write it follows. */
    private queue: Promise<unknown>;

    constructor(private readonly table: RecordTable, private readonly locks: Locks | undefined, page: string) {
        this.prefix = page + SEPARATOR;
        this.owned = this.hold(LOCK_PREFIX + page);
        this.queue = this.owned.then(() => this.clearLeft()).catch(warn("clearing what earlier visits left"));
    }

    /** Store a model's entry. Returns at once: nothing waits for the disk, and a refused write is only logged. */
    put(entry: ModelData): void {
        void this.run(() => this.table.put({...entry, key: this.prefix + entry.key})).catch(warn(`storing ${entry.key}`));
    }

    remove(key: string): void {
        void this.run(() => this.table.delete(this.prefix + key)).catch(warn(`removing ${key}`));
    }

    async get(key: string): Promise<ModelData | undefined> {
        const entry = await this.run(() => this.table.get(this.prefix + key));
        return entry && {...entry, key};
    }

    /** The keys of this page's models. */
    async keys(): Promise<string[]> {
        const all = (await this.run(() => this.table.keys())) ?? [];
        return all.filter((k) => k.startsWith(this.prefix)).map((k) => k.slice(this.prefix.length));
    }

    private run<T>(operation: () => Promise<T>): Promise<T | undefined> {
        const done = this.queue.then(async () => ((await this.owned) ? operation() : undefined));
        this.queue = done.catch(() => undefined);
        return done;
    }

    /** Take this page's lock and keep it. False where there are no locks (a page not served securely):
     *  then nothing is written, as nobody could tell later that it was left behind. */
    private hold(name: string): Promise<boolean> {
        const locks = this.locks;
        if (!locks) return Promise.resolve(false);
        return new Promise((resolve) => {
            const held = () => {
                resolve(true);
                return new Promise<never>(() => {});
            };
            // Refused (an origin of its own, a sandboxed frame), thrown or rejected.
            Promise.resolve()
                .then(() => locks.request(name, held))
                .catch(() => resolve(false));
        });
    }

    private async clearLeft(): Promise<void> {
        // The entries first, the locks after: a page takes its lock before it writes, so the page of
        // any entry read here holds its lock by now, unless it has gone.
        const keys = await this.table.keys();
        if (!keys.length) return;
        const held = (await this.owned) ? ((await this.locks!.query()).held ?? []) : [];
        const open = new Set(held.map((lock) => lock.name));
        const left = keys.filter((key) => {
            // Without a page's name: written before entries had one, when nothing removed them.
            const at = key.indexOf(SEPARATOR);
            return at < 0 || !open.has(LOCK_PREFIX + key.slice(0, at));
        });
        if (left.length) await this.table.bulkDelete(left);
    }
}

function warn(what: string): (err: unknown) => void {
    return (err) => console.warn(`[model cache] ${what} in IndexedDB failed; picking does not need it:`, err);
}
