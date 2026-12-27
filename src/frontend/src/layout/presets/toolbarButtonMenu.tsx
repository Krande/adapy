// The classic top bar's right-click menu: hide the button under the pointer, or put back one that was
// hidden. The same setting as Settings > Theme > "Top bar buttons" (state/toolbarButtonsStore): hiding a
// button only takes it out of the row; its panel, shortcut and Ctrl+K command stay.
import React from "react";

import {PositionedMenu, type KebabMenuItem} from "@/components/common/PositionedMenu";
import {inTopBar} from "@/components/options/ToolbarButtonsOptions";
import {listToolbarPanels} from "@/layout/registry";
import {
    canHideToolbarButton,
    isToolbarButtonShown,
    toolbarButtonChoices,
    useToolbarButtonsStore,
    type ToolbarButtonChoice,
} from "@/state/toolbarButtonsStore";

/** On a top-bar button (core's and plugins' alike): the panel id it toggles. */
export const TOOLBAR_BUTTON_ATTR = "data-toolbar-button";

/** The panel id of the top-bar button `target` is in, if it is in one. */
export function toolbarButtonAt(target: EventTarget | null): string | null {
    const el = (target as Element | null)?.closest?.(`[${TOOLBAR_BUTTON_ATTR}]`);
    return el?.getAttribute(TOOLBAR_BUTTON_ATTR) ?? null;
}

/**
 * The menu's rows for a right-click on `panelId`'s button (null: on the bar between buttons):
 * "Hide" for that button, "Add button" with the hidden ones to put back, and "Show all buttons".
 */
export function toolbarMenuItems(
    panelId: string | null,
    choices: readonly ToolbarButtonChoice[],
    hidden: readonly string[],
    act: {setShown(panelId: string, shown: boolean): void; showAll(): void},
): KebabMenuItem[] {
    const items: KebabMenuItem[] = [];
    if (panelId) {
        const label = choices.find((c) => c.id === panelId)?.label;
        const pinned = !canHideToolbarButton(panelId);
        items.push({
            key: "hide",
            label: label ? `Hide "${label}"` : "Hide",
            onClick: () => act.setShown(panelId, false),
            disabled: pinned,
            title: pinned ? "This button is the way to Settings: it always shows." : undefined,
        });
    }
    const off = choices.filter((c) => !isToolbarButtonShown(hidden, c.id));
    items.push({
        key: "add",
        label: "Add button",
        onClick: () => {},
        disabled: off.length === 0,
        title: off.length === 0 ? "Every button is in the top bar." : undefined,
        separatorBefore: !!panelId,
        items: off.map((c) => ({key: `add:${c.id}`, label: c.label, title: c.hint, onClick: () => act.setShown(c.id, true)})),
    });
    if (off.length > 1) items.push({key: "all", label: "Show all buttons", onClick: act.showAll});
    return items;
}

export function ToolbarButtonMenu({at, close}: {at: {x: number; y: number; panelId: string | null; owner?: HTMLElement}; close(): void}) {
    const hidden = useToolbarButtonsStore((s) => s.hidden);
    const panels = listToolbarPanels();
    const byId = new Map(panels.map((p) => [p.id, p]));
    const choices = toolbarButtonChoices(panels, (id) => inTopBar(byId.get(id)!));
    const store = useToolbarButtonsStore.getState();
    const items = toolbarMenuItems(at.panelId, choices, hidden, {
        setShown: (id, shown) => {
            store.setButtonShown(id, shown);
            close();
        },
        showAll: () => {
            store.showAll();
            close();
        },
    });
    return <PositionedMenu items={items} anchor={{kind: "point", x: at.x, y: at.y}} onClose={close} owner={at.owner} />;
}
