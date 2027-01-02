// The bottom sheets of a phone: which are open, and which one is in front.
//
// A phone has room for one sheet at the bottom. Every panel that is a sheet there places itself at the
// window's bottom edge, so two open ones lay over each other and the lower one's buttons could not be
// pressed. Here they are a stack: the sheet opened last is in front and is the only one drawn; the
// others are put away. A sheet put away stays MOUNTED (`utils/useBottomSheet` only makes it
// invisible), so it comes back with its tab and scroll position, and nothing running in it ends --
// closing the measuring options, for one, puts the measuring tool down.
//
// Sheets enter the stack only on a phone's width, so on a wider window all of this is empty and idle.
// Dependency-free, like `./reveal`, which asks it what a panel's button should do.

import type { PanelId } from "./panel";

/** One open sheet. Told apart by identity: two viewers on a page may each show the same panel. */
export interface PhoneSheet {
  /** The panel it shows, or an id of the layout's own for a sheet that is no registered panel. */
  readonly panelId: PanelId;
}

/** On the document element while a sheet is open: `app.css` keeps the 3D view's own overlays off it. */
export const PHONE_SHEET_ATTR = "data-phone-sheet";

/** Back to front. Replaced, never changed in place: it is the snapshot subscribers compare. */
let stack: readonly PhoneSheet[] = [];
/** Panels that are opening without having been asked for (`openBehindPhoneSheet`). */
const unasked = new Set<PanelId>();
const listeners = new Set<() => void>();

function setStack(next: readonly PhoneSheet[]): void {
  stack = next;
  if (typeof document !== "undefined") document.documentElement?.toggleAttribute?.(PHONE_SHEET_ATTR, next.length > 0);
  for (const l of [...listeners]) l();
}

export function subscribePhoneSheets(listener: () => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

/** The open sheets, back to front; the same array until they change. */
export function phoneSheets(): readonly PhoneSheet[] {
  return stack;
}

/** `sheet` is open now, in front of the others -- or just behind the front one when nobody asked for
 *  its panel. Returns what takes it out again when it closes. */
export function enterPhoneSheet(sheet: PhoneSheet): () => void {
  const behind = unasked.delete(sheet.panelId) && stack.length > 0;
  setStack(behind ? [...stack.slice(0, -1), sheet, stack[stack.length - 1]] : [...stack, sheet]);
  return () => setStack(stack.filter((s) => s !== sheet));
}

/** Whether `sheet` is open and another one is in front of it. */
export function isPhoneSheetAway(sheet: PhoneSheet): boolean {
  return stack.includes(sheet) && stack[stack.length - 1] !== sheet;
}

/** Whether panel `id` is open in a sheet that is put away. */
export function isPanelBehindPhoneSheet(id: PanelId): boolean {
  return stack.some((s) => s.panelId === id) && stack[stack.length - 1].panelId !== id;
}

/** Put panel `id`'s sheet in front, when it is put away; false (and nothing done) when it is not. */
export function bringPhoneSheetForward(id: PanelId): boolean {
  unasked.delete(id);
  if (!isPanelBehindPhoneSheet(id)) return false;
  setStack([...stack.filter((s) => s.panelId !== id), ...stack.filter((s) => s.panelId === id)]);
  return true;
}

/** Panel `id` is about to open by itself: with a sheet open, its own goes behind that one. */
export function openBehindPhoneSheet(id: PanelId): void {
  if (stack.length > 0) unasked.add(id);
}
