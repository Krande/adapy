// Panel frames: the chrome around a panel's content.
//
//   * `PanelCard` -- the menu-column card (or its bare surface) that every
//     classic panel is drawn in. It replaces each panel spelling out the chrome
//     class string, and a few panels redefining it locally.
//   * `WindowFrame` -- a floating window's card: a title bar (title, optional
//     subtitle, actions) over a body that loads lazily. The in-viewer
//     admin / convert window and the attribute search window both draw it.
//   * `PanelFrame` -- the frame a layout host puts around a panel whose spec says
//     `frame: "host"`, from the contract's `PanelFrameProps`: a window frame when
//     the host floats the panel, a card otherwise. A UI shell may supply its own.
//   * `PanelHeaderActions` -- the slot in a panel's OWN header (`frame: "own"`)
//     where a layout host's actions (float, dock, minimise) go. It renders
//     nothing until a host provides actions (`PanelHeaderActionsProvider`).
//     `PanelCard` carries it beside its heading.
//   * `WindowHeaderMenuButton` -- an action with a `menu` (move to the grid...).
//   * `WindowDockProvider` -- what a host lets a panel's own window do: its
//     title-bar actions (`WindowFrame`, `WindowDockActions`) and drag-to-dock
//     (`FloatingWindow`).
//
// Markup is exactly what the panels drew before, so adopting a frame changes no
// pixel and no DOM node.

import React, {Suspense, createContext, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState} from "react";
import {createPortal} from "react-dom";

import {panelMenuItems, useCleanPanels, usePanelActionCommands} from "@/layout/cleanPanels";
import type {PanelAction, PanelFrameProps, PanelMenuItem} from "@/layout/panel";
import {getPanel} from "@/layout/registry";
import {useUiFrozen} from "@/layout/uiFreeze";
import {PANEL_ACTIONS_ATTR, ZONE_ATTR, ZONE_PANEL_ATTR} from "@/layout/zoneKeys";
import {
  WINDOW_CARD,
  WINDOW_HEADER_BUTTON,
  panelBodyAttrs,
  panelBodyAttrsFor,
  panelClass,
  windowHeaderClass,
  type PanelCardVariant,
} from "./panelChrome";
import {useMenuEscape} from "@/components/common/menuEscape";

export interface PanelCardProps extends React.HTMLAttributes<HTMLDivElement> {
  /** `"card"` (default): rounded and padded. `"surface"`: colours, border and shadow only. */
  variant?: PanelCardVariant;
  /** A bold heading drawn as the card's first child. */
  heading?: React.ReactNode;
  ref?: React.Ref<HTMLDivElement>;
}

/** The menu-column card. Extra classes follow the chrome; other props reach the root `div`. */
export function PanelCard({variant = "card", heading, className, children, ref, ...rest}: PanelCardProps) {
  const actions = usePanelHeaderActions();
  const h2 = heading != null && <h2 className="font-bold">{heading}</h2>;
  return (
    <div ref={ref} className={panelClass(variant, className)} {...panelBodyAttrs} {...rest}>
      {h2 && actions.length > 0 ? (
        <div className="flex items-center gap-2">
          {h2}
          <PanelHeaderActions />
        </div>
      ) : (
        h2
      )}
      {children}
    </div>
  );
}

const PanelHeaderActionsContext = createContext<{actions: readonly PanelAction[]; panelId?: string} | null>(null);

/**
 * Offer `actions` to the `PanelHeaderActions` slot of the panel below. With
 * `panelId` the slot names its panel (`PANEL_ACTIONS_ATTR`), so focus can be
 * moved to it.
 */
export const PanelHeaderActionsProvider: React.FC<{actions: readonly PanelAction[]; panelId?: string; children: React.ReactNode}> = ({
  actions,
  panelId,
  children,
}) => {
  const value = useMemo(() => ({actions, panelId}), [actions, panelId]);
  return <PanelHeaderActionsContext.Provider value={value}>{children}</PanelHeaderActionsContext.Provider>;
};

/** The host's actions for the panel this header belongs to; none outside a provider. */
export function usePanelHeaderActions(): readonly PanelAction[] {
  const actions = useContext(PanelHeaderActionsContext)?.actions ?? NO_ACTIONS;
  const frozen = useUiFrozen();
  // A frozen layout (`@/layout/uiFreeze`) offers no rearranging actions.
  return frozen ? NO_ACTIONS : actions;
}

const NO_ACTIONS: readonly PanelAction[] = [];

/**
 * The layout host's actions in a panel's own header; nothing when it offers none. The header row it
 * sits in also opens them as a right-click menu, and in clean-panel mode (`@/layout/cleanPanels`)
 * that menu (and the palette) is the only place they are: the buttons are not drawn.
 */
export function PanelHeaderActions() {
  const panelId = useContext(PanelHeaderActionsContext)?.panelId;
  const actions = usePanelHeaderActions();
  const clean = useCleanPanels();
  const anchor = useRef<HTMLSpanElement>(null);
  const items = panelMenuItems(actions);
  const ctx = usePanelContextMenu(() => items);
  usePanelActionCommands(panelId, panelId ? getPanel(panelId)?.title : undefined, items);
  const open = ctx.openAt;
  useEffect(() => {
    // The header row is the panel's own markup: the menu is put on it from here.
    const row = anchor.current?.parentElement;
    if (!row || actions.length === 0) return;
    const onMenu = (e: MouseEvent) => {
      e.preventDefault();
      e.stopPropagation();
      open(e.clientX, e.clientY);
    };
    row.addEventListener("contextmenu", onMenu);
    row.setAttribute(PANEL_HEADER_MENU_ATTR, "");
    return () => {
      row.removeEventListener("contextmenu", onMenu);
      row.removeAttribute(PANEL_HEADER_MENU_ATTR);
    };
  }, [actions, open]);
  if (actions.length === 0) return null;
  return (
    <>
      {!clean && <WindowHeaderActions panelId={panelId}>{actions.map(actionButton)}</WindowHeaderActions>}
      <span ref={anchor} hidden />
      {ctx.menu}
    </>
  );
}

/** On a panel header whose right-click opens its actions' menu. */
export const PANEL_HEADER_MENU_ATTR = "data-panel-header-menu";

/** Where a context menu opened, and what it lists. */
interface ContextMenuAt {
  x: number;
  y: number;
}

/**
 * A header's right-click menu: `onContextMenu` for the header element (or `openAt` from a listener),
 * and the menu to render while it is open. Lists `items()` as they are when it opens; with none,
 * the browser's own menu is left alone.
 */
export function usePanelContextMenu(items: () => readonly PanelMenuItem[]): {
  onContextMenu: (e: React.MouseEvent) => void;
  openAt: (x: number, y: number) => void;
  menu: React.ReactNode;
} {
  const [at, setAt] = useState<ContextMenuAt | null>(null);
  const read = useRef(items);
  read.current = items;
  const openAt = React.useCallback((x: number, y: number) => {
    if (read.current().length > 0) setAt({x, y});
  }, []);
  const onContextMenu = (e: React.MouseEvent) => {
    if (read.current().length === 0) return;
    e.preventDefault();
    e.stopPropagation();
    setAt({x: e.clientX, y: e.clientY});
  };
  const menu = at ? <PanelContextMenu at={at} items={read.current()} onClose={() => setAt(null)} /> : null;
  return {onContextMenu, openAt, menu};
}

/**
 * The right-click menu itself, on the page body at the pointer (moved in to stay on screen). Arrows,
 * Home and End move between the items, Right opens a submenu and Left closes it, Esc or a press
 * elsewhere closes the menu.
 */
export function PanelContextMenu({at, items, onClose}: {at: ContextMenuAt; items: readonly PanelMenuItem[]; onClose(): void}) {
  const menu = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  const list = () => Array.from(menu.current?.querySelectorAll<HTMLElement>(`[role="${MENU_ITEM}"]:not([disabled])`) ?? []);
  useLayoutEffect(() => {
    const m = menu.current;
    if (!m) return;
    const w = m.offsetWidth;
    const h = m.offsetHeight;
    m.style.left = `${Math.max(4, Math.min(at.x, window.innerWidth - w - 4))}px`;
    m.style.top = `${Math.max(4, Math.min(at.y, window.innerHeight - h - 4))}px`;
  }, [at, expanded]);
  useMenuEscape(true, onClose);
  useEffect(() => {
    list()[0]?.focus();
    const away = (e: PointerEvent) => {
      if (!menu.current?.contains(e.target as Node)) onClose();
    };
    document.addEventListener("pointerdown", away, true);
    return () => document.removeEventListener("pointerdown", away, true);
  }, []);
  useEffect(() => {
    if (expanded) menu.current?.querySelector<HTMLElement>(`[role="group"] [role="${MENU_ITEM}"]:not([disabled])`)?.focus();
  }, [expanded]);
  const onKeyDown = (e: React.KeyboardEvent) => {
    const all = list();
    const i = all.indexOf(document.activeElement as HTMLElement);
    const go = (j: number) => all[(j + all.length) % all.length]?.focus();
    if (e.key === "ArrowDown") go(i + 1);
    else if (e.key === "ArrowUp") go(i - 1);
    else if (e.key === "Home") go(0);
    else if (e.key === "End") go(all.length - 1);
    else if (e.key === "Tab") onClose();
    else return;
    e.preventDefault();
    e.stopPropagation();
  };
  return createPortal(
    <div
      ref={menu}
      role="menu"
      aria-label="Panel actions"
      data-panel-context-menu=""
      className="fixed z-[70] min-w-48 rounded-md border border-gray-600 bg-gray-800 py-1 text-sm text-white shadow-lg"
      style={{left: at.x, top: at.y}}
      onKeyDown={onKeyDown}
      onContextMenu={(e) => e.preventDefault()}
    >
      {items.map((item) => {
        if (!item.items) return <MenuItemButton key={item.id} item={item} onRun={onClose} />;
        const open = expanded === item.id;
        const sub = open ? subItems(item) : [];
        return (
          <React.Fragment key={item.id}>
            <button
              type="button"
              role={MENU_ITEM}
              disabled={item.disabled}
              aria-haspopup="menu"
              aria-expanded={open}
              data-submenu={item.id}
              className={MENU_ITEM_CLASS}
              onClick={() => setExpanded(open ? null : item.id)}
              onKeyDown={(e) => {
                if (e.key !== "ArrowRight" || open) return;
                e.preventDefault();
                e.stopPropagation();
                setExpanded(item.id);
              }}
            >
              <span className="w-2" aria-hidden="true" />
              <span className="flex-1">{item.label}</span>
              <span aria-hidden="true" className="text-gray-400">
                {open ? "▾" : "▸"}
              </span>
            </button>
            {open && (
              <div role="group" aria-label={item.label} className="border-l border-gray-600 ml-4">
                {sub.length === 0 ? (
                  <div className="px-3 py-1.5 text-gray-500">Nothing to choose</div>
                ) : (
                  sub.map((s) => (
                    <MenuItemButton
                      key={s.id}
                      item={s}
                      onRun={onClose}
                      onBack={() => {
                        setExpanded(null);
                        menu.current?.querySelector<HTMLElement>(`[data-submenu="${item.id}"]`)?.focus();
                      }}
                    />
                  ))
                )}
              </div>
            )}
          </React.Fragment>
        );
      })}
    </div>,
    document.body,
  );
}

/** An action's title-bar button: a menu button when it has a menu. */
function actionButton(a: PanelAction) {
  if (a.menu) return <WindowHeaderMenuButton key={a.id} action={a} />;
  return (
    <WindowHeaderButton key={a.id} onClick={a.run} title={a.label} ariaLabel={a.label} disabled={a.disabled}>
      {a.icon ? <a.icon /> : a.label}
    </WindowHeaderButton>
  );
}

const MENU_ITEM = "menuitem";
const MENU_ITEM_CLASS =
  "flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-white/10 focus:bg-white/10 focus:outline-none disabled:text-gray-500 disabled:hover:bg-transparent";

/** A submenu's items, resolved now. */
function subItems(item: PanelMenuItem): readonly PanelMenuItem[] {
  const it = item.items;
  if (!it) return [];
  try {
    return typeof it === "function" ? it() : it;
  } catch (err) {
    console.warn(`[layout] the submenu "${item.label}" failed`, err);
    return [];
  }
}

function MenuItemButton({item, onRun, onBack}: {item: PanelMenuItem; onRun(): void; onBack?: () => void}) {
  return (
    <button
      type="button"
      role={MENU_ITEM}
      disabled={item.disabled}
      aria-current={item.current || undefined}
      className={MENU_ITEM_CLASS}
      onClick={() => {
        onRun();
        item.run();
      }}
      onKeyDown={
        onBack
          ? (e) => {
              if (e.key !== "ArrowLeft") return;
              e.preventDefault();
              e.stopPropagation();
              onBack();
            }
          : undefined
      }
    >
      <span className="w-2 text-blue-400" aria-hidden="true">
        {item.current ? "•" : ""}
      </span>
      {item.label}
    </button>
  );
}

/**
 * A title-bar button opening its action's menu, drawn on the page body so no
 * scrolling dock or moved window clips it. Arrows, Home and End move between the
 * items, Esc closes it and returns focus to the button.
 */
export function WindowHeaderMenuButton({action}: {action: PanelAction}) {
  const [at, setAt] = useState<{top: number; right: number} | null>(null);
  // The submenu shown, by item id.
  const [expanded, setExpanded] = useState<string | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const items = () => Array.from(menu.current?.querySelectorAll<HTMLElement>(`[role="${MENU_ITEM}"]:not([disabled])`) ?? []);
  useEffect(() => {
    if (!expanded) return;
    menu.current?.querySelector<HTMLElement>(`[role="group"] [role="${MENU_ITEM}"]:not([disabled])`)?.focus();
  }, [expanded]);
  const close = (refocus: boolean) => {
    setExpanded(null);
    setAt(null);
    if (refocus) button.current?.focus();
  };
  useLayoutEffect(() => {
    // Above the button when there is no room below it.
    const m = menu.current;
    const r = button.current?.getBoundingClientRect();
    if (!m || !r || r.bottom + 4 + m.offsetHeight <= window.innerHeight) return;
    m.style.top = `${Math.max(4, r.top - 4 - m.offsetHeight)}px`;
  }, [at]);
  useMenuEscape(at !== null, () => close(false), button);
  useEffect(() => {
    if (!at) return;
    items()[0]?.focus();
    const away = (e: PointerEvent) => {
      const t = e.target as Node;
      if (!menu.current?.contains(t) && !button.current?.contains(t)) setAt(null);
    };
    document.addEventListener("pointerdown", away, true);
    return () => document.removeEventListener("pointerdown", away, true);
  }, [at !== null]);
  const toggle = () => {
    const r = button.current?.getBoundingClientRect();
    setAt(at || !r ? null : {top: r.bottom + 4, right: Math.max(4, window.innerWidth - r.right)});
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    const list = items();
    const i = list.indexOf(document.activeElement as HTMLElement);
    const go = (j: number) => list[(j + list.length) % list.length]?.focus();
    if (e.key === "ArrowDown") go(i + 1);
    else if (e.key === "ArrowUp") go(i - 1);
    else if (e.key === "Home") go(0);
    else if (e.key === "End") go(list.length - 1);
    else if (e.key === "Tab") return close(false);
    else return;
    e.preventDefault();
    e.stopPropagation();
  };
  return (
    <>
      <button
        ref={button}
        type="button"
        onClick={toggle}
        title={action.label}
        aria-label={action.label}
        aria-haspopup="menu"
        aria-expanded={at !== null}
        disabled={action.disabled}
        className={WINDOW_HEADER_BUTTON}
        onMouseDown={(e) => e.stopPropagation()}
        onTouchStart={(e) => e.stopPropagation()}
      >
        {action.icon ? <action.icon /> : action.label}
      </button>
      {at &&
        createPortal(
          <div
            ref={menu}
            role="menu"
            aria-label={action.label}
            className="fixed z-[70] min-w-44 rounded-md border border-gray-600 bg-gray-800 py-1 text-sm text-white shadow-lg"
            style={{top: at.top, right: at.right}}
            onKeyDown={onKeyDown}
          >
            {action.menu!.map((item) => {
              if (!item.items) return <MenuItemButton key={item.id} item={item} onRun={() => close(false)} />;
              const open = expanded === item.id;
              const sub = open ? subItems(item) : [];
              return (
                <React.Fragment key={item.id}>
                  <button
                    type="button"
                    role={MENU_ITEM}
                    disabled={item.disabled}
                    aria-haspopup="menu"
                    aria-expanded={open}
                    data-submenu={item.id}
                    className={MENU_ITEM_CLASS}
                    onClick={() => setExpanded(open ? null : item.id)}
                    onKeyDown={(e) => {
                      if (e.key !== "ArrowRight" || open) return;
                      e.preventDefault();
                      e.stopPropagation();
                      setExpanded(item.id);
                    }}
                  >
                    <span className="w-2" aria-hidden="true" />
                    <span className="flex-1">{item.label}</span>
                    <span aria-hidden="true" className="text-gray-400">
                      {open ? "▾" : "▸"}
                    </span>
                  </button>
                  {open && (
                    <div role="group" aria-label={item.label} className="border-l border-gray-600 ml-4">
                      {sub.length === 0 ? (
                        <div className="px-3 py-1.5 text-gray-500">Nothing to choose</div>
                      ) : (
                        sub.map((s) => (
                          <MenuItemButton
                            key={s.id}
                            item={s}
                            onRun={() => close(false)}
                            onBack={() => {
                              setExpanded(null);
                              menu.current?.querySelector<HTMLElement>(`[data-submenu="${item.id}"]`)?.focus();
                            }}
                          />
                        ))
                      )}
                    </div>
                  )}
                </React.Fragment>
              );
            })}
          </div>,
          document.body,
        )}
    </>
  );
}

/** The glyph of a window's close button. */
export const CloseGlyph: React.FC = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <path d="M4 4 L12 12 M12 4 L4 12" stroke="currentColor" strokeWidth="2" strokeLinecap="round" fill="none" />
  </svg>
);

/** The glyph of "open in a dedicated tab". */
export const ExternalGlyph: React.FC = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <path
      d="M9 2 H14 V7 M14 2 L8 8 M11 9 V13 H3 V5 H7"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      fill="none"
    />
  </svg>
);

/** The glyph of "float in a window". */
export const FloatGlyph: React.FC = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <path d="M5 2 H14 V11 H5 Z M2 5 V14 H11" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" fill="none" />
  </svg>
);

/** The glyph of "dock back into the layout". */
export const DockGlyph: React.FC = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <path d="M2 2 H14 V14 H2 Z M6 2 V14" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" fill="none" />
  </svg>
);

/** The glyph of "move to another dock". */
export const MoveGlyph: React.FC = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <path d="M2 2 H14 V14 H2 Z M10 2 V14 M4 8 H8 M6 6 L8 8 L6 10" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" fill="none" />
  </svg>
);

/** The glyph of "minimise to the tray". */
export const MinimiseGlyph: React.FC = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <path d="M3 12 H13" stroke="currentColor" strokeWidth="2" strokeLinecap="round" fill="none" />
  </svg>
);

/** The glyph of "pin across modes". */
export const PinGlyph: React.FC = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <path d="M6 2 H10 L9.5 6 L12 8.5 H4 L6.5 6 Z M8 8.5 V14" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" fill="none" />
  </svg>
);

/** The glyph of "add a panel here". */
export const AddGlyph: React.FC = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <path d="M8 3 V13 M3 8 H13" stroke="currentColor" strokeWidth="2" strokeLinecap="round" fill="none" />
  </svg>
);

/** The glyph of "more actions": three dots. */
export const MoreGlyph: React.FC = () => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <circle cx="3.5" cy="8" r="1.4" fill="currentColor" />
    <circle cx="8" cy="8" r="1.4" fill="currentColor" />
    <circle cx="12.5" cy="8" r="1.4" fill="currentColor" />
  </svg>
);

export interface WindowHeaderButtonProps {
  onClick: () => void;
  title: string;
  ariaLabel: string;
  /** Classes before the button's own, e.g. `ml-auto` to push it to the end of the bar. */
  className?: string;
  disabled?: boolean;
  /** A toggle's state, as `aria-pressed`. */
  pressed?: boolean;
  children: React.ReactNode;
}

/**
 * A title-bar button. It stops the press from reaching the bar, which is the
 * window's drag handle, so a click is never taken for the start of a drag.
 */
export function WindowHeaderButton({onClick, title, ariaLabel, className, disabled, pressed, children}: WindowHeaderButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      aria-label={ariaLabel}
      disabled={disabled}
      aria-pressed={pressed}
      className={className ? `${className} ${WINDOW_HEADER_BUTTON}` : WINDOW_HEADER_BUTTON}
      onMouseDown={(e) => e.stopPropagation()}
      onTouchStart={(e) => e.stopPropagation()}
    >
      {children}
    </button>
  );
}

/** A group of title-bar buttons at the end of the bar; `panelId` names the panel they act on. */
export const WindowHeaderActions: React.FC<{panelId?: string; children: React.ReactNode}> = ({panelId, children}) => (
  <div className="ml-auto flex items-center gap-1" {...(panelId ? {[PANEL_ACTIONS_ATTR]: panelId} : {})}>
    {children}
  </div>
);

export interface WindowFrameProps {
  title: React.ReactNode;
  /** A muted line after the title, from `sm` up. */
  subtitle?: React.ReactNode;
  /** The floating host's drag-handle class: the title bar carries it while the window can be dragged. */
  dragHandleClassName?: string | null;
  /** Title-bar buttons, after the title. */
  actions?: React.ReactNode;
  /**
   * The title bar's actions as data instead of `actions`: drawn as its buttons, listed in its
   * right-click menu and the palette, and in clean-panel mode in the menu and the palette only.
   */
  menuActions?: readonly PanelAction[];
  /** With `menuActions`: the close button (and the menu's Close). */
  onClose?: () => void;
  /** The panel the window shows, for the palette's commands; the host's panel by default. */
  panelId?: string;
  children?: React.ReactNode;
}

/**
 * What a layout host lets a panel's OWN window do: its title-bar actions (move
 * to the grid...), and what dragging it by its title bar does. A
 * `FloatingWindow` and a `WindowFrame` inside `WindowDockProvider` pick it up;
 * the window's content does not.
 */
export interface WindowDock {
  panelId: string;
  actions: readonly PanelAction[];
  onDragMove(pointer: {x: number; y: number}): void;
  /** True when the drop was taken (the window is docked). */
  onDragEnd(pointer: {x: number; y: number}): boolean;
}

const WindowDockContext = createContext<WindowDock | null>(null);

export const WindowDockProvider: React.FC<{value: WindowDock | null; children: React.ReactNode}> = ({value, children}) => (
  <WindowDockContext.Provider value={value}>{children}</WindowDockContext.Provider>
);

/** The host's offer to the window this is in; null outside one. */
export function useWindowDock(): WindowDock | null {
  return useContext(WindowDockContext);
}

/** Marks a window's root as a floating zone holding its panel, for the zone keys. */
export function windowDockAttrs(dock: WindowDock | null): Record<string, string> {
  return dock ? {[ZONE_ATTR]: "float", [ZONE_PANEL_ATTR]: dock.panelId} : {};
}

/** The host's actions in a window's own title bar; nothing outside `WindowDockProvider`. */
export function WindowDockActions() {
  const dock = useWindowDock();
  const frozen = useUiFrozen();
  if (!dock || frozen || dock.actions.length === 0) return null;
  return <WindowHeaderActions panelId={dock.panelId}>{dock.actions.map(actionButton)}</WindowHeaderActions>;
}

/**
 * A floating window's card: title bar over a body that may load lazily. The whole title bar drags
 * the window (minus its buttons); right-click it for its actions. In clean-panel mode the host's
 * actions and `menuActions` are not drawn as buttons, so the bar is a drag strip end to end; a
 * caller's own `actions` node stays, as nothing else would reach it.
 */
export function WindowFrame({title, subtitle, dragHandleClassName, actions, menuActions, onClose, panelId, children}: WindowFrameProps) {
  const dock = useWindowDock();
  const frozen = useUiFrozen();
  const clean = useCleanPanels();
  const offered = !!dock && !frozen && dock.actions.length > 0;
  const own = frozen ? NO_ACTIONS : (menuActions ?? NO_ACTIONS);
  const items = panelMenuItems([...(offered ? dock!.actions : NO_ACTIONS), ...own], onClose);
  const ctx = usePanelContextMenu(() => items);
  const id = panelId ?? dock?.panelId;
  usePanelActionCommands(id, typeof title === "string" ? title : id ? getPanel(id)?.title : undefined, items);
  const close = onClose && (
    <WindowHeaderButton onClick={onClose} title="Close" ariaLabel="Close panel">
      <CloseGlyph />
    </WindowHeaderButton>
  );
  const ownButtons =
    !clean && (own.length > 0 || close) ? (
      <WindowHeaderActions>
        {own.map(actionButton)}
        {close}
      </WindowHeaderActions>
    ) : null;
  const trailing = (
    <>
      {actions}
      {ownButtons}
    </>
  );
  return (
    <div className={WINDOW_CARD} {...windowDockAttrs(dock)}>
      <div
        className={windowHeaderClass(dragHandleClassName)}
        onContextMenu={ctx.onContextMenu}
        {...(items.length > 0 ? {[PANEL_HEADER_MENU_ATTR]: ""} : {})}
      >
        <span className="font-medium text-sm truncate">{title}</span>
        {subtitle != null && <span className="hidden sm:inline text-xs text-gray-400 truncate">{subtitle}</span>}
        {offered && !clean ? (
          <div className="ml-auto flex items-center gap-1" {...{[PANEL_ACTIONS_ATTR]: dock!.panelId}}>
            {dock!.actions.map(actionButton)}
            {trailing}
          </div>
        ) : (
          trailing
        )}
      </div>
      {ctx.menu}
      <div className="flex-1 min-h-0 overflow-hidden" {...panelBodyAttrs}>
        <WindowDockContext.Provider value={null}>
          <Suspense fallback={<div className="p-4 text-sm text-gray-400">Loading…</div>}>{children}</Suspense>
        </WindowDockContext.Provider>
      </div>
    </div>
  );
}

/**
 * The default frame a layout host draws around a `frame: "host"` panel: a window
 * frame in a floating host, a card in a stack, a dock or a sheet. Actions come
 * from the host (float, dock to..., close), so the frame has no opinion on them.
 */
export function PanelFrame({panelId, title, host, actions, onClose, dragHandleClassName, children}: PanelFrameProps) {
  // Frozen: no rearranging actions, as buttons or in the menu; close stays.
  const own = useUiFrozen() ? NO_ACTIONS : actions;
  if (host.kind === "float" || host.kind === "window") {
    return (
      <WindowFrame title={title} dragHandleClassName={dragHandleClassName} menuActions={own} onClose={onClose} panelId={panelId}>
        {children}
      </WindowFrame>
    );
  }
  return (
    <CardFrame panelId={panelId} title={title} actions={own} onClose={onClose} dragHandleClassName={dragHandleClassName}>
      {children}
    </CardFrame>
  );
}

/** `PanelFrame` in a stack, a dock or a sheet: a card whose heading row carries the actions (or, clean, its right-click menu). */
function CardFrame({panelId, title, actions, onClose, dragHandleClassName, children}: Omit<PanelFrameProps, "host">) {
  const frozen = useUiFrozen();
  const clean = useCleanPanels();
  const own = frozen ? NO_ACTIONS : actions;
  const items = panelMenuItems(own, onClose);
  const ctx = usePanelContextMenu(() => items);
  usePanelActionCommands(panelId, title, items);
  const close = onClose && (
    <WindowHeaderButton onClick={onClose} title="Close" ariaLabel="Close panel">
      <CloseGlyph />
    </WindowHeaderButton>
  );
  return (
    <PanelCard data-panel-id={panelId} {...panelBodyAttrsFor(panelId)}>
      <div
        className={dragHandleClassName ? `flex items-center gap-2 ${dragHandleClassName}` : "flex items-center gap-2"}
        onContextMenu={ctx.onContextMenu}
      >
        <h2 className="font-bold">{title}</h2>
        {!clean && (own.length > 0 || close) && (
          <WindowHeaderActions panelId={dragHandleClassName ? panelId : undefined}>
            {own.map(actionButton)}
            {close}
          </WindowHeaderActions>
        )}
      </div>
      {ctx.menu}
      {children}
    </PanelCard>
  );
}
