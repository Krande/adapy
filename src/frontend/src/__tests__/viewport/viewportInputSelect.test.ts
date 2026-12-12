// The viewport's input surface is never selectable. A double-click on it (the orbit pivot gesture) left
// a text range over the view; the next press inside that range started the browser's own drag of it
// (the gizmo's axis labels followed the pointer) and cancelled the camera drag, so orbiting stopped.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { ensureViewportInput, VIEWPORT_INPUT_ATTR } from "@/viewport/input";

/** Just enough DOM for ensureViewportInput: elements with attributes, a style and children. */
function fakeElement(): any {
    const attrs = new Map<string, string>();
    const children: any[] = [];
    return {
        style: {},
        children,
        setAttribute: (k: string, v: string) => void attrs.set(k, v),
        hasAttribute: (k: string) => attrs.has(k),
        appendChild: (c: any) => void children.push(c),
        querySelector: () => children.find((c) => c.hasAttribute(VIEWPORT_INPUT_ATTR)) ?? null,
    };
}

describe("viewport input surface", () => {
    it("is not selectable, so a double-click leaves no range for a later drag to carry", () => {
        const saved = (globalThis as any).document;
        (globalThis as any).document = { createElement: () => fakeElement() };
        try {
            const host = fakeElement();
            const el = ensureViewportInput(host) as any;
            assert.equal(el.style.userSelect, "none");
            assert.equal(el.style.webkitUserSelect, "none");
            assert.equal(el.style.touchAction, "none");
            // Made once: the same surface for the next caller (a pane, the three.js viewport).
            assert.equal(ensureViewportInput(host), el);
            assert.equal(host.children.length, 1);
        } finally {
            (globalThis as any).document = saved;
        }
    });
});
