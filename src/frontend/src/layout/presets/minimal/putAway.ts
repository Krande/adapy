// Panels the Minimal layout has open but not on screen: minimised windows, and on a phone the sheets
// behind the one in front (`../../phoneSheets`, which `../../reveal` brings back in every layout). The classic top bar has a
// tray for them; this layout has no top bar, so the panel's own button and command bring it back.

import React from "react";

import {customisablePanels} from "../../customisable";
import {COMPACT_QUERY, NARROW_QUERY, mediaMatches} from "../../breakpoints";
import {CORE_PANEL_IDS} from "../../corePanelIds";
import type {LayoutDoc} from "../../layout";
import type {PanelId} from "../../panel";
import {restorePanel} from "../../reducers";
import {isPanelOpen, isPanelToggledOn, type PutAwayPanels} from "../../reveal";
import {requestFloatFocus} from "../../zoneFocus";
import {classicDoc, shownPlace, updateClassic, useClassicDoc, useCustomisablePanels} from "../classicPlace";
import {useIsMobile, useIsNarrow} from "@/utils/useIsMobile";
import {usePanelsBehindPhoneSheet} from "@/utils/usePhoneSheet";

interface Where {
  customisable: boolean;
  narrow: boolean;
  phone: boolean;
}

/** Whether `doc` has `id` minimised where it would show in a window. A phone shows the selected-object
 *  panel as a sheet, wherever its window was left (`PropertiesPanel`). */
function minimised(doc: LayoutDoc, id: PanelId, {customisable, narrow, phone}: Where): boolean {
  if (phone && id === CORE_PANEL_IDS.objectInfo) return false;
  return doc.minimised.includes(id) && shownPlace(doc, id, customisable, narrow) === "float";
}

/** Which panels are minimised or behind another sheet, re-rendering as that changes. */
export function usePutAway(): (id: PanelId) => boolean {
  const doc = useClassicDoc();
  const customisable = useCustomisablePanels();
  const narrow = useIsNarrow();
  const phone = useIsMobile();
  const isBehind = usePanelsBehindPhoneSheet();
  return (id) => isBehind(id) || minimised(doc, id, {customisable, narrow, phone});
}

/** What the panel toggles and commands ask (`setPutAwayPanels`), while this layout is on screen. */
export const putAwayPanels: PutAwayPanels = {
  has: (id) =>
    isPanelOpen(id) &&
    minimised(classicDoc(), id, {customisable: customisablePanels(), narrow: mediaMatches(NARROW_QUERY), phone: mediaMatches(COMPACT_QUERY)}),
  bringBack: (id) => {
    requestFloatFocus(id);
    updateClassic((d) => restorePanel(d, id));
  },
};

/** Before showing `id` from a button that goes away with the press: a window takes the focus from the
 *  button that opened it, and here there is none left. Nothing where it shows elsewhere or already does. */
export function focusNextWindow(id: PanelId): void {
  if (isPanelToggledOn(id)) return;
  if (shownPlace(classicDoc(), id, customisablePanels(), mediaMatches(NARROW_QUERY)) === "float") requestFloatFocus(id);
}
