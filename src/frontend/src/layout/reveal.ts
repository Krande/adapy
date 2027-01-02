// The intent API for opening and closing panels by id.
//
// Domain code that wants a panel shown -- "a clash was focused, show the Scene
// panel" -- calls `reveal("core:scene")` rather than writing the panel's
// visibility flag itself. Today that is the same write (it goes through the
// panel's binding to the very same flag). The point is that the CALLER no longer
// knows where the flag lives or what showing means: once a layout host exists,
// it decides what revealing a panel is (open its tab, uncollapse its dock, bring
// its float to the front) by installing a controller here, and no call site
// changes.
//
// Dependency-free, like the registry.

import type { PanelId } from "./panel";
import { bringPhoneSheetForward, isPanelBehindPhoneSheet, openBehindPhoneSheet } from "./phoneSheets";
import { getPanel } from "./registry";

/** What opening and closing a panel means under the active layout. */
export interface PanelController {
  isOpen(id: PanelId): boolean;
  /** Show the panel (and bring it forward). Returns false when it cannot. */
  reveal(id: PanelId): boolean;
  /** Hide the panel. Returns false when it cannot. */
  hide(id: PanelId): boolean;
}

/**
 * The controller used until a layout host installs its own: every panel's
 * binding, i.e. its existing visibility flag. A panel without a binding has no
 * visibility of its own yet, so it reports closed and cannot be revealed.
 */
export const bindingController: PanelController = {
  isOpen(id) {
    return getPanel(id)?.binding?.isOpen() ?? false;
  },
  reveal(id) {
    const binding = getPanel(id)?.binding;
    if (!binding) return false;
    binding.setOpen(true);
    return true;
  },
  hide(id) {
    const binding = getPanel(id)?.binding;
    if (!binding) return false;
    binding.setOpen(false);
    return true;
  },
};

let _controller: PanelController = bindingController;

/** Install the controller of the active layout; `null` restores the binding controller. */
export function setPanelController(controller: PanelController | null): void {
  _controller = controller ?? bindingController;
}

export function isPanelOpen(id: PanelId): boolean {
  return _controller.isOpen(id);
}

let _elsewhere: ((id: PanelId) => boolean) | null = null;

/**
 * Where a panel shown in ANOTHER browser window is revealed: `fn` brings that
 * window forward and returns true, and this window does not open a second copy.
 * Installed by the main window of a multi-window dashboard (`./windows`); `null` removes it.
 */
export function setRevealElsewhere(fn: ((id: PanelId) => boolean) | null): void {
  _elsewhere = fn;
}

/** Panels that are open yet not on screen, in a layout that has no other place to show them. */
export interface PutAwayPanels {
  has(id: PanelId): boolean;
  /** Put it back on screen, with the focus in it. */
  bringBack(id: PanelId): void;
}

let _putAway: PutAwayPanels | null = null;

/**
 * Installed by a layout whose panels can be open and out of sight (minimised, with no tray to
 * show them): there a toggle brings such a panel back rather than closing it unseen, and its
 * toggle is not drawn as on. Without one (`null`, the classic layout) open is all that counts --
 * but for a phone's sheets, which every layout puts away behind one another (`./phoneSheets`).
 */
export function setPutAwayPanels(panels: PutAwayPanels | null): void {
  _putAway = panels;
}

/** Whether a panel's toggle is on: open, and not put away. */
export function isPanelToggledOn(id: PanelId): boolean {
  return isPanelOpen(id) && !_putAway?.has(id) && !isPanelBehindPhoneSheet(id);
}

/** Bring a put-away panel back; false (and nothing done) when it is not one. */
export function bringBackPanel(id: PanelId): boolean {
  if (bringPhoneSheetForward(id)) return true;
  if (!_putAway?.has(id)) return false;
  _putAway.bringBack(id);
  return true;
}

/** Show a panel, in front of a phone's other sheets. Unknown ids and unbound panels are a warned no-op returning false. */
export function reveal(id: PanelId): boolean {
  if (_elsewhere?.(id)) return true;
  bringPhoneSheetForward(id);
  return show(id);
}

/**
 * Show a panel nobody asked for (a result arrived, and its controls with it). As `reveal`, but on a
 * phone it does not take the place of the sheet the user is in: it waits behind that one, for its
 * button or for the sheet in front to close.
 */
export function revealUnasked(id: PanelId): boolean {
  if (_elsewhere?.(id)) return true;
  if (!isPanelOpen(id)) openBehindPhoneSheet(id);
  return show(id);
}

function show(id: PanelId): boolean {
  const ok = _controller.reveal(id);
  if (!ok) console.warn(`[layout] reveal("${id}"): no such panel, or nothing to reveal`);
  return ok;
}

/** Hide a panel. Unknown ids and unbound panels are a warned no-op returning false. */
export function hide(id: PanelId): boolean {
  const ok = _controller.hide(id);
  if (!ok) console.warn(`[layout] hide("${id}"): no such panel, or nothing to hide`);
  return ok;
}

/** Flip a panel, the way its top-bar toggle does; one that is put away comes back. */
export function toggle(id: PanelId): boolean {
  if (bringBackPanel(id)) return true;
  return isPanelOpen(id) ? hide(id) : reveal(id);
}

/**
 * Show a panel, and -- when it has one and the panel declares it (`PanelSpec.tabs`) -- switch
 * it to `opts.tab` too, through the panel's own `selectTab`. The one way to land a user on a
 * specific tab of a panel (the command palette's own per-tab commands above all: "Sources" on
 * the Selection tree panel) without knowing that panel's own tab store. `reveal`'s own rules
 * about unknown/unbound ids apply unchanged; an unknown tab id, or a panel with no `selectTab`
 * at all, is a warned no-op for the tab switch alone -- the panel still opens.
 */
export function revealPanel(id: PanelId, opts?: { tab?: string }): boolean {
  const ok = reveal(id);
  if (ok && opts?.tab) {
    const panel = getPanel(id);
    if (!panel?.selectTab) {
      console.warn(`[layout] revealPanel("${id}", {tab: "${opts.tab}"}): this panel has no selectTab`);
    } else {
      try {
        panel.selectTab(opts.tab);
      } catch (err) {
        console.warn(`[layout] panel "${id}"'s selectTab("${opts.tab}") threw`, err);
      }
    }
  }
  return ok;
}
