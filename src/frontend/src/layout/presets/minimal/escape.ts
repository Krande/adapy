// Escape for something that sits at the bottom of the pile: it runs only when nothing above took
// the key. What is above does not always say so. Core's modals and the measuring tool stop the key
// or prevent its default, but menus, popovers and older dialogs just close, and the builder steps
// back a layer, leaving the event as it was. So what was on top is read as the key goes down,
// before any of them has closed.

import React from "react";

import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {jointViewActive} from "@/utils/scene/jointViewExit";

/** What closes on Escape while it is open: dialogs, menus, lists of choices, and a full-page
 *  backdrop without a role (`pointer-events-none`: only a frame around floating windows). */
const ON_TOP = '[aria-modal="true"], [role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], .fixed.inset-0:not(.pointer-events-none)';

/** Whether typing goes to `t`: a field keeps its keys. */
export const isTyping = (t: EventTarget | null): boolean => {
  const el = t as HTMLElement | null;
  if (!el || typeof el.tagName !== "string") return false;
  return el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName);
};

/** While `on`, run `close` on an Escape that nothing on top of it takes. */
export function useEscapeBelow(on: boolean, close: () => void): void {
  const run = React.useRef(close);
  run.current = close;
  React.useEffect(() => {
    if (!on) return;
    // Until a key press has been seen from its start, assume something else has it.
    let taken = true;
    // The builder handles keys first of all, so its step back shows only as a change of its store.
    let builderMoved = false;
    const offBuilder = useCellBuilderStore.subscribe(() => {
      if (builderMoved) return;
      builderMoved = true;
      setTimeout(() => void (builderMoved = false), 0);
    });
    const onDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") taken = !!document.querySelector(ON_TOP) || jointViewActive();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      const free = !taken && !builderMoved && !e.defaultPrevented;
      taken = true;
      if (!free || isTyping(e.target) || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
      e.preventDefault();
      run.current();
    };
    window.addEventListener("keydown", onDown, true);
    window.addEventListener("keydown", onKey);
    return () => {
      offBuilder();
      window.removeEventListener("keydown", onDown, true);
      window.removeEventListener("keydown", onKey);
    };
  }, [on]);
}
