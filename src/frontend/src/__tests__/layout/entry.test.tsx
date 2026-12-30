// The page's entry (`index.tsx`) draws the page whatever becomes of loading its first picture's parts
// early: an error there, before the first render, is logged, and the page's own boundaries take over.

import assert from "node:assert/strict";
import { register } from "node:module";
import { test } from "node:test";

register(
  "data:text/javascript," +
    encodeURIComponent(`
export async function load(url, context, next) {
  if (/\\.css$/.test(url)) return { format: "module", shortCircuit: true, source: "" };
  if (/components\\/viewer\\/CanvasWrapper\\.tsx$/.test(url))
    return { format: "module", shortCircuit: true, source: "import React from 'react'; export default function CanvasWrapper() { return React.createElement('div', {'data-canvas-stand-in': ''}); }" };
  return next(url, context);
}
`),
);

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
{
  const g = globalThis as Record<string, unknown>;
  g.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} };
  g.getComputedStyle ??= (dom.miniDocument as unknown as { defaultView: { getComputedStyle: unknown } }).defaultView.getComputedStyle;
  g.MutationObserver ??= class { observe() {} disconnect() {} takeRecords() { return []; } };
  g.IS_REACT_ACT_ENVIRONMENT = false;
  Object.defineProperty(dom.MiniElement.prototype, "children", {
    configurable: true,
    get(this: InstanceType<typeof dom.MiniElement>) {
      return this.childNodes.filter((n) => n instanceof dom.MiniElement);
    },
  });
}
const { registerUiShell } = await import("@/plugins/uiShells");

// A shell whose chrome throws as it is read, in the entry and then again as the page is drawn.
dom.setLocation("http://localhost/?ui=t-bad");
registerUiShell(
  {
    id: "t-bad",
    label: "Bad",
    chrome: {
      get header(): never {
        throw new Error("bad chrome");
      },
    },
  },
  "t",
);

for (const session of [false, true]) {
  test(`an error before the first render does not keep the page away${session ? ", in a tab with a dashboard session" : ""}`, async () => {
    if (session) sessionStorage.setItem("ada:dashboard-session:test", "abc");
    const el = dom.container();
    const doc = dom.miniDocument as unknown as { getElementById: (id: string) => unknown };
    const byId = doc.getElementById;
    doc.getElementById = (id) => (id === "root" ? el : null);
    // The storage stand-in lists no keys.
    const { keys } = Object;
    Object.keys = (o: object) => (session && o === sessionStorage ? ["ada:dashboard-session:test"] : keys(o));
    if (session) Object.defineProperty(sessionStorage, "length", { configurable: true, value: 1 });
    const { error } = console;
    const said: string[] = [];
    console.error = (...a: unknown[]) => void said.push(a.map(String).join(" "));
    try {
      await import(new URL(`../../index.tsx?session=${session}`, import.meta.url).href);
      const shown = () => el.querySelector("[data-canvas-stand-in]") !== null;
      for (let i = 0; i < 1000 && !shown(); i++) await new Promise((r) => setTimeout(r, 20));
      assert.equal(shown(), true, "core stands in for the shell that crashed");
      assert.equal(said.some((s) => s.includes("first picture") && s.includes("bad chrome")), true, "and the error is logged");
    } finally {
      console.error = error;
      Object.keys = keys;
      doc.getElementById = byId;
    }
  });
}
