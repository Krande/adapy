// The Feedback panel's draft in memory (kept while the panel is closed; `./draftKeeper` also keeps it
// in the browser), and whether the panel is offered at all (`GET /api/feedback/config`).

import {create} from "zustand";

import {feedbackApi, type FeedbackCategory, type FeedbackConfig} from "@/services/api/feedback";
import {runtime} from "@/runtime/config";

import type {ModelChoice, ModelRef} from "./modelChoice";
import type {TraceDoc} from "./traceBuilder";

export interface DraftImage {
    /** A data URL. */
    dataUrl: string;
    name: string;
    bytes: number;
}

/** What the user made: everything that is kept, and nothing else. */
export interface DraftData {
    category: FeedbackCategory;
    summary: string;
    notes: string;
    expected: string;
    steps: string;
    includeTrail: boolean;
    images: readonly DraftImage[];
    trace: TraceDoc | null;
    video: Blob | null;
    recordingNote: string | null;
    /** What the user changed of the models it refers to; null: it follows what is open. */
    about: ModelChoice | null;
    /** Those of its models to share with the admins (`./shareChoice`). None in a new draft, whatever the last
     *  one had. */
    shared: readonly ModelRef[];
}

/** Where the draft is safe: not known yet, in this browser, or only in this page's memory. */
export type DraftKeeping = "pending" | "browser" | "memory";

export interface FeedbackDraftState extends DraftData {
    /** What was set since the page loaded (or since the last reset), whatever its value: a stored
     *  draft read later does not replace it. */
    changed: Partial<Record<keyof DraftData, true>>;
    /** Counts the resets: a stored draft read after one is not brought back. */
    resets: number;
    keeping: DraftKeeping;
    set: (patch: Partial<DraftData>) => void;
    /** Empty the draft. `keep`: what stays (a recording that was not sent). */
    reset: (keep?: Partial<DraftData>) => void;
}

export const EMPTY_DRAFT: DraftData = {
    category: "bug",
    summary: "",
    notes: "",
    expected: "",
    steps: "",
    includeTrail: true,
    images: [],
    trace: null,
    video: null,
    recordingNote: null,
    about: null,
    shared: [],
};

export const DRAFT_KEYS = Object.keys(EMPTY_DRAFT) as (keyof DraftData)[];

const changedBy = (patch: Partial<DraftData>) => Object.fromEntries(Object.keys(patch).map((k) => [k, true]));

export const createDraftStore = () =>
    create<FeedbackDraftState>()((set) => ({
        ...EMPTY_DRAFT,
        changed: {},
        resets: 0,
        keeping: "pending",
        set: (patch) => set((s) => ({...patch, changed: {...s.changed, ...changedBy(patch)}})),
        reset: (keep = {}) => set((s) => ({...EMPTY_DRAFT, ...keep, changed: changedBy(keep), resets: s.resets + 1, keeping: "pending"})),
    }));

export const useFeedbackDraft = createDraftStore();

/** Nothing the user would miss: no text, no attachment and no model taken out or chosen (a category
 *  alone is no draft). */
export function isEmptyDraft(d: DraftData): boolean {
    return ![d.summary, d.notes, d.expected, d.steps].some((t) => t.trim()) && !d.images.length && !d.trace && !d.video && !d.about;
}

// ── Is the panel offered? ───────────────────────────────────────────────────────────────────────

interface FeedbackConfigState {
    /** What the server said; null while it has not (being read, or the read failed). */
    config: FeedbackConfig | null;
    /** The last read failed. Not an answer: the next `load` asks again. */
    failed: boolean;
    load: () => Promise<FeedbackConfig>;
}

let loading: Promise<FeedbackConfig> | null = null;
let retryArmed = false;

/** Ask again when the connection or the user comes back, so one failed read does not hide the
 *  Feedback button for as long as the page is open. */
function retryLater(load: () => Promise<unknown>): void {
    if (retryArmed || typeof window === "undefined") return;
    retryArmed = true;
    const again = () => {
        retryArmed = false;
        window.removeEventListener("online", again);
        window.removeEventListener("focus", again);
        void load();
    };
    window.addEventListener("online", again);
    window.addEventListener("focus", again);
}

export const useFeedbackConfig = create<FeedbackConfigState>()((set, get) => ({
    config: null,
    failed: false,
    load: () => {
        const have = get().config;
        if (have) return Promise.resolve(have);
        if (!runtime.isRestMode()) {
            const off = {enabled: false};
            set({config: off, failed: false});
            return Promise.resolve(off);
        }
        if (get().failed) set({failed: false});
        loading ??= feedbackApi.config().then(
            (config) => {
                loading = null;
                set({config, failed: false});
                return config;
            },
            () => {
                loading = null;
                set({failed: true});
                retryLater(get().load);
                return {enabled: false};
            },
        );
        return loading;
    },
}));

/** Is the panel offered now (without waiting)? False until the config has been read. */
export function feedbackOffered(): boolean {
    return useFeedbackConfig.getState().config?.enabled === true;
}
