// Whether the card in the middle of an empty view was closed, and what closing it does. Kept in
// memory only: a remount (a phone's width turned into a computer's) and a model that came and went
// leave it closed, a reload brings it back. It is the main way in on an empty view, so it is never
// gone for good.

import {create} from "zustand";

interface EmptyCardState {
  closed: boolean;
  setClosed: (closed: boolean) => void;
}

export const useEmptyCardStore = create<EmptyCardState>()((set) => ({closed: false, setClosed: (closed) => set({closed})}));

/** Where opening a file stays at hand: the rail's (or the tab bar's) button for it, or the one that brings a hidden rail back. */
const WAYS_ON = ["minimal-tool-open", "minimal-rail-show"];

/** Close `card`. The focus goes on to the way to open a file, unless it is somewhere else than in the card or on the page. */
export function closeEmptyCard(card: HTMLElement | null): void {
  const at = document.activeElement;
  const moves = !at || at === document.body || !!card?.contains(at);
  useEmptyCardStore.getState().setClosed(true);
  if (!moves) return;
  for (const id of WAYS_ON) {
    const button = document.querySelector<HTMLElement>(`[data-testid="${id}"]`);
    if (button) return button.focus({preventScroll: true});
  }
}
