// A stored report opened as it was: what the page says of it while it is on screen (the toast row
// `components/viewer/ReportedViewRow.tsx`).

import {create} from "zustand";

import {useModelState} from "@/state/modelState";

interface ReportedViewState {
    /** What to know of what is shown, one sentence each; null: nothing, or it was read. */
    notes: readonly string[] | null;
    /** The display settings on screen are the reporter's, and the user's own wait to be given back.
     *  Set by what borrows and gives back alone (`utils/feedback/reportView.ts`). */
    borrowed: boolean;
}

export const useReportedView = create<ReportedViewState>(() => ({notes: null, borrowed: false}));

const showRow = () => void import("@/components/viewer/ReportedViewRow");

/** Say `notes` of the models just opened, until they are read or closed. */
export function showReportedView(notes: readonly string[]): void {
    showRow();
    useReportedView.setState({notes});
}

export function setLookBorrowed(borrowed: boolean): void {
    if (borrowed) showRow();
    useReportedView.setState({borrowed});
}

// What was said is of models that are open no more.
useModelState.subscribe((s, before) => {
    if (before.loadedSourceNames.size && !s.loadedSourceNames.size) useReportedView.setState({notes: null});
});
