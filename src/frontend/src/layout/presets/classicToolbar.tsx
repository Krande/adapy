// The classic preset's top bar: one toggle per core toolbar panel (drawn from `CLASSIC_TOOLBAR`),
// the plugin buttons at their slot, and the pinned ends: Options at the start; Feedback (while the
// server offers it), the connection status menu and the minimised tray at the end.

import React from "react";

import {WebsocketStatusMenu} from "@/components/WebsocketStatusMenu";
import {navBtnClass} from "@/components/navButton";
import {usePanelsBehindPhoneSheet} from "@/utils/usePhoneSheet";
import {FeedbackButton} from "@/components/feedback/FeedbackButton";
import {PluginTopBarButtons} from "@/plugins";
import {isToolbarButtonShown, useToolbarButtonsStore} from "@/state/toolbarButtonsStore";

import {CORE_PANEL_IDS, CORE_PANEL_OWNER} from "../corePanels";
import {usePanelStates, useLayout} from "../LayoutHost";
import type {PanelEnv, PanelId, RegisteredPanel} from "../panel";
import type {PanelState} from "../panelStates";
import {PLUGIN_TOOLBAR_ORDER} from "../pluginPanels";
import {listToolbarPanels} from "../registry";
import {toggle} from "../reveal";
import {UiPicker, UiPickerIcon} from "../UiPicker";
import {PANEL_TOGGLE_ATTR, ZONE_ATTR} from "../zoneKeys";
import {CLASSIC_TOOLBAR, toolbarNames, toolbarPresence} from "./classicRules";
import {MinimisedTray} from "./classicUndock";
import {useCustomisablePanels} from "./classicPlace";
import {TOOLBAR_BUTTON_ATTR, ToolbarButtonMenu, toolbarButtonAt} from "./toolbarButtonMenu";

export function ToolbarButton({
  panel,
  state,
  env,
  customisable = false,
}: {
  panel: RegisteredPanel;
  state: PanelState;
  env: PanelEnv;
  customisable?: boolean;
}) {
  const recipe = CLASSIC_TOOLBAR[panel.id];
  // Open behind another of a phone's sheets is not on screen: drawn as off, and a press brings it forward.
  const isBehind = usePanelsBehindPhoneSheet();
  const shown = state.open && !isBehind(panel.id);
  if (toolbarPresence(panel, state, env) === "omit") return null;
  if (recipe.statusMenu) {
    return (
      <div className={navBtnClass(state.open)} {...{[TOOLBAR_BUTTON_ATTR]: panel.id}}>
        <WebsocketStatusMenu />
      </div>
    );
  }
  const names = toolbarNames(panel);
  return (
    <button
      className={navBtnClass(shown, "", !state.available)}
      hidden={!state.available}
      onClick={() => void toggle(panel.id)}
      title={names.title}
      aria-label={names.ariaLabel}
      aria-pressed={shown}
      {...{[TOOLBAR_BUTTON_ATTR]: panel.id}}
      {...(customisable ? {[PANEL_TOGGLE_ATTR]: panel.id} : {})}
    >
      {recipe.content}
    </button>
  );
}

export function ClassicToolbar() {
  const {env} = useLayout();
  const customisable = useCustomisablePanels();
  // Core's buttons; plugin buttons are drawn by their own host at their slot,
  // where activation predicates (which need a plugin context) are evaluated.
  // Buttons the user turned off (Settings > Theme) leave the row; their panels stay as they are.
  const hidden = useToolbarButtonsStore((s) => s.hidden);
  const shown = (id: PanelId) => isToolbarButtonShown(hidden, id);
  const panels = listToolbarPanels().filter((p) => p.owner === CORE_PANEL_OWNER && shown(p.id));
  const states = usePanelStates(panels, env);
  // Pinned, outside the scrolling row: the Options button (the way to Settings) at the start, and
  // the connection status menu (its dropdown would be clipped by a scroll box) and the minimised
  // tray at the end. Everything else scrolls sideways when the bar is wider than the screen.
  const pinStart = (p: RegisteredPanel) => p.id === CORE_PANEL_IDS.options;
  const pinEnd = (p: RegisteredPanel) => !!CLASSIC_TOOLBAR[p.id]?.statusMenu;
  const scrolling = panels.filter((p) => !pinStart(p) && !pinEnd(p));
  const before = scrolling.filter((p) => p.toolbar!.order < PLUGIN_TOOLBAR_ORDER);
  const after = scrolling.filter((p) => p.toolbar!.order >= PLUGIN_TOOLBAR_ORDER);
  const button = (p: RegisteredPanel) => <ToolbarButton key={p.id} panel={p} state={states.get(p.id)!} env={env} customisable={customisable} />;
  const start = panels.filter(pinStart);
  const end = panels.filter(pinEnd);
  // Right-click on the row: hide the button under the pointer, or put back one that was hidden.
  const [menuAt, setMenuAt] = React.useState<{x: number; y: number; panelId: string | null; owner?: HTMLElement} | null>(null);
  return (
    <div
      onContextMenu={(e) => {
        e.preventDefault();
        setMenuAt({x: e.clientX, y: e.clientY, panelId: toolbarButtonAt(e.target), owner: e.currentTarget});
      }}
      className={"flex flex-row items-center gap-2 px-2 max-w-full min-w-0 shrink-0 pointer-events-auto [&>*]:shrink-0"}
      {...(customisable ? {[ZONE_ATTR]: "toolbar"} : {})}
    >
      {start.map(button)}
      {/* The row scrolls (swipe / trackpad) rather than wrapping or running off-screen, with no scrollbar. */}
      <div className="flex flex-row items-center gap-2 min-w-0 shrink! overflow-x-auto overflow-y-hidden overscroll-x-contain scrollbar-none [&>*]:shrink-0" data-toolbar-scroll="">
        {before.map(button)}
        <PluginTopBarButtons navBtnClass={(active) => navBtnClass(active)} isShown={shown} />
        {after.map(button)}
      </div>
      {/* Feedback, while an admin offers it: pinned beside the status menu, so it is always in reach. */}
      <FeedbackButton className={(open) => navBtnClass(open)} testId="classic-feedback" />
      {end.map(button)}
      {/* Which interface this is, and the others: named in the bar, so it is found without knowing of it. Last, as the panels of the buttons before it open under them. */}
      <UiPicker testId="classic-ui-picker" className={(open) => navBtnClass(open)}>
        {(label) => (
          <>
            <UiPickerIcon />
            <span className="ml-2 hidden md:inline">{label}</span>
          </>
        )}
      </UiPicker>
      {/* No palette button: Ctrl+K opens it, and the shortcuts dialog lists it. */}
      {customisable && <MinimisedTray />}
      {menuAt && <ToolbarButtonMenu at={menuAt} close={() => setMenuAt(null)} />}
    </div>
  );
}
