// Loads what the page needs on the way to its first picture before the first render, all of it at
// once, so that nothing on that way suspends (`utils/latePart` says what that costs).

import {
  AppRootPart,
  AuthGatePart,
  ClassicLayoutPart,
  ComposedLayoutPart,
  CoreShellRootPart,
  MinimalLayoutPart,
  ModeSceneScopePart,
  NativeViewportPart,
  StatusBarPart,
} from "@/layout/firstPictureParts";
import {pageKind} from "@/layout/pageKind";
import {startupPreset} from "@/layout/presets/presetFlag";
import {noteBootBaseline} from "@/layout/shellRegistrations";
import {ownShellPart} from "@/plugins/UiShellHost";
import {activeUiShellId, getUiShell, switchesInPlace} from "@/plugins/uiShells";
import {runtime} from "@/runtime/config";
import {usePerfStore} from "@/state/perfStore";
import {loadPartOf} from "@/utils/latePart";

type Loadable = {load(): Promise<unknown>};

export interface FirstPictureParts {
  /** What the page cannot be drawn without. */
  needed: Loadable[];
  /** What the page is drawn without when it is late: the strips around the view (the status bar, and the
   *  shell's own header, footer and rail, loaders from outside core), and the three.js-free viewport. */
  wanted: Loadable[];
}

/**
 * How long those may keep the page back once everything else is there. The 3D view is what the strips
 * leave: a model fitted before they come is fitted to a view that then changes its size, which is worth a
 * short wait, but not a page that stays blank for a file that never comes. Counted from the rest's
 * arrival: on a slow network it would else be over before the page could be drawn at all.
 */
export const WANTED_WAIT_MS = 1000;

/** The parts of this page's first picture: those of the shell, the preset and the viewport in use. */
export function firstPictureParts(): FirstPictureParts {
  // The canvas-less pages load as they are drawn.
  if (pageKind() !== "viewer") return {needed: [], wanted: []};
  const gate = runtime.isRestMode() ? [AuthGatePart] : [];
  const shell = getUiShell(activeUiShellId());
  // A shell with a root of its own, and core's root, which such a shell takes around its UI.
  if (shell && !switchesInPlace(shell)) return {needed: [...(shell.load ? [ownShellPart(shell)] : []), AppRootPart, ...gate], wanted: []};
  const chrome = shell?.chrome;
  const needed = [
    CoreShellRootPart,
    ...gate,
    ComposedLayoutPart,
    startupPreset() === "minimal" ? MinimalLayoutPart : ClassicLayoutPart,
    ModeSceneScopePart,
  ];
  const own = [chrome?.header, chrome?.footer, chrome?.rail].filter((l) => typeof l === "function");
  const wanted = [
    ...(chrome?.statusItems && !chrome.footer ? [StatusBarPart] : []),
    ...(usePerfStore.getState().renderBackend === "adacpp-native" ? [NativeViewportPart] : []),
    ...own.map((load) => ({load: () => loadPartOf(load)})),
  ];
  return {needed, wanted};
}

/**
 * Resolves when those parts are loaded, or the wanted ones have had their time. Never rejects, as the page
 * is drawn after it: a part that failed throws its error when it is drawn, to the boundary that always
 * caught it, and one that is late comes through its Suspense.
 */
export async function loadFirstPicture(): Promise<void> {
  try {
    const shell = getUiShell(activeUiShellId());
    // What the shell's chrome registers as it loads is told from what its plugin had before.
    if (shell) noteBootBaseline(shell);
    const {needed, wanted} = firstPictureParts();
    const all = (parts: Loadable[]) => Promise.allSettled(parts.map((p) => p.load()));
    const others = all(wanted);
    await all(needed);
    if (!wanted.length) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    await Promise.race([others, new Promise((done) => (timer = setTimeout(done, WANTED_WAIT_MS)))]);
    clearTimeout(timer);
  } catch (err) {
    console.error("[viewer] loading the first picture's parts early failed; they load as they are drawn", err);
  }
}
