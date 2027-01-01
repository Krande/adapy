// Keeps the Feedback draft (`./draftStore`) in this browser until it is sent or cleared: read once
// per user, then written shortly after each change and at once when the page is hidden.
//
// A draft belongs to one server and one signed-in user; until the user is known nothing is read or
// written. It is stored in two parts, text and files, so typing does not write a 20 MB recording
// again. Writes run one after another in the order of the changes, so a slow older one never lands
// on a newer one or on a cleared draft.

import {runtime} from "@/runtime/config";
import {useMeStore} from "@/state/meStore";

import {indexedDbBackend, type DraftBackend} from "./draftDb";
import {createDraftStore, DRAFT_KEYS, EMPTY_DRAFT, isEmptyDraft, useFeedbackDraft, type DraftData} from "./draftStore";
import {CATEGORIES} from "./feedbackModel";
import {readChoice, readShared} from "./modelChoice";
import {TRACE_FORMAT} from "./traceBuilder";

const VERSION = 1;
export const DRAFT_WRITE_DELAY_MS = 500;

const TEXT_KEYS = ["summary", "notes", "expected", "steps"] as const;
const FILE_KEYS = ["images", "trace", "video", "recordingNote"] as const;
type TextPart = Pick<DraftData, "category" | "includeTrail" | "about" | "shared" | (typeof TEXT_KEYS)[number]>;
type FilesPart = Pick<DraftData, (typeof FILE_KEYS)[number]>;

const textOf = (d: DraftData): TextPart => ({
    category: d.category,
    includeTrail: d.includeTrail,
    summary: d.summary,
    notes: d.notes,
    expected: d.expected,
    steps: d.steps,
    about: d.about,
    shared: d.shared,
});
const filesOf = (d: DraftData): FilesPart => ({images: d.images, trace: d.trace, video: d.video, recordingNote: d.recordingNote});

const isRecord = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object";

/** A stored text part, or null when it is none this version knows. */
export function readTextPart(v: unknown): TextPart | null {
    if (!isRecord(v) || v.v !== VERSION) return null;
    if (TEXT_KEYS.some((k) => typeof v[k] !== "string") || typeof v.includeTrail !== "boolean") return null;
    if (!CATEGORIES.some((c) => c.id === v.category)) return null;
    // (a draft from before there was a choice has none)
    const about = readChoice(v.about);
    return {...textOf(v as unknown as DraftData), about, shared: about ? readShared(v.shared) : []};
}

/** A stored files part, or null when it is none this version knows. */
export function readFilesPart(v: unknown): FilesPart | null {
    if (!isRecord(v) || v.v !== VERSION || !Array.isArray(v.images)) return null;
    const image = (i: unknown) =>
        isRecord(i) && typeof i.dataUrl === "string" && i.dataUrl.startsWith("data:image/") && typeof i.name === "string" && typeof i.bytes === "number";
    if (!v.images.every(image)) return null;
    if (v.trace !== null && !(isRecord(v.trace) && v.trace.format === TRACE_FORMAT && Array.isArray(v.trace.events))) return null;
    if (v.video !== null && !(v.video instanceof Blob)) return null;
    if (v.recordingNote !== null && typeof v.recordingNote !== "string") return null;
    return filesOf(v as unknown as DraftData);
}

export interface DraftKeeper {
    /** Whose draft this is (server and user), or null while that is not known. */
    setOwner: (owner: string | null) => Promise<void>;
    /** Write what is waiting now; resolves when all writes are done. */
    flush: () => Promise<void>;
}

export function createDraftKeeper(store: ReturnType<typeof createDraftStore>, backend: DraftBackend, delayMs = DRAFT_WRITE_DELAY_MS): DraftKeeper {
    let owner: string | null = null;
    /** The owner's stored draft has been read: only then may it be written over. */
    let ready = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let queue: Promise<void> = Promise.resolve();
    /** The files part as it is stored, by reference. */
    let storedFiles: FilesPart | null = null;

    const write = async (to: string, d: DraftData): Promise<void> => {
        const [textKey, filesKey] = [`${to}|text`, `${to}|files`];
        const empty = isEmptyDraft(d);
        const text = {v: VERSION, ...textOf(d)};
        const files = filesOf(d);
        let ok = true;
        try {
            if (empty) await backend.write({[textKey]: undefined, [filesKey]: undefined});
            else if (storedFiles && FILE_KEYS.every((k) => files[k] === storedFiles![k])) await backend.write({[textKey]: text});
            else await backend.write({[textKey]: text, [filesKey]: {v: VERSION, ...files}});
            storedFiles = empty ? null : files;
        } catch {
            ok = false;
            storedFiles = null;
            // No room for the files, maybe: the text at least.
            if (!empty) await backend.write({[textKey]: text}).catch(() => undefined);
        }
        if (to === owner) store.setState({keeping: ok ? "browser" : "memory"});
    };

    const enqueue = () => {
        if (timer) clearTimeout(timer);
        timer = null;
        if (owner === null || !ready) return;
        const to = owner;
        const now = store.getState();
        queue = queue.then(() => write(to, now));
    };

    store.subscribe((s, prev) => {
        if (!ready || DRAFT_KEYS.every((k) => s[k] === prev[k])) return;
        // Emptied (sent, or cleared): at once, and any waiting write is dropped.
        if (s.resets !== prev.resets) return enqueue();
        timer ??= setTimeout(enqueue, delayMs);
    });

    const load = async (of: string): Promise<void> => {
        const resets = store.getState().resets;
        let text: TextPart | null;
        let files: FilesPart | null;
        try {
            text = readTextPart(await backend.get(`${of}|text`));
            files = readFilesPart(await backend.get(`${of}|files`));
        } catch {
            if (of === owner) store.setState({keeping: "memory"});
            return;
        }
        if (of !== owner) return;
        const s = store.getState();
        const patch: Partial<DraftData> = {};
        if (s.resets === resets) {
            // What was entered while the stored draft was being read wins; images are added up.
            if (text) {
                for (const k of TEXT_KEYS) if (!s[k].trim()) patch[k] = text[k];
                if (!s.changed.category) patch.category = text.category;
                if (!s.changed.includeTrail) patch.includeTrail = text.includeTrail;
                if (!s.changed.about) Object.assign(patch, {about: text.about, shared: text.shared});
            }
            if (files) {
                patch.images = s.images.length ? [...files.images, ...s.images] : files.images;
                if (!s.trace) Object.assign(patch, {trace: files.trace, video: files.video, recordingNote: files.recordingNote});
            }
        }
        const entered = DRAFT_KEYS.some((k) => s[k] !== EMPTY_DRAFT[k]);
        store.setState({...patch, ...(text || files ? {keeping: "browser" as const} : {})});
        if (files && !entered) storedFiles = filesOf(store.getState());
        ready = true;
        if (entered || s.resets !== resets) enqueue();
    };

    return {
        async setOwner(next) {
            if (next === owner) return;
            if (owner !== null) {
                // Another user in the same page: the first one's draft is stored and leaves the memory.
                enqueue();
                ready = false;
                store.getState().reset();
            }
            await queue;
            owner = next;
            ready = false;
            storedFiles = null;
            if (next !== null) await load(next);
        },
        flush() {
            if (timer) enqueue();
            return queue;
        },
    };
}

/** The key of `sub`'s draft on this server. */
export function draftOwner(apiBase: string, pageUrl: string, sub: string | null): string | null {
    return sub ? `${new URL(apiBase, pageUrl).href}|${sub}` : null;
}

let started = false;

/** Keep the panel's draft from now on (once per page; the panel calls it when it opens). */
export function keepFeedbackDraft(): void {
    if (started || typeof window === "undefined") return;
    started = true;
    const keeper = createDraftKeeper(useFeedbackDraft, indexedDbBackend());
    const follow = (sub: string | null) => void keeper.setOwner(draftOwner(runtime.apiBase(), window.location.href, sub));
    follow(useMeStore.getState().sub);
    useMeStore.subscribe((s, prev) => {
        if (s.sub !== prev.sub) follow(s.sub);
    });
    window.addEventListener("pagehide", () => void keeper.flush());
    document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "hidden") void keeper.flush();
    });
}
