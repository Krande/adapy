// The Minimal preset: the classic UI's panels and canvas, composed calmer.
//
// Opt-in (the "Layout" option, or `?preset=minimal`: see `../presetFlag`), for core's own UI. It is the classic
// preset with another frame: the same panels, the same saved arrangement, the same stores and
// commands. What it draws in place of the classic top bar:
//
//   * a slim tool rail down the left (a tab bar along the bottom on a phone), from the local
//     element list (`./elements`);
//   * panels opened from it as sheets next to the rail, over the canvas, one at a time -- the rail
//     never moves (a phone's sheets rise from above the tab bar);
//   * a selection bar at the bottom of the canvas while something is selected;
//   * chips on the canvas for the state that is on: a section, measuring, the selection, what is hidden;
//   * a quiet card in the middle of an empty canvas, to open a model, until it is closed.

import React from "react";
import {useShallow} from "zustand/react/shallow";

import {useMenuEscape} from "@/components/common/menuEscape";
import {setPropertiesOpenByDefault} from "@/components/info_box_selected_object/propertiesDefault";
import {ShortcutsDialogHost, openShortcutsDialog} from "@/components/options/ShortcutsModal";
import {useMeasureStore} from "@/state/measureStore";
import {useFeedbackConfig} from "@/utils/feedback/draftStore";
import MeasurePanel from "@/components/info_box_scene/MeasurePanel";
import SectionMassPanel from "@/components/info_box_scene/SectionMassPanel";
import {armMeasureTool, disarmMeasureTool} from "@/utils/measure/measureController";
import {useObjectInfoStore} from "@/state/objectInfoStore";
import {useSceneFrameStore} from "@/state/sceneFrameStore";
import {useSectionStore} from "@/state/sectionStore";
import {useTreeViewStore} from "@/state/treeViewStore";
import {activeUiShellVersion, subscribeActiveUiShell} from "@/plugins/uiShells";
import {useViewerHistoryStore} from "@/state/viewerHistoryStore";
import {useIsMobile, useIsWide, useMediaQuery} from "@/utils/useIsMobile";
import {loadedPart} from "@/utils/latePart";
import {usePanelsBehindPhoneSheet, usePhoneSheet} from "@/utils/usePhoneSheet";
import {sectionAxis} from "@/utils/scene/sectionOffset";
import {refsUnder} from "@/utils/tree_view/treeRefs";
import {useSelectionCount, useSelectionToken} from "@/viewport/api/useViewportSelection";
import {useSectionBounds} from "@/viewport/api/sectionBounds";
import {activeViewport} from "@/viewport/api/viewportApi";

import {openCommandPalette} from "../../CommandPalette";
import {useCommandsVersion} from "../../CommandButton";
import {getCommand, runCommand} from "../../commands";
import {CORE_COMMAND_IDS as C} from "../../coreCommandIds";
import {workingPlane} from "../../coreCommands";
import {CoreDialogsHost} from "../../CoreDialogsHost";
import {CORE_PANEL_IDS, corePanelEnv, registerCorePanels} from "../../corePanels";
import {openCoreDialog} from "../../coreDialogs";
import type {LayoutPreset} from "../../layout";
import {LayoutHost, usePanelStates, useLayout} from "../../LayoutHost";
import {layoutStore} from "../../layoutStore";
import {SectionToolbar} from "../../ModeToolbars";
import type {PanelEnv, RegisteredPanel} from "../../panel";
import type {PanelState} from "../../panelStates";
import {bringPhoneSheetForward} from "../../phoneSheets";
import {getPanel} from "../../registry";
import {PANEL_TOGGLE_ATTR} from "../../zoneKeys";
import {bringBackPanel, hide, isPanelOpen, reveal, setPutAwayPanels} from "../../reveal";
import {coreShortcutKeys} from "../../shortcuts";
import {pickUiChoice} from "../../uiChoices";
import {UiChoiceMark, UiPicker, UiPickerIcon, uiChoiceTitle, useUiChoices} from "../../UiPicker";
import {viewerLayoutPersistence} from "../../viewerPersistence";
import {CLASSIC_MENU_CLASS, ClassicColumn, ClassicFrame, type ClassicFrameSlots, TreeZone, classicPreset, useProceduralActive} from "../classic";
import {useClassicContext} from "../classicPlace";
import {toolbarPresence} from "../classicRules";
import {
  MINIMAL_ELEMENTS,
  RAIL_GROUPS,
  elementTitle,
  elementsIn,
  minimalElement,
  phoneTabs,
  sectionChipText,
  selectionLabel,
  type MinimalElement,
} from "./elements";
import {CloseIcon, HideRailIcon, MINIMAL_ICONS, MoreIcon, ShowRailIcon} from "./icons";
import {EmptyCard} from "./EmptyCard";
import {useEmptyCardStore} from "./emptyCardStore";
import {ScopePill, ScopeRow} from "./ScopePicker";
import {OpenChoices, useServerOpen} from "./OpenChoices";
import {PropertiesPanel, useObjectInfoHere} from "./PropertiesPanel";
import {focusNextWindow, putAwayPanels, usePutAway} from "./putAway";
import {isTyping} from "./escape";
import {useRailStore} from "./railStore";
import {layoutChoiceApplies} from "./served";

// ---------------------------------------------------------------------------
// What the elements read and do.
// ---------------------------------------------------------------------------

/** The preset's own sheets (not registered panels): the section controls, the help menu, the phone's "More". */
type LocalSheet = "section" | "measure" | "help" | "more" | "touch-help" | "open" | null;

interface SheetCtl {
  /** The one on screen. */
  sheet: LocalSheet;
  /** The one open: on a phone it may be put away behind a panel's sheet (`../../phoneSheets`), still mounted. */
  openSheet: LocalSheet;
  /** Open it, in front; null closes the one open. */
  setSheet: (s: LocalSheet) => void;
}

const SheetContext = React.createContext<SheetCtl>({sheet: null, openSheet: null, setSheet: () => {}});
const useSheet = () => React.useContext(SheetContext);

/** What the preset's own sheet is called among a phone's sheets. */
const phoneSheetId = (kind: string) => `minimal:${kind}`;

/** The preset's own sheet: which is open, and which is on screen. */
function useSheetCtl(): SheetCtl {
  const [openSheet, setOpenSheet] = React.useState<LocalSheet>(null);
  const isBehind = usePanelsBehindPhoneSheet();
  const sheet = openSheet && isBehind(phoneSheetId(openSheet)) ? null : openSheet;
  const setSheet = React.useCallback((s: LocalSheet) => {
    if (s) bringPhoneSheetForward(phoneSheetId(s));
    setOpenSheet(s);
  }, []);
  return React.useMemo(() => ({sheet, openSheet, setSheet}), [sheet, openSheet, setSheet]);
}

/** The rail's elements that open a column panel or a sheet: one of them is open at a time. */
const SHEET_PANELS = MINIMAL_ELEMENTS.filter((e) => e.panelId && e.panelId !== CORE_PANEL_IDS.tree && e.panelId !== CORE_PANEL_IDS.settings).map(
  (e) => e.panelId!,
);

/** Close the other sheets, so the one asked for is the only one (the tree drawer stays). */
function closeOtherSheets(keep: string | null, setSheet: (s: LocalSheet) => void): void {
  for (const id of [...SHEET_PANELS, CORE_PANEL_IDS.scene]) if (id !== keep && isPanelOpen(id)) hide(id);
  setSheet(null);
}

/** The keys of an element's shortcut, as the user has them bound. */
function keysOf(e: MinimalElement): string | null {
  return e.shortcut ? (coreShortcutKeys(e.shortcut) ?? null) : null;
}

/** Open a model: the upload in a viewer with a server (as the classic storage panel does), else the file picker. */
function openCommandId(): string {
  const up = getCommand(C.uploadFile);
  return up && (!up.when || up.when()) ? C.uploadFile : C.openFile;
}

/** Why a command cannot run now (null: it can); "Not offered" when it is not registered or not offered. */
function commandReason(id: string): string | null {
  const c = getCommand(id);
  if (!c || (c.when && !c.when())) return "Not offered here";
  return c.disabledReason?.() ?? null;
}

/** The elements' panels, with their open and offered state. */
function useElementPanels(env: PanelEnv): {panels: Map<string, RegisteredPanel>; states: ReadonlyMap<string, PanelState>} {
  const panels = new Map<string, RegisteredPanel>();
  for (const e of MINIMAL_ELEMENTS) {
    const p = e.panelId ? getPanel(e.panelId) : undefined;
    if (p) panels.set(p.id, p);
  }
  const scene = getPanel(CORE_PANEL_IDS.scene);
  if (scene) panels.set(scene.id, scene);
  const open = usePanelStates([...panels.values()], env);
  // A minimised panel is open and not on screen: its buttons are drawn, and act, as for a closed one.
  const isPutAway = usePutAway();
  const states = new Map([...open].map(([id, s]) => [id, s.open && isPutAway(id) ? {...s, open: false} : s]));
  return {panels, states};
}

interface ElementView {
  /** Not drawn at all (a server panel the classic UI would not offer). */
  omitted: boolean;
  disabled: boolean;
  /** Why it is disabled, as its tooltip. */
  reason: string | null;
  active: boolean;
  run: () => void;
  /** In place of the element's label and tooltip, where it does something else now (Open, offering choices). */
  label?: string;
  /** The phone tab's word, where it differs from the label. */
  short?: string;
  title?: string;
  /** It opens and closes a sheet: its pressed state is announced. */
  toggles?: boolean;
  /** The panel it is the button of, where the element itself names none (Open, for Storage). */
  panelId?: string;
}

/** Open, where it offers a project, online storage and a file: named for what it holds (a button
 *  called "Open…" is expected to open a file window), with Ctrl+O named as the direct pick of a file. */
export const OPEN_CHOICES_LABEL = "Projects and files";
/** Its phone tab's word. */
export const OPEN_CHOICES_SHORT = "Files";
export function openChoicesTitle(): string {
  const keys = coreShortcutKeys(C.openFile);
  return `Projects and files: a project, online storage or a file from this computer${keys ? ` (${keys} picks a file)` : ""}`;
}

/** How element `e` is drawn now, and what pressing it does. */
function useElementView(): (e: MinimalElement) => ElementView {
  const {env} = useLayout();
  const {sheet, setSheet} = useSheet();
  const {panels, states} = useElementPanels(env);
  const serverOpen = useServerOpen(env.restMode === true);
  useCommandsVersion();
  // What the commands' reasons read: the selection, the scene, the planes.
  useSelectionToken();
  useSceneFrameStore((s) => s.hasContent);
  return (e) => {
    if (e.panelId) {
      const p = panels.get(e.panelId);
      const s = states.get(e.panelId);
      if (!p || !s) return {omitted: true, disabled: true, reason: null, active: false, run: () => {}};
      // Open leads to Storage where it offers its choices: no second button for it.
      const byOpen = serverOpen && p.id === CORE_PANEL_IDS.storage;
      const omitted = byOpen || (e.group === "server" ? toolbarPresence(p, s, env) !== "shown" : false);
      return {
        omitted,
        disabled: !s.available,
        reason: s.available ? null : "Not available now",
        active: s.open,
        run: () => {
          if (s.open) {
            void hide(p.id);
            return;
          }
          if (SHEET_PANELS.includes(p.id)) closeOtherSheets(p.id, setSheet);
          if (!bringBackPanel(p.id)) void reveal(p.id);
        },
      };
    }
    if (e.sheet) {
      const active = sheet === e.sheet;
      // Measuring needs the 3D view, as the Measure command does.
      const reason = e.sheet === "measure" ? commandReason(C.measure) : null;
      return {
        omitted: false,
        disabled: !!reason,
        reason,
        active,
        run: () => {
          if (active) {
            setSheet(null);
            return;
          }
          if (e.sheet === "measure") closeOtherSheets(null, setSheet);
          if (e.sheet === "section") {
            closeOtherSheets(null, setSheet);
            // The first press cuts through the model (on Z, as the section toggle does), so one click shows a section.
            if (!useSectionStore.getState().planes.length && !commandReason(C.sectionToggle)) runCommand(C.sectionToggle);
          }
          setSheet(e.sheet ?? null);
        },
      };
    }
    // Open, where the server lists scopes: its three ways, in a sheet. It is the Storage panel's
    // button too: on while that is on screen, and a press then closes it.
    if (e.id === "open" && serverOpen) {
      const storage = CORE_PANEL_IDS.storage;
      const storageOpen = states.get(storage)?.open === true;
      const active = sheet === "open" || storageOpen;
      return {
        omitted: false,
        disabled: false,
        reason: null,
        active,
        label: OPEN_CHOICES_LABEL,
        short: OPEN_CHOICES_SHORT,
        title: openChoicesTitle(),
        toggles: true,
        panelId: storage,
        run: () => {
          if (storageOpen) void hide(storage);
          // A sheet put away behind it stays open, and is back on screen.
          if (active) return sheet ? setSheet(null) : undefined;
          closeOtherSheets(null, setSheet);
          setSheet("open");
        },
      };
    }
    const id = e.id === "open" ? openCommandId() : e.commandId!;
    const reason = commandReason(id);
    return {
      omitted: reason === "Not offered here" && e.group !== "file",
      disabled: !!reason,
      reason,
      active: false,
      run: () => void runCommand(id),
    };
  };
}

// ---------------------------------------------------------------------------
// Buttons.
// ---------------------------------------------------------------------------

// The preset's own palette, hard-coded dark: the theme's panel background can resolve to a pale
// grey, on which the rail's icons were hard to make out. Text and icons #e5e7eb on #111827 are
// 14.3:1, under the hover wash 10.8:1; the open tool's white on its blue (#2563eb at 30% over the
// rail) 13.1:1; the accent bar #3b82f6 on the rail 4.8:1.
/** The rail's, the tab bar's and the preset's cards' background, border and text. */
const DARK_BG = "bg-[#111827]";
const DARK_TEXT = "text-[#e5e7eb]";
const DARK_BORDER = "border-white/10";
/** The open / active tool: an accent wash, and (`ACCENT_BAR_*`) a 2 px accent bar on the rail's edge. */
const ACCENT_BG = "bg-[#2563eb]/30";
const ACCENT_BAR_LEFT =
  "before:absolute before:-left-1.5 before:top-1 before:bottom-1 before:w-0.5 before:rounded-full before:bg-[#3b82f6] before:content-['']";
const ACCENT_BAR_TOP =
  "before:absolute before:top-0 before:left-2 before:right-2 before:h-0.5 before:rounded-full before:bg-[#3b82f6] before:content-['']";

const RAIL_BUTTON =
  `group relative inline-flex h-9 w-9 items-center justify-center rounded-md ${DARK_TEXT} transition-colors ` +
  "hover:enabled:bg-white/10 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400 disabled:opacity-40";
const RAIL_BUTTON_ON = `${ACCENT_BG} text-white`;

/** A rail button's label, beside it on hover and focus. */
const RailLabel = ({text}: {text: string}) => (
  <span
    role="presentation"
    className="pointer-events-none absolute left-full top-1/2 z-50 ml-2 -translate-y-1/2 whitespace-nowrap rounded bg-gray-950/95 px-2 py-1 text-xs text-white opacity-0 shadow transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100"
  >
    {text}
  </span>
);

/** A rail button: its icon, its label and keys as the tooltip and the accessible name, and a label that shows on hover and focus. */
function RailButton({e, view}: {e: MinimalElement; view: ElementView}) {
  const Icon = MINIMAL_ICONS[e.icon];
  const title = view.title ?? elementTitle(e, keysOf(e));
  const panelId = e.panelId ?? view.panelId;
  return (
    <button
      type="button"
      className={`${RAIL_BUTTON} ${view.active ? `${RAIL_BUTTON_ON} ${ACCENT_BAR_LEFT}` : ""}`}
      data-testid={`minimal-tool-${e.id}`}
      {...(panelId ? {[PANEL_TOGGLE_ATTR]: panelId} : {})}
      aria-label={view.label ?? e.label}
      aria-pressed={e.panelId || e.sheet || view.toggles ? view.active : undefined}
      title={view.reason ? `${title}: ${view.reason}` : title}
      disabled={view.disabled}
      onClick={view.run}
    >
      <Icon />
      <RailLabel text={title} />
    </button>
  );
}

/** Whether the server offers feedback, followed as its config loads (`MinimalLayout` reads it). */
const useFeedbackOffered = (): boolean => useFeedbackConfig((s) => s.config?.enabled === true);

/** Feedback, through core's command (its dialog). */
const sendFeedback = () => void runCommand(C.feedback);

/** The help menu's entries: the shortcuts, every command (the palette), feedback, about. */
function helpEntries(feedback: boolean): {id: string; label: string; run: () => void}[] {
  return [
    {id: "shortcuts", label: `Keyboard shortcuts (?)`, run: () => openShortcutsDialog()},
    {id: "commands", label: `All commands (${coreShortcutKeys(C.commandPalette) ?? "Ctrl+K"})`, run: () => openCommandPalette()},
    ...(feedback ? [{id: "feedback", label: "Feedback", run: sendFeedback}] : []),
    {id: "about", label: "About", run: () => openCoreDialog({kind: "about"})},
  ];
}

const MENU_ITEM = "flex w-full items-center gap-2 rounded px-3 py-2 text-left text-sm hover:bg-white/10 focus-visible:bg-white/10 focus-visible:outline-none";

function HelpMenu({onDone, className}: {onDone: () => void; className: string}) {
  const feedback = useFeedbackOffered();
  return (
    <div role="menu" aria-label="Help" className={className} data-testid="minimal-help-menu">
      {helpEntries(feedback).map((h) => (
        <button
          key={h.id}
          type="button"
          role="menuitem"
          className={MENU_ITEM}
          data-testid={`minimal-help-${h.id}`}
          onClick={() => {
            onDone();
            h.run();
          }}
        >
          {h.label}
        </button>
      ))}
    </div>
  );
}

const CARD = `rounded-lg border ${DARK_BORDER} ${DARK_BG} ${DARK_TEXT} shadow-xl`;

// ---------------------------------------------------------------------------
// The rail (desktop) and the tab bar (phone).
// ---------------------------------------------------------------------------

/** Hiding or showing the rail with its own button takes the button away: the focus goes to the one
 *  that undoes it. */
const focusOther = {current: false};
function useFocusFromOther(ref: React.RefObject<HTMLButtonElement | null>): void {
  React.useEffect(() => {
    if (focusOther.current) ref.current?.focus();
    focusOther.current = false;
  }, [ref]);
}
function setRailHiddenByButton(hidden: boolean): void {
  focusOther.current = true;
  useRailStore.getState().setRailHidden(hidden);
}

/** In the hidden rail's place: a narrow strip of its own at the left edge, so it covers neither the
 *  tree nor a sheet, with the button that brings the rail back. */
function RailHandle() {
  const ref = React.useRef<HTMLButtonElement>(null);
  useFocusFromOther(ref);
  return (
    <div className={`relative z-30 flex h-full w-6 shrink-0 items-center border-r ${DARK_BORDER} ${DARK_BG}`}>
      <button
        ref={ref}
        type="button"
        className={`flex h-16 w-full items-center justify-center rounded-r ${DARK_TEXT} bg-white/10 hover:bg-white/20 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400`}
        data-testid="minimal-rail-show"
        aria-label="Show the tool rail"
        title="Show the tool rail"
        onClick={() => setRailHiddenByButton(false)}
      >
        <ShowRailIcon />
      </button>
    </div>
  );
}

function Rail() {
  const hideRef = React.useRef<HTMLButtonElement>(null);
  useFocusFromOther(hideRef);
  const view = useElementView();
  const {sheet, setSheet} = useSheet();
  const groups = RAIL_GROUPS.map((g) => ({g, items: elementsIn(g).map((e) => ({e, v: view(e)})).filter((x) => !x.v.omitted)})).filter((x) => x.items.length);
  const top = groups.filter((x) => x.g !== "system");
  const foot = groups.filter((x) => x.g === "system");
  // The help menu closes on a press anywhere outside the rail.
  const navRef = React.useRef<HTMLElement>(null);
  React.useEffect(() => {
    if (sheet !== "help") return;
    const onDown = (ev: PointerEvent) => {
      if (navRef.current && !navRef.current.contains(ev.target as Node)) setSheet(null);
    };
    window.addEventListener("pointerdown", onDown, true);
    return () => window.removeEventListener("pointerdown", onDown, true);
  }, [sheet, setSheet]);
  return (
    <nav
      ref={navRef}
      aria-label="Tools"
      data-testid="minimal-rail"
      className={`relative z-30 flex h-full w-12 shrink-0 flex-col items-center gap-1 border-r ${DARK_BORDER} ${DARK_BG} py-2`}
    >
      {top.map((x, i) => (
        <React.Fragment key={x.g}>
          {i > 0 && <div role="separator" className="my-1 h-px w-6 bg-white/15" />}
          {x.items.map(({e, v}) => (
            <RailButton key={e.id} e={e} view={v} />
          ))}
        </React.Fragment>
      ))}
      <div className="mt-auto flex flex-col items-center gap-1">
        <UiPicker testId="minimal-ui-picker" className={(open) => `${RAIL_BUTTON} ${open ? `${RAIL_BUTTON_ON} ${ACCENT_BAR_LEFT}` : ""}`}>
          {(label) => (
            <>
              <UiPickerIcon />
              <RailLabel text={`User interface: ${label}`} />
            </>
          )}
        </UiPicker>
        {foot.flatMap((x) => x.items).map(({e, v}) => (
          <RailButton key={e.id} e={e} view={v} />
        ))}
        <button
          ref={hideRef}
          type="button"
          className={RAIL_BUTTON}
          data-testid="minimal-rail-hide"
          aria-label="Hide the tool rail"
          title="Hide the tool rail"
          onClick={() => {
            if (sheet === "help") setSheet(null);
            setRailHiddenByButton(true);
          }}
        >
          <HideRailIcon />
        </button>
      </div>
      {sheet === "help" && <HelpMenu onDone={() => setSheet(null)} className={`${CARD} absolute bottom-2 left-full z-40 ml-2 w-60 p-1`} />}
    </nav>
  );
}

const TAB = `relative flex min-w-0 flex-1 flex-col items-center justify-center gap-0.5 py-1.5 text-[11px] leading-tight ${DARK_TEXT} hover:enabled:bg-white/10 disabled:opacity-40`;
const TAB_ON = `${ACCENT_BG} text-white ${ACCENT_BAR_TOP}`;

function TabBar() {
  const view = useElementView();
  const {sheet, setSheet} = useSheet();
  const {tabs} = phoneTabs();
  return (
    <nav
      aria-label="Tools"
      data-testid="minimal-tabbar"
      className={`relative z-30 flex w-full shrink-0 flex-row border-t ${DARK_BORDER} ${DARK_BG} pb-[env(safe-area-inset-bottom,0px)] ${DARK_TEXT}`}
    >
      {tabs.map((e) => {
        const v = view(e);
        if (v.omitted) return null;
        const Icon = MINIMAL_ICONS[e.icon];
        return (
          <button
            key={e.id}
            type="button"
            className={`${TAB} ${v.active ? TAB_ON : ""}`}
            data-testid={`minimal-tool-${e.id}`}
            {...(v.panelId ? {[PANEL_TOGGLE_ATTR]: v.panelId} : {})}
            aria-label={v.label ?? e.label}
            title={v.title}
            aria-pressed={e.panelId || e.sheet || v.toggles ? v.active : undefined}
            disabled={v.disabled}
            onClick={v.run}
          >
            <Icon />
            <span className="max-w-full truncate">{e.id === "properties" ? "Info" : (v.short ?? v.label ?? e.label).replace(/^Open a model$/, "Open").replace(/^Selection tree$/, "Tree")}</span>
          </button>
        );
      })}
      <button
        type="button"
        className={`${TAB} ${sheet === "more" ? TAB_ON : ""}`}
        data-testid="minimal-tool-more"
        aria-label="More tools"
        aria-pressed={sheet === "more"}
        onClick={() => {
          if (sheet === "more") setSheet(null);
          else {
            closeOtherSheets(null, setSheet);
            setSheet("more");
          }
        }}
      >
        <MoreIcon />
        <span>More</span>
      </button>
    </nav>
  );
}

/** The interfaces to pick from, as rows of the phone's "More". */
function UiRows() {
  const {choices, active} = useUiChoices();
  return (
    <div role="group" aria-label="User interface" data-testid="minimal-ui-rows">
      <div className="px-3 pt-1 text-xs opacity-60">User interface</div>
      {choices.map((c) => (
        <button
          key={c.key}
          type="button"
          role="menuitemradio"
          aria-checked={c.key === active}
          className={MENU_ITEM}
          title={uiChoiceTitle(c)}
          onClick={() => pickUiChoice(c.key, "switcher")}
        >
          <UiChoiceMark active={c.key === active} />
          <span>{c.label}</span>
        </button>
      ))}
    </div>
  );
}

/** A phone's sheet behind the one in front: unseen and out of reach, and mounted, so nothing in it ends. */
const PUT_AWAY: React.CSSProperties = {visibility: "hidden"};

/** The phone's "More": the rail's other tools, the interfaces, then help, as a list. */
function MoreSheet() {
  const view = useElementView();
  const {setSheet} = useSheet();
  const {env} = useLayout();
  const {more} = phoneTabs();
  const {away} = usePhoneSheet(phoneSheetId("more"), true);
  return (
    <div style={away ? PUT_AWAY : undefined} className={`${CARD} absolute inset-x-0 bottom-0 z-30 max-h-[70%] overflow-y-auto rounded-b-none p-1`} role="menu" aria-label="More tools" data-testid="minimal-more">
      <ScopeRow restMode={env.restMode === true} onPicked={() => setSheet(null)} />
      {more.map((e) => {
        if (e.sheet === "help") return null;
        const v = view(e);
        if (v.omitted) return null;
        const Icon = MINIMAL_ICONS[e.icon];
        return (
          <button
            key={e.id}
            type="button"
            role="menuitem"
            className={`${MENU_ITEM} disabled:opacity-40`}
            data-testid={`minimal-tool-${e.id}`}
            aria-label={v.label ?? e.label}
            disabled={v.disabled}
            onClick={() => {
              setSheet(null);
              v.run();
            }}
          >
            <Icon />
            <span>{v.label ?? e.label}</span>
          </button>
        );
      })}
      <div role="separator" className="mx-2 my-1 h-px bg-white/15" />
      <UiRows />
      <div role="separator" className="mx-2 my-1 h-px bg-white/15" />
      <HelpMenu onDone={() => setSheet(null)} className="" />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sheets: the column panels next to the rail, and the preset's own.
// ---------------------------------------------------------------------------

/** One of the preset's own sheets: next to the rail, or a bottom sheet on a phone. */
function ToolSheet({kind, title, closeLabel, phone, children}: {kind: string; title: string; closeLabel?: string; phone: boolean; children: React.ReactNode}) {
  const {setSheet} = useSheet();
  const {away} = usePhoneSheet(phoneSheetId(kind), phone);
  return (
    <div
      style={away ? PUT_AWAY : undefined}
      className={`${CARD} ${phone ? "absolute inset-x-0 bottom-0 z-30 max-h-[70%] overflow-y-auto rounded-b-none" : "pointer-events-auto mx-2 w-fit max-w-[calc(100vw-4rem)]"} flex flex-col gap-1 p-2`}
      role="dialog"
      aria-label={title}
      data-testid={`minimal-sheet-${kind}`}
    >
      <div className="flex items-center justify-between gap-2 px-1 text-sm font-semibold">
        <span>{title}</span>
        <button type="button" className="rounded p-1 hover:bg-white/10" aria-label={closeLabel ?? `Close ${title.toLowerCase()}`} onClick={() => setSheet(null)}>
          <CloseIcon />
        </button>
      </div>
      {children}
    </div>
  );
}

/** Show the Storage panel, as the only sheet. */
function openStorageSheet(setSheet: (s: LocalSheet) => void): void {
  closeOtherSheets(CORE_PANEL_IDS.storage, setSheet);
  focusNextWindow(CORE_PANEL_IDS.storage);
  void reveal(CORE_PANEL_IDS.storage);
}

/** The ways to open (a project, online storage, this computer), from the rail's Open. */
function OpenSheet({phone}: {phone: boolean}) {
  const {setSheet} = useSheet();
  return (
    <ToolSheet kind="open" title="Open" closeLabel="Close projects and files" phone={phone}>
      <div className={phone ? "w-full" : "w-80 max-w-full"}>
        <OpenChoices phone={phone} onChosen={() => setSheet(null)} openStorage={() => openStorageSheet(setSheet)} />
      </div>
    </ToolSheet>
  );
}

function SectionSheet({phone}: {phone: boolean}) {
  return (
    <ToolSheet kind="section" title="Section" phone={phone}>
      {/* One width, whatever it says: the weights change with every step of a drag. */}
      <div className={`flex flex-col gap-1 ${phone ? "w-full" : "w-[22.5rem] max-w-full"}`}>
        <SectionToolbar className="flex flex-wrap items-center gap-1 text-sm" />
        <SectionMassPanel />
      </div>
    </ToolSheet>
  );
}

/**
 * The measuring options (the Scene panel's Measure tab, on its own). Opening it takes the Distance
 * tool up, so two clicks on the model give a distance; closing it puts the tool down (the tab's own
 * rule). Armed in an effect: one panel's tab closing in the same change puts its tool down first.
 */
function MeasureSheet({phone}: {phone: boolean}) {
  React.useEffect(() => {
    if (!useMeasureStore.getState().tool) armMeasureTool("distance");
  }, []);
  return (
    <ToolSheet kind="measure" title="Measure" phone={phone}>
      <div className="w-80 max-w-full">
        <MeasurePanel />
      </div>
    </ToolSheet>
  );
}

/** Drawn by `PropertiesPanel`, not by the classic column. */
const OWN_FRAME = [CORE_PANEL_IDS.objectInfo];
const STORAGE = [CORE_PANEL_IDS.storage];

/** The Storage panel is a card under the scope, as tall as its list: on a phone it reaches the bottom,
 *  so it takes turns with the sheets. What of the column is put away for it. */
function usePhoneStorageAway(phone: boolean): readonly string[] | undefined {
  const {env} = useLayout();
  const panel = getPanel(CORE_PANEL_IDS.storage);
  const state = usePanelStates(panel ? [panel] : [], env).get(CORE_PANEL_IDS.storage);
  const {away} = usePhoneSheet(CORE_PANEL_IDS.storage, phone && !!state?.open && state.available);
  return away ? STORAGE : undefined;
}

/** Where the sheets are: a box over the canvas's top-left, right of the tree drawer when it is open. */
function Sheets() {
  const phone = useIsMobile();
  const wide = useIsWide();
  const proceduralActive = useProceduralActive();
  const {sheet} = useSheet();
  const isTreeCollapsed = useTreeViewStore((s) => s.isTreeCollapsed);
  const treeViewWidth = useTreeViewStore((s) => s.treeViewWidth);
  const shift = !isTreeCollapsed && wide ? treeViewWidth : 0;
  const {env} = useLayout();
  return (
    <div className="relative h-full w-full" data-testid="minimal-sheets">
      <div className={CLASSIC_MENU_CLASS} style={{paddingLeft: `${shift}px`}}>
        {/* The scope, above the sheets: always there (with a server), so a sheet opening never moves it. */}
        <div className="pointer-events-auto self-start px-2 empty:hidden">
          <ScopePill restMode={env.restMode === true} />
        </div>
        {sheet === "section" && !phone && <SectionSheet phone={false} />}
        {sheet === "measure" && !phone && <MeasureSheet phone={false} />}
        {sheet === "open" && !phone && <OpenSheet phone={false} />}
        {!phone && <PropertiesPanel phone={false} escape={sheet === null} />}
        <ClassicColumn proceduralActive={proceduralActive} except={OWN_FRAME} away={usePhoneStorageAway(phone)} />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Over the canvas: the empty state, the chips, the selection bar.
// ---------------------------------------------------------------------------

/** A finger, not a mouse: where keyboard hints make no sense, touch help takes their place. */
const COARSE_POINTER_QUERY = "(pointer: coarse)";

const LINK = "underline-offset-2 hover:underline";

function EmptyState() {
  const hasContent = useSceneFrameStore((s) => s.hasContent);
  const proceduralActive = useProceduralActive();
  const coarse = useMediaQuery(COARSE_POINTER_QUERY);
  const phone = useIsMobile();
  const {sheet, setSheet} = useSheet();
  const {env} = useLayout();
  const serverOpen = useServerOpen(env.restMode === true);
  const closed = useEmptyCardStore((s) => s.closed);
  useCommandsVersion();
  if (hasContent || proceduralActive || closed) return null;
  // The rail's Open sheet shows the same choices: one at a time.
  if (serverOpen && sheet === "open") return null;
  const open = openCommandId();
  const palette = coreShortcutKeys(C.commandPalette) ?? "Ctrl+K";
  return (
    <div className="pointer-events-none absolute inset-0 z-[4] flex items-center justify-center p-4" data-testid="minimal-empty">
      <EmptyCard title="Ada Studio" className={`${CARD} ${serverOpen ? "w-96" : "w-80"}`}>
        {serverOpen ? (
          <OpenChoices phone={phone} onChosen={() => {}} openStorage={() => openStorageSheet(setSheet)} />
        ) : (
          <>
            <button
              type="button"
              className="w-full rounded-md bg-sky-600 px-4 py-2 text-sm font-semibold text-white hover:bg-sky-500 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-300"
              data-testid="minimal-open"
              aria-label="Open a model"
              onClick={() => runCommand(open)}
            >
              Open a model
            </button>
            <div className="text-sm opacity-75">or drop a file anywhere</div>
          </>
        )}
        {coarse ? (
          <button
            type="button"
            className={`${LINK} min-h-11 px-4 text-sm opacity-80`}
            data-testid="minimal-empty-help"
            onClick={() => {
              closeOtherSheets(null, setSheet);
              setSheet("touch-help");
            }}
          >
            Help
          </button>
        ) : (
          <div className="flex flex-col gap-1 text-xs opacity-60">
            <button type="button" className={LINK} onClick={() => openShortcutsDialog()}>
              Keyboard shortcuts (?)
            </button>
            <button type="button" className={LINK} onClick={() => openCommandPalette()}>
              {palette} for all commands
            </button>
          </div>
        )}
      </EmptyCard>
    </div>
  );
}

/** How many of the loaded objects are hidden, recounted after each undoable change (hiding and
 *  showing are) and each change of the selection or the tree. The viewport's own count (each object
 *  once, Scene tree or not: a model opened from disk has none); else counted over the tree's rows. */
function useHiddenCount(): number {
  const tree = useTreeViewStore((s) => s.treeData);
  const last = useViewerHistoryStore((s) => s.past[s.past.length - 1]);
  const future = useViewerHistoryStore((s) => s.future.length);
  const selection = useSelectionToken();
  const [n, setN] = React.useState(0);
  React.useEffect(() => {
    const t = setTimeout(() => {
      const v = activeViewport();
      if (!v || (v.hasHidden && !v.hasHidden())) return setN(0);
      if (v.hiddenCount) return setN(v.hiddenCount());
      if (!tree) return setN(0);
      const read = v.objectVisibility();
      let hidden = 0;
      for (const r of refsUnder([tree])) if (read(r.model, r.id, r.node) === "hidden") hidden++;
      setN(hidden);
    }, 60);
    return () => clearTimeout(t);
  }, [tree, last, future, selection]);
  return n;
}

const CHIP = "pointer-events-auto inline-flex items-center overflow-hidden rounded-full border border-white/15 bg-gray-900/85 text-xs text-white shadow backdrop-blur";
const CHIP_TEXT = "px-2.5 py-1 hover:bg-white/10 focus-visible:bg-white/10 focus-visible:outline-none";
const CHIP_X = "border-l border-white/15 px-1.5 py-1 hover:bg-white/10 focus-visible:bg-white/10 focus-visible:outline-none";

function Chip({kind, text, onText, textLabel, onClear, clearLabel}: {kind: string; text: string; onText?: () => void; textLabel?: string; onClear: () => void; clearLabel: string}) {
  return (
    <span className={CHIP} data-testid={`minimal-chip-${kind}`}>
      {onText ? (
        <button type="button" className={CHIP_TEXT} onClick={onText} aria-label={textLabel ?? text} title={textLabel}>
          {text}
        </button>
      ) : (
        <span className="px-2.5 py-1">{text}</span>
      )}
      <button type="button" className={CHIP_X} onClick={onClear} aria-label={clearLabel} title={clearLabel}>
        ×
      </button>
    </span>
  );
}

const AXIS = ["X", "Y", "Z"] as const;

function Chips() {
  const {sheet, setSheet} = useSheet();
  const {planes} = useSectionStore(useShallow((s) => ({planes: s.planes, activeId: s.activeId})));
  const shift = useSceneFrameStore((s) => s.offset);
  const bounds = useSectionBounds();
  const {tool, measurements} = useMeasureStore(useShallow((s) => ({tool: s.tool, measurements: s.measurements.length})));
  const selected = useSelectionCount();
  const hidden = useHiddenCount();
  // Centred on the canvas the tree drawer leaves, clear of the scope pill at its top-left
  // (up to 15 rem with its margins): on a phone, below it.
  const phone = useIsMobile();
  const wide = useIsWide();
  const treeOpen = useTreeViewStore((s) => !s.isTreeCollapsed);
  const treeViewWidth = useTreeViewStore((s) => s.treeViewWidth);
  const inset = treeOpen && wide ? treeViewWidth : 0;
  const chips: React.ReactNode[] = [];
  if (planes.length) {
    const plane = workingPlane();
    const at = sectionAxis(plane, bounds, shift);
    const more = planes.length > 1 ? ` (+${planes.length - 1})` : "";
    chips.push(
      <Chip
        key="section"
        kind="section"
        text={sectionChipText(AXIS[at.axis], at.position, plane?.enabled !== false) + more}
        textLabel="Section settings"
        onText={() => {
          closeOtherSheets(null, setSheet);
          setSheet("section");
        }}
        onClear={() => runCommand(C.sectionClear)}
        clearLabel="Remove section planes"
      />,
    );
  }
  if (tool || measurements) {
    const text = tool ? `Measuring: ${tool === "edgeAngle" ? "edge angle" : tool}` : `${measurements} measurement${measurements === 1 ? "" : "s"}`;
    chips.push(
      <Chip
        key="measure"
        kind="measure"
        text={text}
        textLabel="Measure"
        onText={() => {
          closeOtherSheets(null, setSheet);
          setSheet("measure");
        }}
        onClear={() => {
          if (sheet === "measure") setSheet(null);
          disarmMeasureTool();
          runCommand(C.measureClear);
        }}
        clearLabel="Stop measuring and remove measurements"
      />,
    );
  }
  if (selected) chips.push(<Chip key="selected" kind="selected" text={`${selected} selected`} onClear={() => runCommand(C.clearSelection)} clearLabel="Clear selection" />);
  if (hidden) chips.push(<Chip key="hidden" kind="hidden" text={`${hidden} hidden`} onClear={() => runCommand(C.showAll)} clearLabel="Show all" />);
  if (!chips.length) return null;
  return (
    <div
      className={`pointer-events-none absolute z-[6] flex -translate-x-1/2 flex-wrap justify-center gap-1.5 ${phone ? "left-1/2 top-12 max-w-[calc(100%-1rem)]" : "top-2"}`}
      style={phone ? undefined : {left: `calc(${inset}px + (100% - ${inset}px) / 2)`, maxWidth: `calc(100% - ${inset}px - 30rem)`}}
      data-testid="minimal-chips"
      aria-live="polite"
    >
      {chips}
    </div>
  );
}

/** Wide enough for the selection bar's words: the bar (about 36 rem with them) stays clear of the view cube (about 13 rem on each side). */
const BAR_LABELS_QUERY = "(min-width: 1100px)";

const BAR_BUTTON =
  "inline-flex h-8 min-w-8 items-center justify-center gap-1 rounded-md px-2 text-xs hover:enabled:bg-white/10 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400 disabled:opacity-40";

function SelectionBar() {
  const count = useSelectionCount();
  const name = useObjectInfoStore((s) => s.name);
  const phone = useIsMobile();
  // Words beside the icons only where the bar has room between the view cube's corner and the left edge.
  const roomy = useMediaQuery(BAR_LABELS_QUERY);
  const {sheet, setSheet} = useSheet();
  const {env} = useLayout();
  const {states} = useElementPanels(env);
  useCommandsVersion();
  if (!count) return null;
  // A phone's sheets cover the bottom of the canvas: the bar waits for them.
  if (phone && (sheet || SHEET_PANELS.some((id) => states.get(id)?.open))) return null;
  const propsOpen = !!states.get(CORE_PANEL_IDS.objectInfo)?.open;
  const label = selectionLabel(count, name);
  const action = (id: string) => {
    const e = minimalElement(id);
    const Icon = MINIMAL_ICONS[e.icon];
    const reason = commandReason(e.commandId!);
    const title = elementTitle(e, keysOf(e));
    return (
      <button
        key={id}
        type="button"
        className={`${BAR_BUTTON} shrink-0`}
        data-testid={`minimal-tool-${id}`}
        aria-label={e.label}
        title={reason ? `${title}: ${reason}` : title}
        disabled={!!reason}
        onClick={() => runCommand(e.commandId!)}
      >
        <Icon />
        {roomy && id !== "clear" && <span>{id === "isolate" ? "Isolate" : e.label}</span>}
      </button>
    );
  };
  return (
    <div
      role="toolbar"
      aria-label="Selection"
      data-view-bottom-overlay=""
      data-testid="minimal-selection-bar"
      className={`${CARD} absolute left-1/2 z-[6] flex -translate-x-1/2 items-center gap-0.5 p-1 ${phone ? "bottom-[108px] max-w-[calc(100%-1rem)]" : "bottom-3 max-w-[calc(100%-26rem)]"}`}
    >
      <span className="min-w-0 max-w-[14rem] truncate px-2 text-xs font-semibold" title={label}>
        {label}
      </span>
      <button
        type="button"
        className={`${BAR_BUTTON} shrink-0 ${propsOpen ? RAIL_BUTTON_ON : ""}`}
        data-testid="minimal-properties"
        aria-label="Object info"
        aria-pressed={propsOpen}
        title="Object info"
        onClick={() => {
          if (propsOpen) return void hide(CORE_PANEL_IDS.objectInfo);
          closeOtherSheets(CORE_PANEL_IDS.objectInfo, setSheet);
          if (!bringBackPanel(CORE_PANEL_IDS.objectInfo)) void reveal(CORE_PANEL_IDS.objectInfo);
        }}
      >
        <MINIMAL_ICONS.properties />
        {roomy && <span>Object info</span>}
      </button>
      {action("fit-selection")}
      {action("hide")}
      {action("isolate")}
      {action("clear")}
    </div>
  );
}

/** The gestures, as the camera's touch defaults have them (Settings can change them). */
export const TOUCH_GESTURES: readonly {gesture: string; does: string}[] = [
  {gesture: "Tap", does: "select a part"},
  {gesture: "One finger", does: "orbit"},
  {gesture: "Pinch", does: "zoom"},
  {gesture: "Two fingers", does: "pan"},
];

const SHEET_BUTTON = "min-h-11 flex-1 rounded-md border border-white/15 px-3 text-sm hover:bg-white/10 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400";

/** A short help for a touch screen: the gestures, and the way to every command and to About. */
function TouchHelp() {
  const {setSheet} = useSheet();
  const feedback = useFeedbackOffered();
  const done = (then?: () => void) => {
    setSheet(null);
    then?.();
  };
  return (
    <div className="absolute inset-0 z-[7] flex items-center justify-center bg-black/40 p-4" onClick={() => done()}>
      <div
        className={`${CARD} flex w-80 max-w-full flex-col gap-3 p-4`}
        role="dialog"
        aria-modal="true"
        aria-label="Help"
        data-testid="minimal-touch-help"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <span className="text-base font-semibold">Help</span>
          <button type="button" className="min-h-11 min-w-11 rounded p-2 hover:bg-white/10" aria-label="Close help" onClick={() => done()}>
            <CloseIcon />
          </button>
        </div>
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 text-sm">
          {TOUCH_GESTURES.map((g) => (
            <React.Fragment key={g.gesture}>
              <dt className="font-semibold">{g.gesture}</dt>
              <dd>{g.does}</dd>
            </React.Fragment>
          ))}
        </dl>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={SHEET_BUTTON} data-testid="minimal-touch-help-commands" onClick={() => done(openCommandPalette)}>
            All commands
          </button>
          {feedback && (
            <button type="button" className={SHEET_BUTTON} data-testid="minimal-touch-help-feedback" onClick={() => done(sendFeedback)}>
              Feedback
            </button>
          )}
          <button type="button" className={SHEET_BUTTON} data-testid="minimal-touch-help-about" onClick={() => done(() => openCoreDialog({kind: "about"}))}>
            About
          </button>
        </div>
      </div>
    </div>
  );
}

/** The phone's Object info sheet, as one of the phone's sheets. */
function PhoneProperties() {
  const {sheet} = useSheet();
  const {away} = usePhoneSheet(CORE_PANEL_IDS.objectInfo, useObjectInfoHere(true));
  return (
    <div className="contents" style={away ? PUT_AWAY : undefined}>
      <PropertiesPanel phone escape={sheet === null && !away} />
    </div>
  );
}

function OverCanvas() {
  const phone = useIsMobile();
  const {sheet, openSheet} = useSheet();
  return (
    <>
      <EmptyState />
      <Chips />
      <SelectionBar />
      {phone && <PhoneProperties />}
      {phone && openSheet === "section" && <SectionSheet phone />}
      {phone && openSheet === "measure" && <MeasureSheet phone />}
      {phone && openSheet === "open" && <OpenSheet phone />}
      {phone && openSheet === "more" && <MoreSheet />}
      {sheet === "touch-help" && <TouchHelp />}
    </>
  );
}

// ---------------------------------------------------------------------------
// The frame and the preset.
// ---------------------------------------------------------------------------

/** "?" opens the shortcuts; Escape closes the preset's own sheet. */
function useMinimalKeys(on: boolean, sheet: LocalSheet, setSheet: (s: LocalSheet) => void): void {
  React.useEffect(() => {
    if (!on) return;
    const onKey = (e: KeyboardEvent) => {
      if (isTyping(e.target) || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "?") {
        e.preventDefault();
        openShortcutsDialog();
      } else if (e.key === "Escape" && sheet) setSheet(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [on, sheet, setSheet]);
}

/** The Minimal frame for core's own UI. A composed UI shell has chrome of its own and gets the classic
 *  frame, at the same place in the tree, so that switching between the two keeps the 3D view. */
export function MinimalFrame() {
  const phone = useIsMobile();
  const railHidden = useRailStore((s) => s.hidden);
  React.useSyncExternalStore(subscribeActiveUiShell, activeUiShellVersion, activeUiShellVersion);
  const own = layoutChoiceApplies();
  React.useLayoutEffect(() => {
    if (!own) return;
    setPutAwayPanels(putAwayPanels);
    return () => setPutAwayPanels(null);
  }, [own]);
  // Properties is opened to be read: its list starts unfolded here (the classic UI keeps it folded).
  React.useEffect(() => {
    if (!own) return;
    setPropertiesOpenByDefault(true);
    return () => setPropertiesOpenByDefault(false);
  }, [own]);
  const ctl = useSheetCtl();
  const {sheet, setSheet} = ctl;
  useMinimalKeys(own, sheet, setSheet);
  // The menus among them: Escape closes the menu and does not reach the builder or a measurement.
  useMenuEscape(own && (sheet === "help" || sheet === "more" || sheet === "touch-help"), () => setSheet(null));
  const slots: ClassicFrameSlots = {
    chrome: () => (
      <>
        <div className={"relative h-full"}>
          <TreeZone />
        </div>
        <div className={"relative top-0 left-0"}>
          <Sheets />
        </div>
      </>
    ),
    overViewport: <OverCanvas />,
    unfloated: phone ? OWN_FRAME : undefined,
  };
  return (
    <SheetContext.Provider value={ctl}>
      <div className={`flex h-full w-full ${phone ? "flex-col" : "flex-row"}`} data-minimal-preset={own ? (phone ? "phone" : "desktop") : undefined}>
        {own && !phone && (railHidden ? <RailHandle /> : <Rail />)}
        {/* On a phone, the panels' bottom sheets (fixed to the window) end above the tab bar: this box is their containing block. */}
        <div className="relative min-h-0 min-w-0 flex-1" style={own && phone ? {transform: "translateZ(0)"} : undefined}>
          <ClassicFrame slots={own ? slots : undefined} />
        </div>
        {own && phone && <TabBar />}
      </div>
      {own && <ShortcutsDialogHost />}
      {/* The composed layout above draws the palette's dialogs (feedback among them); About is this preset's own. */}
      {own && <CoreDialogsHost only={["about"]} />}
    </SheetContext.Provider>
  );
}

/** The classic preset, with the Minimal frame. Same id: it reads and writes the classic arrangement. */
export const minimalPreset: LayoutPreset = {
  ...classicPreset,
  label: "Minimal",
  description: "A calm layout: a tool rail, sheets over the canvas, a selection bar and state chips.",
  frame: loadedPart(MinimalFrame),
};

/** The Minimal UI through the layout host. */
export default function MinimalLayout() {
  registerCorePanels();
  const env = React.useMemo(() => corePanelEnv(), []);
  const context = useClassicContext();
  React.useEffect(() => {
    if (!layoutStore.getState().hydrated) void layoutStore.getState().hydrate(viewerLayoutPersistence());
  }, []);
  // Whether the server offers Feedback, for Help and the palette's command (as the classic layout reads it).
  React.useEffect(() => {
    if (env.restMode) void useFeedbackConfig.getState().load();
  }, [env]);
  return <LayoutHost preset={minimalPreset} env={env} context={context} />;
}
