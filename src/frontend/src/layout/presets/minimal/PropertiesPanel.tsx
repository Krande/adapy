// The selected-object panel in the Minimal layout: a frame of the layout's own around the panel's
// registered content, so the content can change without this, and this without the content. Next to
// the rail it is a card; on a phone a sheet that rises from above the tab bar. Both have a close
// button and close on Escape. A panel the user floated or docked is in that window, not here.

import React, {Suspense} from "react";

import {PanelHeaderActions, PanelHeaderActionsProvider} from "@/components/ui/PanelFrame";
import {panelBodyAttrs, panelClass} from "@/components/ui/panelChrome";
import {useIsNarrow} from "@/utils/useIsMobile";

import {CORE_PANEL_IDS} from "../../corePanels";
import {CLASSIC_ZONES} from "../../layout";
import {PanelMount, useLayout, usePanelStates} from "../../LayoutHost";
import {CORE_PRESET_CONTENTS} from "../../classicBodies";
import {getPanel} from "../../registry";
import {hide} from "../../reveal";
import {ObjectInfoBoundary} from "../classic";
import {shownPlace, useClassicDoc, useCustomisablePanels} from "../classicPlace";
import {columnActions} from "../classicUndock";
import {useEscapeBelow} from "./escape";
import {CloseIcon} from "./icons";

const ID = CORE_PANEL_IDS.objectInfo;
const close = () => void hide(ID);

/** The theme's panel colour, which may be translucent, laid over an opaque one: what is on the canvas
 *  (chips, readouts) must not show through the sheet. */
const PHONE_SHEET =
  "absolute inset-x-0 bottom-0 z-30 max-h-[50%] rounded-t-lg border-t border-[var(--ada-panel-border)] shadow-xl text-[var(--ada-panel-text)] p-2 " +
  "[background:linear-gradient(var(--ada-panel-bg),var(--ada-panel-bg)),var(--ada-window-base,#111827)]";

/** Whether the panel is drawn in this frame: open, and not in a window the user floated or docked. */
export function useObjectInfoHere(phone: boolean): boolean {
  const {env} = useLayout();
  const customisable = useCustomisablePanels();
  const doc = useClassicDoc();
  const narrow = useIsNarrow();
  const panel = getPanel(ID);
  const open = !!usePanelStates(panel ? [panel] : [], env).get(ID)?.open;
  // A phone has one place for it, wherever a wider window had put it.
  return !!panel && open && (phone || shownPlace(doc, ID, customisable, narrow) === "home");
}

/** `escape`: this panel may take the key (none of the layout's own sheets is open over it). */
export function PropertiesPanel({phone, escape}: {phone: boolean; escape: boolean}) {
  const customisable = useCustomisablePanels();
  const doc = useClassicDoc();
  const panel = getPanel(ID);
  const here = useObjectInfoHere(phone);
  useEscapeBelow(here && escape, close);
  if (!here || !panel) return null;
  const movable = !phone && customisable && !doc.floats[ID];
  return (
    <PanelHeaderActionsProvider actions={movable ? columnActions(panel, doc) : []} panelId={!phone && customisable ? ID : undefined}>
      <section
        aria-label="Object info"
        data-testid="minimal-properties-panel"
        className={`flex flex-col ${phone ? PHONE_SHEET : panelClass("card", "pointer-events-auto mx-2 min-h-0 min-w-80 max-h-[80svh] self-start")}`}
        {...panelBodyAttrs}
      >
        <div className="flex shrink-0 items-center gap-2">
          <h2 className="min-w-0 flex-1 font-bold">Object info</h2>
          {!phone && <PanelHeaderActions />}
          <button
            type="button"
            className={`inline-flex shrink-0 items-center justify-center rounded hover:bg-white/10 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400 ${phone ? "h-11 w-11" : "h-7 w-7"}`}
            data-testid="minimal-properties-close"
            aria-label="Close object info"
            title="Close (Esc)"
            onClick={close}
          >
            <CloseIcon />
          </button>
        </div>
        <div className="min-h-0 overflow-y-auto overscroll-contain" data-testid="minimal-properties-body">
          <ObjectInfoBoundary>
            <Suspense fallback={null}>
              <PanelMount
                panel={panel}
                provided={CORE_PRESET_CONTENTS[ID]}
                props={{panelId: ID, host: {kind: "stack", zone: CLASSIC_ZONES.menuColumn}, close, isActive: true}}
                which="content"
                outerSuspense
              />
            </Suspense>
          </ObjectInfoBoundary>
        </div>
      </section>
    </PanelHeaderActionsProvider>
  );
}
