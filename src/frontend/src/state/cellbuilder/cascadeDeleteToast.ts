/**
 * The Model panel's cascading-delete feedback: "Deleted Space_03 and 7 items inside it", with
 * an Undo action, in the SAME toast stack every other load/job/plugin toast uses
 * (`@/layout/toastSlots`) -- not a blocking confirm dialog. One row at a time (a second delete
 * replaces it; nothing queues), auto-dismissed after a few seconds. The row itself
 * (`components/viewer/cellbuilder/CascadeDeleteToastRow.tsx`) registers the slot, lazily
 * imported on the first cascade -- so this store stays a plain `.ts` module (no JSX) and
 * nothing pulls React into a caller that never actually deletes anything with children.
 */

import {create} from "zustand";

export interface CascadeDeleteToastState {
  message: string;
  undo: () => void;
  /** Bumped on every show, so a second delete's own auto-dismiss timer cannot race the
   *  first's and clear a message that already moved on. */
  token: number;
}

interface CascadeDeleteToastStore {
  current: CascadeDeleteToastState | null;
  dismiss: () => void;
}

export const useCascadeDeleteToastStore = create<CascadeDeleteToastStore>((set) => ({
  current: null,
  dismiss: () => set({current: null}),
}));

const AUTO_DISMISS_MS = 8000;
let nextToken = 0;
let rowLoaded = false;

/** Show the cascade's own toast: `message` plus an Undo button that runs `undo` (the SAME
 *  `useCellBuilderStore.getState().undo`, so Undo here is exactly pressing Ctrl+Z once --
 *  the cascade was one transaction, one snapshot). Replaces whatever toast is already up. */
export function showCascadeDeleteToast(message: string, undo: () => void): void {
  if (!rowLoaded) {
    rowLoaded = true;
    void import("@/components/viewer/cellbuilder/CascadeDeleteToastRow");
  }
  const token = ++nextToken;
  useCascadeDeleteToastStore.setState({current: {message, undo, token}});
  setTimeout(() => {
    if (useCascadeDeleteToastStore.getState().current?.token === token) {
      useCascadeDeleteToastStore.getState().dismiss();
    }
  }, AUTO_DISMISS_MS);
}
