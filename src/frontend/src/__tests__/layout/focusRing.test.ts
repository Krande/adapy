// No focus ring round the 3D views: a view (a layout zone, a pane, a canvas) takes focus on a click,
// and a key pressed then (Shift for a multi-select) would make the browser draw its ring round the
// whole view -- a white frame. The app stylesheet turns it off for them.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "..", "..", "app.css"), "utf8");

test("the views draw no focus ring on focus or on a key (Shift)", () => {
  const rule = /([^{}]*)\{\s*outline:\s*none;?\s*\}/g;
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const selectors = [...plain.matchAll(rule)].flatMap((m) => m[1].split(",").map((s) => s.trim()));
  for (const s of ["[data-layout-zone]:focus", "[data-layout-zone]:focus-visible", "[data-pane]:focus-visible", "canvas:focus-visible"]) assert.ok(selectors.includes(s), s);
});
