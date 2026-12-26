import React, {useLayoutEffect, useRef, useSyncExternalStore} from "react";
import {CORE_PANEL_IDS} from "@/layout/corePanelIds";
import {coreShortcutKeys, shortcutBindingsVersion, subscribeShortcutBindings} from "@/layout/shortcuts";
import {TOOLBAR_BUTTON_ATTR} from "@/layout/presets/toolbarButtonMenu";
import {PANEL_TOGGLE_ATTR} from "@/layout/zoneKeys";
import {useGalleryStore} from "@/state/galleryStore";

const NAME = "End the walk";

const shown = (el: HTMLElement | null): el is HTMLElement =>
    !!el && el.isConnected && el !== document.body && el.getClientRects().length > 0;

/** Move the focus off the bar before it goes: to what started the walk, else the Storage button,
 *  else the 3D view. (On a phone the Walk button left the page with the storage panel.) */
function focusAfterWalk(opener: HTMLElement | null): void {
    const id = CORE_PANEL_IDS.storage;
    const storage = [TOOLBAR_BUTTON_ATTR, PANEL_TOGGLE_ATTR].map((a) => document.querySelector<HTMLElement>(`[${a}="${id}"]`));
    for (const el of [opener, ...storage]) {
        if (!shown(el)) continue;
        el.focus();
        if (document.activeElement === el) return;
    }
    const view = document.getElementById("canvasParent");
    if (!view) return;
    // Focusable from here only, not a stop of the Tab key.
    if (!view.hasAttribute("tabindex")) view.setAttribute("tabindex", "-1");
    view.style.outline = "none";
    view.focus({preventScroll: true});
}

/** The gallery bar's close button: turns the gallery off, as its shortcut and its option do. */
const EndWalkButton: React.FC<{className?: string}> = ({className = ""}) => {
    useSyncExternalStore(subscribeShortcutBindings, shortcutBindingsVersion, shortcutBindingsVersion);
    const keys = coreShortcutKeys("core:toggle-gallery");
    // The bar appears as the walk starts: what has the focus then is what started it.
    const opener = useRef<HTMLElement | null>(null);
    useLayoutEffect(() => {
        opener.current = document.activeElement as HTMLElement | null;
    }, []);
    return (
        <button
            type="button"
            aria-label={NAME}
            title={keys ? `${NAME} (${keys})` : NAME}
            onClick={(e) => {
                // No click count: pressed by keyboard (or a screen reader).
                if (e.detail === 0) focusAfterWalk(opener.current);
                useGalleryStore.getState().setEnabled(false);
            }}
            className={`flex shrink-0 items-center justify-center rounded-sm text-base leading-none text-gray-300 hover:bg-gray-700 hover:text-white ${className}`}
        >
            ×
        </button>
    );
};

export default EndWalkButton;
