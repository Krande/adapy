// The Feedback panel's draft, kept while the panel is closed for a recording (or by accident), and
// whether the panel is offered at all (`GET /api/feedback/config`, read once per session).

import {create} from "zustand";

import {feedbackApi, type FeedbackCategory, type FeedbackConfig} from "@/services/api/feedback";
import {runtime} from "@/runtime/config";

import type {TraceDoc} from "./traceBuilder";

export interface DraftImage {
    /** A data URL. */
    dataUrl: string;
    name: string;
    bytes: number;
}

export interface FeedbackDraftState {
    category: FeedbackCategory;
    summary: string;
    notes: string;
    expected: string;
    steps: string;
    images: readonly DraftImage[];
    trace: TraceDoc | null;
    video: Blob | null;
    recordingNote: string | null;
    includeTrail: boolean;
    set: (patch: Partial<Omit<FeedbackDraftState, "set" | "reset">>) => void;
    reset: () => void;
}

const EMPTY = {
    category: "bug" as FeedbackCategory,
    summary: "",
    notes: "",
    expected: "",
    steps: "",
    images: [] as readonly DraftImage[],
    trace: null,
    video: null,
    recordingNote: null,
    includeTrail: true,
};

export const useFeedbackDraft = create<FeedbackDraftState>()((set) => ({
    ...EMPTY,
    set: (patch) => set(patch),
    reset: () => set({...EMPTY}),
}));

// ── Is the panel offered? ───────────────────────────────────────────────────────────────────────

interface FeedbackConfigState {
    config: FeedbackConfig | null;
    load: () => Promise<FeedbackConfig>;
}

let loading: Promise<FeedbackConfig> | null = null;

export const useFeedbackConfig = create<FeedbackConfigState>()((set, get) => ({
    config: null,
    load: () => {
        const have = get().config;
        if (have) return Promise.resolve(have);
        if (!runtime.isRestMode()) {
            const off = {enabled: false};
            set({config: off});
            return Promise.resolve(off);
        }
        loading ??= feedbackApi
            .config()
            .catch(() => ({enabled: false}))
            .then((config) => {
                set({config});
                loading = null;
                return config;
            });
        return loading;
    },
}));

/** Is the panel offered now (without waiting)? False until the config has been read. */
export function feedbackOffered(): boolean {
    return useFeedbackConfig.getState().config?.enabled === true;
}
