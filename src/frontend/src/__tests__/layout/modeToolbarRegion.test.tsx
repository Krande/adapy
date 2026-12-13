import assert from "node:assert/strict";
import { describe, it } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { fitToolbarPrefix, ModeToolbarRegion } from "@/layout/ModeToolbarRegion";

describe("fitToolbarPrefix", () => {
  it("returns 0 for empty lists and keeps all items when they fit", () => {
    assert.equal(fitToolbarPrefix([], 400), 0);
    assert.equal(fitToolbarPrefix([100, 100, 100], 400, 12, 28), 3);
  });

  it("moves only trailing overflowing items into the popover when multiple items exist", () => {
    // 100 + 12 + 100 = 212 <= 250 - 28 - 12 = 210? No -> only 1 item fits, 2 move to popover.
    assert.equal(fitToolbarPrefix([100, 100, 100], 250, 12, 28), 1);
    // 100 + 12 + 100 = 212 <= 260 - 28 - 12 = 220 -> 2 items fit, 1 moves to popover.
    assert.equal(fitToolbarPrefix([100, 100, 100], 260, 12, 28), 2);
  });

  it("never drops below 1 visible item (preserves monolithic plugin toolbars)", () => {
    assert.equal(fitToolbarPrefix([900], 600, 14, 28), 1);
    assert.equal(fitToolbarPrefix([900, 200], 600, 14, 28), 1);
  });
});

describe("ModeToolbarRegion", () => {
  it("keeps a single-item toolbar rendered directly in the clip container", () => {
    const html = renderToStaticMarkup(
      React.createElement(ModeToolbarRegion, {
        items: [{ id: "own:0", content: React.createElement("div", { role: "toolbar", "aria-label": "Input tools" }, "Tools") }],
      }),
    );
    assert.match(html, /aria-label="Input tools"/);
    assert.doesNotMatch(html, /data-toolbar-item-id=/);
  });

  it("uses discrete item wrappers when multiple toolbars are supplied", () => {
    const html = renderToStaticMarkup(
      React.createElement(ModeToolbarRegion, {
        items: [
          { id: "core:playback", content: React.createElement("span", null, "Play") },
          { id: "core:colorBy", content: React.createElement("span", null, "Color") },
        ],
      }),
    );
    assert.match(html, /data-toolbar-item-id="core:playback"/);
    assert.match(html, /data-toolbar-item-id="core:colorBy"/);
  });

  it("keeps children rendered directly when a shell supplies a monolithic toolbar alongside core toolbars", () => {
    const html = renderToStaticMarkup(
      React.createElement(
        ModeToolbarRegion,
        null,
        React.createElement("div", { "data-mode-toolbar": "section" }, "Section"),
        React.createElement("div", { role: "toolbar", "aria-label": "Input tools" }, "Tools"),
      ),
    );
    assert.match(html, /data-mode-toolbar="section"/);
    assert.match(html, /aria-label="Input tools"/);
    assert.doesNotMatch(html, /data-toolbar-item-id=/);
  });
});
