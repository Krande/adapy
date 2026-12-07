// How the partition mode keeps a viewport's selection and the topology selection in step without
// either undoing the other. Pure (no viewport code), so the rules are tested on their own:
//
//   - a viewport's change is read once it is whole: a click replaces the selection in steps (clear,
//     then add) and a viewport may report each, so reading at once would act on the empty step;
//   - what this module writes to a viewport is not read back (`write`);
//   - a topology selection made FROM a viewport's selection is not written back to it
//     (`fromViewport`): in one shared view (the WebGL fallback) that replaced the input body just
//     picked with the cells it maps to.

export interface SelectionLink {
  /** A viewport's selection changed: `read` runs once, after the change is whole (a microtask),
   *  unless the change is this module's own write. */
  changed(key: object, read: () => void): void;
  /** Change a viewport's selection without that change being read back. */
  write(fn: () => void): void;
  /** Set the topology selection from a viewport's: while `fn` runs, `fromViewportNow` is true. */
  fromViewport(fn: () => void): void;
  /** True while the topology selection is being set from a viewport's (do not write it back). */
  readonly fromViewportNow: boolean;
  /** True while this module writes a viewport's selection. */
  readonly writing: boolean;
}

export function createSelectionLink(defer: (fn: () => void) => void = queueMicrotask): SelectionLink {
  let writing = false;
  let fromViewport = false;
  const due = new Set<object>();
  const guard = (set: (v: boolean) => void, fn: () => void) => {
    set(true);
    try {
      fn();
    } finally {
      set(false);
    }
  };
  return {
    changed(key, read) {
      if (writing || due.has(key)) return;
      due.add(key);
      defer(() => {
        due.delete(key);
        read();
      });
    },
    write: (fn) => guard((v) => (writing = v), fn),
    fromViewport: (fn) => guard((v) => (fromViewport = v), fn),
    get fromViewportNow() {
      return fromViewport;
    },
    get writing() {
      return writing;
    },
  };
}
