import {create} from "zustand";

// A short notice in the app's one toast stack ("Link copied"), gone after a few
// seconds unless it has to be read. The row
// (`components/viewer/NoticeToastRow.tsx`) registers its slot when first imported, which
// `showNotice` does lazily.

interface NoticeState {
    message: string | null;
    seq: number;
    show: (message: string) => void;
    dismiss: () => void;
}

export const NOTICE_MS = 2500;

let timer: ReturnType<typeof setTimeout> | null = null;

export const useNoticeToastStore = create<NoticeState>((set) => ({
    message: null,
    seq: 0,
    show: (message) => set((s) => ({message, seq: s.seq + 1})),
    dismiss: () => set({message: null}),
}));

/** Show ``message`` for a few seconds (``ms``), or until it is dismissed with ``stay`` (a later one replaces it). */
export function showNotice(message: string, {stay = false, ms = NOTICE_MS}: {stay?: boolean; ms?: number} = {}): void {
    void import("@/components/viewer/NoticeToastRow");
    useNoticeToastStore.getState().show(message);
    if (timer) clearTimeout(timer);
    timer = null;
    if (stay) return;
    timer = setTimeout(() => {
        timer = null;
        useNoticeToastStore.getState().dismiss();
    }, ms);
}
