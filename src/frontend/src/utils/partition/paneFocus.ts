// Which partition pane window a device without a pointer of its own (the 3D mouse) moves: the pane
// under the pointer, else the one pressed or hovered last, else the first one given. The camera link
// between the panes copies the move to the others.
//
// No stores, no DOM: node-testable.

export interface PaneFocus<P extends string> {
  enter(pane: P): void;
  leave(pane: P): void;
  /** A press (or a focus) in `pane`: it stays the target once the pointer leaves. */
  press(pane: P): void;
  current(): P | null;
}

export function createPaneFocus<P extends string>(panes: readonly P[]): PaneFocus<P> {
  let under: P | null = null;
  let last: P | null = null;
  return {
    enter(p) {
      under = p;
      last = p;
    },
    leave(p) {
      if (under === p) under = null;
    },
    press(p) {
      under = p;
      last = p;
    },
    current: () => under ?? last ?? panes[0] ?? null,
  };
}
