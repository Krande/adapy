// Hiding the partition panel: the "\" key (not while typing, not with modifiers: no clash with I or
// Shift+H), the viewer's choice kept in localStorage (wrapped: a refused store reads as no choice),
// and no harm where the panel is not docked.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

const cells = new Map<string, string>();
(globalThis as Record<string, unknown>).localStorage ??= {
  getItem: (k: string) => cells.get(k) ?? null,
  setItem: (k: string, v: string) => void cells.set(k, v),
  removeItem: (k: string) => void cells.delete(k),
};

const { isSideToggleKey, isStrip, savedSideHidden, setSideHidden, SIDE_HIDDEN_KEY, SIDE_STRIP_PX, withFixed } = await import("@/components/partition/sidePanel");

const key = (over: Record<string, unknown>) => ({ key: "\\", ctrlKey: false, metaKey: false, altKey: false, target: { tagName: "CANVAS" }, ...over }) as unknown as KeyboardEvent;

describe("the partition panel toggle", () => {
  it('is "\\" alone, never while typing, and not I or Shift+H', () => {
    assert.ok(isSideToggleKey(key({})));
    assert.ok(!isSideToggleKey(key({ ctrlKey: true })));
    assert.ok(!isSideToggleKey(key({ target: { tagName: "INPUT" } })));
    assert.ok(!isSideToggleKey(key({ target: { tagName: "DIV", isContentEditable: true } })));
    assert.ok(!isSideToggleKey(key({ key: "i" })));
    assert.ok(!isSideToggleKey(key({ key: "H" })));
  });

  it("keeps the viewer's choice, and reads a refused store as none", () => {
    const ls = globalThis.localStorage as unknown as { setItem: (k: string, v: string) => void; getItem: (k: string) => string | null };
    ls.setItem(SIDE_HIDDEN_KEY, "1");
    assert.equal(savedSideHidden(), true);
    ls.setItem(SIDE_HIDDEN_KEY, "0");
    assert.equal(savedSideHidden(), false);
    const get = ls.getItem;
    ls.getItem = () => {
      throw new Error("blocked");
    };
    try {
      assert.equal(savedSideHidden(), null);
    } finally {
      ls.getItem = get;
    }
  });

  it("narrows the panel's own column to the strip (kept mounted: not collapsed), the rest untouched", () => {
    const grid = {
      kind: "split",
      id: "s",
      dir: "row",
      sizes: [0.2, 0.8],
      children: [
        { kind: "group", id: "left", panels: ["core:partition"], active: "core:partition", fixed: { px: 360, min: 260, max: 640 } },
        { kind: "viewport", id: "v" },
      ],
    } as never;
    const narrow = withFixed(grid, "left", { px: SIDE_STRIP_PX, min: SIDE_STRIP_PX, max: 640 }) as unknown as { children: { fixed?: { px: number }; collapsed?: boolean }[] };
    assert.equal(narrow.children[0].fixed?.px, SIDE_STRIP_PX);
    assert.equal(narrow.children[0].collapsed, undefined);
    assert.ok(isStrip({ px: SIDE_STRIP_PX }));
    assert.ok(!isStrip({ px: 360 }));
    assert.deepEqual(narrow.children[1], { kind: "viewport", id: "v" });
  });

  it("does nothing (and says so) where the panel is not in a dock", () => {
    assert.equal(setSideHidden(true), false);
  });
});
