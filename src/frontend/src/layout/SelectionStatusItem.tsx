// The status bar's selection count, read through the core state surface (`@/viewer-core/state`)
// and nothing else: the proof that a core element needs no raw store, and the pattern an element
// of a plugin follows (see packages/plugins/element-demo).

import React from "react";

import {useSelection} from "@/viewer-core/state";

/** "3 objects selected" / "Nothing selected". */
export function selectionStatusText(count: number): string {
  return count ? `${count} object${count === 1 ? "" : "s"} selected` : "Nothing selected";
}

/** Draws its text in the frame the status bar gives every item. */
export const SelectionStatusItem: React.FC<{frame: React.FC<{children: React.ReactNode}>}> = ({frame: Frame}) => {
  const {count} = useSelection();
  return <Frame>{selectionStatusText(count)}</Frame>;
};
