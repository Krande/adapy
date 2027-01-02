// Escape for menus and small popups: it closes the topmost one and goes no further, and the focus
// returns to where the menu was opened.
//
// One listener for all of them, on the window in the capture phase, and registered when this module
// loads. Other parts of the viewer listen there too (the cell builder steps back on Escape, a
// measurement ends), and window listeners run in the order they were added: a menu that adds its own
// as it opens comes after them, and `stopPropagation` does not hold back listeners of the same
// target. Those that can be loaded first ask `menuHoldsEscape` instead.

import {useLayoutEffect, useRef, type RefObject} from "react";

interface OpenMenu {
    close: () => void;
}

const open: OpenMenu[] = [];
/** The Escape now held down closed a menu: its key repeats are the menu's as well. */
let held = false;

/** Whether an open menu will take (or has just taken) this Escape. */
export function menuHoldsEscape(): boolean {
    return open.length > 0;
}

function onKeyDown(e: KeyboardEvent): void {
    if (e.key !== "Escape") return;
    const top = open[open.length - 1];
    if (!top && !(held && e.repeat)) {
        held = false;
        return;
    }
    e.preventDefault();
    e.stopPropagation();
    e.stopImmediatePropagation?.();
    if (e.repeat && held) return;
    held = true;
    top?.close();
}

function listen(): void {
    // Adding the same listener again is a no-op, and keeps its place.
    if (typeof window !== "undefined") window.addEventListener?.("keydown", onKeyDown, true);
}
listen();

/** Hold Escape for an open menu until the returned stop is called: ``close`` runs on it. */
export function holdEscape(close: () => void): () => void {
    listen();
    const menu = {close};
    open.push(menu);
    return () => {
        const i = open.indexOf(menu);
        if (i >= 0) open.splice(i, 1);
    };
}

type Focusable = {focus?: (o?: {preventScroll?: boolean}) => void; isConnected?: boolean};

/** Focus ``opener`` again, or ``fallback`` when nothing (or only the page) had the focus. */
export function returnFocus(opener: Element | null, fallback?: Element | null): void {
    const usable = (el: Element | null | undefined) => !!el && el.isConnected !== false && el !== el.ownerDocument?.body;
    const to = usable(opener) ? opener : usable(fallback) ? fallback : null;
    (to as Focusable | null)?.focus?.({preventScroll: true});
}

/**
 * While ``isOpen``, Escape runs ``onClose`` and nothing else. The focus goes back to the element that
 * had it when the menu opened, or to ``anchor`` (the menu's button: Safari does not focus a button
 * that is clicked). Returns a function that gives the focus back without closing anything.
 */
export function useMenuEscape(
    isOpen: boolean,
    onClose: () => void,
    anchor?: {readonly current: Element | null},
): () => void {
    const close = useRef(onClose);
    close.current = onClose;
    const opener = useRef<Element | null>(null);
    const giveBack = useRef(() => returnFocus(opener.current, anchor?.current)).current;
    useLayoutEffect(() => {
        if (!isOpen) return;
        opener.current = typeof document === "undefined" ? null : document.activeElement;
        return holdEscape(() => {
            close.current();
            giveBack();
        });
    }, [isOpen, giveBack]);
    return giveBack;
}

/**
 * While the dialog `card` is mounted: the focus starts on `first`, and goes back to what had it when
 * the dialog closes. Only if it is still the dialog's (or nobody's): what the dialog ran may have
 * given it to something else. Done in the closing commit, so that a dialog opened from this one
 * already finds the focus where it belongs, and returns it there in turn.
 */
export function useDialogFocus(card: RefObject<HTMLElement | null>, first: RefObject<HTMLElement | null>): void {
    useLayoutEffect(() => {
        const opener = document.activeElement;
        const dialog = card.current;
        first.current?.focus();
        return () => {
            const now = document.activeElement;
            if (!now || now === document.body || dialog?.contains(now)) returnFocus(opener);
        };
    }, [card, first]);
}
