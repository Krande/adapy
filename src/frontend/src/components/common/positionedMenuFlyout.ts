// Pure helpers behind `PositionedMenu`'s flyout submenus (`KebabMenuItem.items`): where a
// flyout places itself relative to the row that opened it, and what a hover/keydown on a row
// should do to the "which flyout is open" state. Pulled out of the component so the placement
// maths and the keyboard rules are unit-testable without a DOM -- the component itself only
// wires these into refs/state and the `fixed`-positioned portal.
//
// No three.js, no zustand, no DOM: a plain function of plain data, same spirit as
// `utils/scene/massTakeoff.ts`.

export interface Rect {
    left: number;
    right: number;
    top: number;
    bottom: number;
}

export interface Size {
    width: number;
    height: number;
}

export interface FlyoutPlacement {
    top: number;
    left: number;
}

/** Where a flyout opened from `anchor` (the row's own box) should sit: to the right of the
 *  row by default, flipped to its left when there is no room on the right; vertically aligned
 *  to the row's top, clamped into the viewport the same way the top-level menu clamps itself.
 *  `margin` keeps it off the very edge of the screen. */
export function computeFlyoutPlacement(
    anchor: Rect,
    flyout: Size,
    viewport: Size,
    margin = 8,
): FlyoutPlacement {
    let left = anchor.right;
    if (left + flyout.width > viewport.width - margin) {
        left = anchor.left - flyout.width; // no room on the right -- open to the left instead
    }
    left = Math.max(margin, Math.min(left, viewport.width - flyout.width - margin));

    let top = anchor.top;
    top = Math.max(margin, Math.min(top, viewport.height - flyout.height - margin));

    return {top, left};
}

/** A row gained the pointer: opens ITS flyout (closing whatever else was open), or -- the fix
 *  for the bug where hovering a plain row left a previous flyout open -- closes the one that
 *  was open when the row has none of its own. */
export function nextOpenKeyOnHover(itemKey: string, hasFlyout: boolean): string | null {
    return hasFlyout ? itemKey : null;
}

export type FlyoutKeyDownAction = "focus-flyout" | "return-focus" | null;

export interface FlyoutKeyDownResult {
    openKey: string | null;
    /** What the caller should do with focus once this state change has rendered:
     *  move it into the newly-opened flyout, or back to the row's own button. */
    focus: FlyoutKeyDownAction;
}

/** ArrowRight opens a row's flyout and asks for focus inside it; ArrowLeft, while that row's
 *  own flyout is open, closes it and asks for focus back on the row. Any other key is a no-op
 *  (`null` openKey change -- the caller should not call `setOpenKey` at all). */
export function nextOpenKeyOnKeyDown(args: {
    key: string;
    itemKey: string;
    hasFlyout: boolean;
    currentOpenKey: string | null;
}): FlyoutKeyDownResult | null {
    const {key, itemKey, hasFlyout, currentOpenKey} = args;
    if (hasFlyout && key === "ArrowRight") {
        return {openKey: itemKey, focus: "focus-flyout"};
    }
    if (key === "ArrowLeft" && currentOpenKey === itemKey) {
        return {openKey: null, focus: "return-focus"};
    }
    return null;
}
