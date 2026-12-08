import assert from "node:assert/strict";
import {test} from "node:test";

import {
    computeFlyoutPlacement,
    nextOpenKeyOnHover,
    nextOpenKeyOnKeyDown,
} from "@/components/common/positionedMenuFlyout";

// PositionedMenu's flyout submenus are portaled to document.body with a fixed position (so the
// root menu's own scrolling list can never clip them -- the bug this module fixes). These are
// the pure maths/state-transition pieces behind that portal: where it places itself, and what a
// hover or a keydown on a row should do to "which flyout is open". No DOM needed.

const VIEWPORT = {width: 1280, height: 800};

test("computeFlyoutPlacement opens to the right of the row by default", () => {
    const anchor = {left: 100, right: 280, top: 50, bottom: 80};
    const p = computeFlyoutPlacement(anchor, {width: 180, height: 160}, VIEWPORT);
    assert.equal(p.left, 280);
    assert.equal(p.top, 50);
});

test("computeFlyoutPlacement flips to the left when there is no room on the right", () => {
    // The row sits near the right edge: a 180px-wide flyout opening at its right (1150) would
    // run off a 1280px-wide viewport.
    const anchor = {left: 970, right: 1150, top: 50, bottom: 80};
    const p = computeFlyoutPlacement(anchor, {width: 180, height: 160}, VIEWPORT);
    assert.equal(p.left, 970 - 180);
});

test("computeFlyoutPlacement clamps both axes into the viewport, never off-screen", () => {
    // A row at the very bottom-right corner: neither the default right-open nor a naive top
    // would fit.
    const anchor = {left: 1270, right: 1280, top: 790, bottom: 800};
    const p = computeFlyoutPlacement(anchor, {width: 180, height: 160}, VIEWPORT, 8);
    assert.ok(p.left >= 8 && p.left + 180 <= VIEWPORT.width - 8 + 0.001);
    assert.ok(p.top >= 8 && p.top + 160 <= VIEWPORT.height - 8 + 0.001);
});

test("nextOpenKeyOnHover opens a row's own flyout", () => {
    assert.equal(nextOpenKeyOnHover("extrude", true), "extrude");
});

test("nextOpenKeyOnHover closes whatever was open when hovering a plain row (no flyout of its own)", () => {
    // The bug this guards: hovering a leaf row used to leave a previously-opened sibling's
    // flyout open, since the old code only ever SET openKey, never cleared it.
    assert.equal(nextOpenKeyOnHover("rename", false), null);
});

test("nextOpenKeyOnKeyDown: ArrowRight on a row with a flyout opens it and asks for focus inside", () => {
    const r = nextOpenKeyOnKeyDown({key: "ArrowRight", itemKey: "extrude", hasFlyout: true, currentOpenKey: null});
    assert.deepEqual(r, {openKey: "extrude", focus: "focus-flyout"});
});

test("nextOpenKeyOnKeyDown: ArrowRight on a plain row (no flyout) does nothing", () => {
    assert.equal(nextOpenKeyOnKeyDown({key: "ArrowRight", itemKey: "rename", hasFlyout: false, currentOpenKey: null}), null);
});

test("nextOpenKeyOnKeyDown: ArrowLeft closes THIS row's own open flyout and returns focus to the row", () => {
    const r = nextOpenKeyOnKeyDown({key: "ArrowLeft", itemKey: "extrude", hasFlyout: true, currentOpenKey: "extrude"});
    assert.deepEqual(r, {openKey: null, focus: "return-focus"});
});

test("nextOpenKeyOnKeyDown: ArrowLeft is a no-op for a row whose own flyout is not the open one", () => {
    assert.equal(
        nextOpenKeyOnKeyDown({key: "ArrowLeft", itemKey: "extrude", hasFlyout: true, currentOpenKey: "other"}),
        null,
    );
});

test("nextOpenKeyOnKeyDown: an unrelated key is always a no-op", () => {
    assert.equal(nextOpenKeyOnKeyDown({key: "Enter", itemKey: "extrude", hasFlyout: true, currentOpenKey: null}), null);
});
