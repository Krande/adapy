// Portal-anchored popup menu — the positioning/dismiss core shared by
// the per-row kebab menu (anchored to its button rect) and the storage
// panel's right-click context menu (anchored to the cursor point).
//
// Why a portal instead of inline rendering: the menu has to clear
// the row's overflow:hidden / z-index so it can spill out of
// scrollable lists without being clipped. document.body is the only
// stacking context that always works.
//
// Click-outside dismiss runs via a mousedown listener on document.
// Rect anchors re-place on resize/scroll so the menu tracks the button
// position without re-opening; point anchors instead close on scroll —
// there's no element to track, and a context menu drifting away from
// the row it was opened on reads as a bug. A scroll of the menu's own
// list (a long menu capped at 80vh) is not the anchor moving; both
// anchor kinds ignore it.

import React, {useCallback, useLayoutEffect, useRef, useState} from "react";
import {createPortal} from "react-dom";

import {watchMenuOwner} from "./menuOwner";
import {computeFlyoutPlacement, nextOpenKeyOnHover, nextOpenKeyOnKeyDown} from "./positionedMenuFlyout";
import {useMenuEscape} from "./menuEscape";

export interface KebabMenuItem {
    /** Stable React key + identity. Disabled / hidden state is per
     *  item, not folded into the key. */
    key: string;
    label: string;
    /** Optional leading icon — a rendered SVG element, not a
     *  component. Pass ``<KebabIcon class="h-3.5 w-3.5"/>`` etc.
     *  Keeps the menu icon-shape decoupled from the icon-library
     *  choice (adapy uses inline SVGs; shelf uses lucide-react). */
    icon?: React.ReactNode;
    /** A row that only opens `items` (see below) still needs one — a no-op — since
     *  existing callers assume every item has a real `onClick`; `MenuRows` never
     *  calls it for such a row (click/Enter there toggles the flyout instead). */
    onClick: () => void;
    disabled?: boolean;
    /** Renders the label in red. Use sparingly — Delete-like actions
     *  only, so the destructive colour stays meaningful. */
    destructive?: boolean;
    /** When true, draws a horizontal divider above this item. Mirrors
     *  shelf's pattern where the destructive section is visually
     *  separated from the rest. */
    separatorBefore?: boolean;
    /** Optional tooltip on the menu item itself — useful for
     *  surfacing why an action is disabled. */
    title?: string;
    /** Optional keyboard-equivalent hint, right-aligned in muted text (e.g. ``"E"``,
     *  ``"Shift+D"``) — for an item that mirrors a key the same scene already binds, so a user
     *  who knows the key learns it, and one who doesn't still has the menu. */
    shortcut?: string;
    /** A flyout of further items, opening to the right of this row -- the same mechanism
     *  `layout/CommandPalette.tsx`'s `MenuList` uses for the View menu's "All panels" section
     *  (hover, or ArrowRight, opens it; one open at a time per level). It is portaled to
     *  `document.body` with its own fixed position, the same as the top-level menu, so it is
     *  never clipped by this (or an ancestor) menu's own scrolling list. A row with `items`
     *  runs nothing of its own on click — clicking it just opens/closes the flyout, which
     *  also covers touch (no hover). */
    items?: readonly KebabMenuItem[];
}

export type MenuAnchor =
    | {kind: "rect"; getRect: () => DOMRect | undefined}
    | {kind: "point"; x: number; y: number};

interface PositionedMenuProps {
    items: KebabMenuItem[];
    anchor: MenuAnchor;
    onClose: () => void;
    /** Optional non-interactive heading rendered at the top of the menu,
     *  above the items (e.g. the row's full storage path). */
    header?: React.ReactNode;
    /** Elements whose clicks should NOT dismiss the menu (e.g. the
     *  kebab button that toggles it — toggling handles its own close). */
    ignoreOutsideRef?: React.RefObject<HTMLElement | null>;
    /** The panel (or view) the menu was opened from: the menu closes when that element leaves the
     *  page or is hidden. Without one, a menu under a button follows the button. */
    owner?: HTMLElement | null;
}

export const PositionedMenu: React.FC<PositionedMenuProps> = ({
    items,
    anchor,
    onClose,
    header,
    ignoreOutsideRef,
    owner,
}) => {
    const menuRef = useRef<HTMLDivElement>(null);
    const [style, setStyle] = useState<React.CSSProperties>(() =>
        anchor.kind === "point"
            ? {top: anchor.y, left: anchor.x, visibility: "hidden"}
            : {visibility: "hidden"},
    );

    // Every open flyout, at any depth, registers its own portaled node here: each is a
    // separate `createPortal` to `document.body`, not a DOM descendant of `menuRef`, so
    // "is this click/scroll inside the menu" has to check this set too, not just `menuRef`.
    const flyoutNodesRef = useRef<Set<HTMLElement>>(new Set());
    const registerFlyoutNode = useCallback((node: HTMLElement) => {
        flyoutNodesRef.current.add(node);
        return () => {
            flyoutNodesRef.current.delete(node);
        };
    }, []);
    const isInsideMenu = useCallback((target: Node): boolean => {
        if (menuRef.current?.contains(target)) return true;
        for (const node of flyoutNodesRef.current) if (node.contains(target)) return true;
        return false;
    }, []);

    // Esc closes the menu and nothing else: not the selection, the tree or dialog the menu was
    // opened from, or a step of the builder.
    const giveFocusBack = useMenuEscape(true, onClose, ignoreOutsideRef);

    useLayoutEffect(() => {
        const place = () => {
            if (anchor.kind === "rect") {
                const rect = anchor.getRect();
                if (!rect) return;
                const menu = menuRef.current;
                const w = menu?.offsetWidth ?? 180;
                const h = menu?.offsetHeight ?? 160;
                // Right-align the menu to the button (opens leftward) by default, but clamp the left
                // edge into the viewport so a button near the left edge — e.g. the Properties kebab in
                // the left-anchored info box — doesn't spill off-screen. Same for the right edge.
                let left = rect.right - w;
                left = Math.max(8, Math.min(left, window.innerWidth - w - 8));
                // Below the button unless there's no room, then flip above.
                let top = rect.bottom + 4;
                if (top + h > window.innerHeight - 8)
                    top = Math.max(8, rect.top - h - 4);
                setStyle({top, left});
                return;
            }
            // Point anchor: clamp to the viewport so a right-click near
            // the bottom/right edge flips the menu inward instead of
            // spilling off-screen.
            const menu = menuRef.current;
            const w = menu?.offsetWidth ?? 200;
            const h = menu?.offsetHeight ?? 160;
            const left = Math.min(anchor.x, window.innerWidth - w - 8);
            const top = Math.min(anchor.y, window.innerHeight - h - 8);
            setStyle({top: Math.max(8, top), left: Math.max(8, left)});
        };
        place();
        const onClickOutside = (e: Event) => {
            const target = e.target as Node | null;
            if (!target) return;
            if (isInsideMenu(target)) return;
            if (ignoreOutsideRef?.current?.contains(target)) return;
            onClose();
        };
        // A scroll INSIDE the menu is the menu's own max-h scrollport (a long row menu past
        // 80vh) or an open flyout's (portaled separately -- see `isInsideMenu`): reaching a
        // deep item that way must neither close a point menu nor re-place a rect one. Only a
        // scroll of the page or of the list behind it means the anchor moved.
        const onScroll = (e: Event) => {
            const target = e.target;
            if (target instanceof Node && isInsideMenu(target)) return;
            if (anchor.kind === "rect") place();
            else onClose();
        };
        // A menu under a button belongs to that button: it goes when the button does.
        const stopOwnerWatch = watchMenuOwner(owner ?? ignoreOutsideRef?.current, onClose);
        // mousedown not click so the menu dismisses before any
        // background click handler (e.g. the row's onClick) fires.
        document.addEventListener("mousedown", onClickOutside);
        // touchstart on iOS — Safari doesn't fire mousedown for taps
        // outside the document hierarchy on portaled content.
        document.addEventListener("touchstart", onClickOutside);
        window.addEventListener("resize", place);
        // capture:true so rect menus re-place (and point menus close)
        // when a scrollable ancestor scrolls, not only the window.
        window.addEventListener("scroll", onScroll, true);
        return () => {
            stopOwnerWatch();
            document.removeEventListener("mousedown", onClickOutside);
            document.removeEventListener("touchstart", onClickOutside);
            window.removeEventListener("resize", place);
            window.removeEventListener("scroll", onScroll, true);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [anchor.kind, anchor.kind === "point" ? anchor.x : 0, anchor.kind === "point" ? anchor.y : 0]);

    const run = (fn: () => void) => (e: React.MouseEvent) => {
        e.stopPropagation();
        // The item leaves the page with the menu: without this the focus would be on nothing, and
        // a dialog the action opens would have nowhere to return it to.
        const inside = document.activeElement;
        if (inside && isInsideMenu(inside)) giveFocusBack();
        onClose();
        fn();
    };

    return createPortal(
        <div
            ref={menuRef}
            role="menu"
            // z-[70]: body-portaled, so it must clear the floating admin
            // panel host (fixed z-[60]) — the corpus tab's kebab/context
            // menus open from inside it.
            // max-h + scroll so a long menu (e.g. the template list) doesn't
            // overflow a short/mobile viewport; overscroll-contain keeps the
            // page behind from scrolling when the menu list hits its ends.
            className="fixed z-[70] min-w-[180px] max-h-[80vh] overflow-y-auto overscroll-contain rounded-sm border border-gray-700 bg-gray-800 shadow-lg text-gray-100"
            style={style}
            onClick={(e) => e.stopPropagation()}
            onContextMenu={(e) => e.preventDefault()}
        >
            {header && (
                <div className="px-3 py-1.5 text-[11px] text-gray-400 border-b border-gray-700 break-all">
                    {header}
                </div>
            )}
            <MenuRows items={items} run={run} registerFlyoutNode={registerFlyoutNode}/>
        </div>,
        document.body,
    );
};

/** Registers (and, on cleanup, unregisters) a portaled flyout node with the root menu's
 *  containment check -- see `PositionedMenu`'s `flyoutNodesRef`/`isInsideMenu`. */
type RegisterFlyoutNode = (node: HTMLElement) => () => void;

/**
 * One level of a menu's rows — the top-level list, or the contents of a flyout
 * opened from one of its items. Pulled out of `PositionedMenu` so a row with
 * `items` can recurse into another `MenuRows` for its own flyout, each level
 * tracking which of ITS OWN rows (if any) has its flyout open, same as
 * `layout/CommandPalette.tsx`'s `MenuList` does for the View menu.
 */
function MenuRows({
    items,
    run,
    registerFlyoutNode,
}: {
    items: readonly KebabMenuItem[];
    run: (fn: () => void) => (e: React.MouseEvent) => void;
    registerFlyoutNode: RegisterFlyoutNode;
}) {
    const [openKey, setOpenKey] = useState<string | null>(null);
    // Set right before `setOpenKey` so the NEXT render's `FlyoutPortal` knows whether this open
    // came from the keyboard (Right arrow, which should move focus into it) or a hover/click
    // (which should not steal focus off whatever the pointer or an unrelated keypress left it
    // on). A ref, not state: it is read once by the flyout that is about to mount, never a
    // reason to re-render on its own.
    const openedViaKeyboardRef = useRef(false);
    const rowRefs = useRef<Record<string, HTMLButtonElement | null>>({});

    return (
        <>
            {items.map((item) => {
                const hasFlyout = !!item.items?.length;
                const isOpen = hasFlyout && openKey === item.key;
                return (
                    <React.Fragment key={item.key}>
                        {item.separatorBefore && (
                            <div className="my-1 border-t border-gray-700"/>
                        )}
                        <div
                            className="relative"
                            onPointerEnter={() => {
                                openedViaKeyboardRef.current = false;
                                setOpenKey(nextOpenKeyOnHover(item.key, hasFlyout));
                            }}
                        >
                            <button
                                ref={(el) => {
                                    rowRefs.current[item.key] = el;
                                }}
                                type="button"
                                role="menuitem"
                                aria-haspopup={hasFlyout ? "menu" : undefined}
                                aria-expanded={hasFlyout ? isOpen : undefined}
                                disabled={item.disabled}
                                onClick={
                                    hasFlyout
                                        ? (e) => {
                                              // No hover on touch: a tap toggles the flyout instead
                                              // of running nothing and dismissing the whole menu.
                                              e.stopPropagation();
                                              openedViaKeyboardRef.current = false;
                                              setOpenKey(openKey === item.key ? null : item.key);
                                          }
                                        : run(item.onClick)
                                }
                                onKeyDown={(e) => {
                                    const result = nextOpenKeyOnKeyDown({
                                        key: e.key,
                                        itemKey: item.key,
                                        hasFlyout,
                                        currentOpenKey: openKey,
                                    });
                                    if (!result) return;
                                    e.preventDefault();
                                    openedViaKeyboardRef.current = result.focus === "focus-flyout";
                                    setOpenKey(result.openKey);
                                    if (result.focus === "return-focus") rowRefs.current[item.key]?.focus();
                                }}
                                title={item.title}
                                className={
                                    "flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs " +
                                    "hover:bg-gray-700 disabled:opacity-40 disabled:hover:bg-transparent " +
                                    (item.destructive ? "text-red-400 hover:text-red-300 " : "") +
                                    (isOpen ? "bg-gray-700 " : "")
                                }
                            >
                                {item.icon && (
                                    <span className="inline-flex h-3.5 w-3.5 items-center justify-center shrink-0">
                                        {item.icon}
                                    </span>
                                )}
                                <span className="flex-1 truncate">{item.label}</span>
                                {item.shortcut && (
                                    <kbd className="shrink-0 text-[10px] text-gray-500">{item.shortcut}</kbd>
                                )}
                                {hasFlyout && <span aria-hidden="true" className="shrink-0 text-gray-400">›</span>}
                            </button>
                            {isOpen && (
                                <FlyoutPortal
                                    getAnchorRect={() => rowRefs.current[item.key]?.getBoundingClientRect()}
                                    label={item.label}
                                    autoFocus={openedViaKeyboardRef.current}
                                    registerFlyoutNode={registerFlyoutNode}
                                >
                                    <MenuRows items={item.items!} run={run} registerFlyoutNode={registerFlyoutNode}/>
                                </FlyoutPortal>
                            )}
                        </div>
                    </React.Fragment>
                );
            })}
        </>
    );
}

/**
 * A flyout's own portaled window: `document.body`, `position: fixed`, placed off the row that
 * opened it (`computeFlyoutPlacement`) and kept there across a resize or a scroll of whatever
 * scrolled it out from under its anchor -- the top-level menu's own scrolling list, an ancestor
 * page, or (nested two levels deep) another flyout. Being its own portal, rather than a plain
 * `absolute left-full` child the way this used to render, means NO ancestor's `overflow-y-auto`
 * (the root menu's own scrolling list included) can clip it.
 */
function FlyoutPortal({
    getAnchorRect,
    label,
    autoFocus,
    registerFlyoutNode,
    children,
}: {
    getAnchorRect: () => DOMRect | undefined;
    label: string;
    autoFocus: boolean;
    registerFlyoutNode: RegisterFlyoutNode;
    children: React.ReactNode;
}) {
    const ref = useRef<HTMLDivElement>(null);
    const [style, setStyle] = useState<React.CSSProperties>({visibility: "hidden"});

    useLayoutEffect(() => {
        const place = () => {
            const anchor = getAnchorRect();
            const node = ref.current;
            if (!anchor || !node) return;
            setStyle(
                computeFlyoutPlacement(
                    anchor,
                    {width: node.offsetWidth || 180, height: node.offsetHeight || 160},
                    {width: window.innerWidth, height: window.innerHeight},
                ),
            );
        };
        place();
        window.addEventListener("resize", place);
        // capture:true so a scroll of ANY scrollable ancestor re-places this flyout, not only
        // the window -- the same reason the root menu's own rect-anchor placement listens this
        // way.
        window.addEventListener("scroll", place, true);
        return () => {
            window.removeEventListener("resize", place);
            window.removeEventListener("scroll", place, true);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    useLayoutEffect(() => {
        const node = ref.current;
        if (!node) return;
        return registerFlyoutNode(node);
    }, [registerFlyoutNode]);

    useLayoutEffect(() => {
        if (autoFocus) ref.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus();
        // Only on mount -- a later re-place/re-register must never steal focus back.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    return createPortal(
        <div
            ref={ref}
            role="menu"
            aria-label={label}
            // z-[71]: one above the root menu's own z-[70], so a flyout always draws over it
            // (and over any sibling flyout still closing).
            className="fixed z-[71] min-w-[180px] max-h-[80vh] overflow-y-auto overscroll-contain rounded-sm border border-gray-700 bg-gray-800 shadow-lg text-gray-100"
            style={style}
            onClick={(e) => e.stopPropagation()}
            onContextMenu={(e) => e.preventDefault()}
        >
            {children}
        </div>,
        document.body,
    );
}

// A duck-typed capability flag on the component itself -- a plain runtime property read, never
// a static import binding (which would throw at module-eval time on a core whose copy of this
// file predates it). This component sits off the viewer-core facade
// (docs/VIEWER_CORE_GAPS.md: "PositionedMenu is not on the facade"), so an out-of-tree reach
// through `core/components/positionedMenu.ts`'s GAP shim has no API version to check instead --
// it duck-types this the same way it already duck-types a builder method's presence
// (`typeof s.extendCellFromFace === "function"`). True once `KebabMenuItem.items` (a flyout,
// opening to the right of the row it belongs to) is understood by this renderer.
(PositionedMenu as unknown as {hasFlyouts?: boolean}).hasFlyouts = true;

export default PositionedMenu;
