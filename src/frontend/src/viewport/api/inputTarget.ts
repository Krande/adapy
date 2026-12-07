// THE VIEW THE KEYS AND THE 3D MOUSE ACT ON. Normally the viewport on screen; while something shows
// views of its own -- the partition mode's pane windows, each a Studio WebGPU viewport -- the view it
// names (the pane under the pointer, else the one used last). One answer for every input that is not a
// pointer event of its own: the viewer's keys (fit, views, orbit / pan steps, hide / show), the 3D mouse
// driver, the visibility commands. Pointer orbit / pan / zoom and the click-vs-drag rule are each
// view's own controller (`NativeScene`), the same class for the main viewer and every pane.
//
// Dependency-free (types only): node-testable.

import type { ViewportApi } from "./viewportApi";

let target: (() => ViewportApi | null) | null = null;

/** Keys and the 3D mouse act on the view `get` returns (asked each time) instead of the viewport on
 *  screen; null gives them back. Returns the function that undoes this call. */
export function setInputTarget(get: (() => ViewportApi | null) | null): () => void {
  target = get;
  return () => {
    if (target === get) target = null;
  };
}

/** Whether a view of its own is named. */
export function hasInputTarget(): boolean {
  return target !== null;
}

/** The view input acts on: the named one, else `onScreen`. */
export function inputTargetOr(onScreen: ViewportApi | null): ViewportApi | null {
  return target?.() ?? onScreen;
}
