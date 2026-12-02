// Options on core's panel bodies that let a shell use them instead of copies:
// Options' sections, Simulation without its built-in tabs.

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { OptionsBody } = await import("@/components/OptionsComponent");
const { SettingsBody } = await import("@/components/settings/SettingsPanel");
const { SimulationBody } = await import("@/components/simulation/SimulationControls");
const { AdaViewerProvider } = await import("@/state/AdaViewerContext");

const inViewer = (el: React.ReactElement) => renderToStaticMarkup(React.createElement(AdaViewerProvider, null, el));

test("Options: by default the Settings button and the shortcut keys, no settings sections", () => {
  const plain = renderToStaticMarkup(React.createElement(OptionsBody));
  assert.match(plain, />Settings</);
  assert.match(plain, /Shortcut Keys/);
  assert.ok(plain.indexOf(">Settings<") < plain.indexOf("Shortcut Keys"), "Settings above the shortcut keys");
  // The settings themselves are the Settings window's; the build line moved there too.
  assert.doesNotMatch(plain, /Scene config|Performance|3D mouse|>Controls<|Build:/);
});

test("Options: a shell picks and orders its sections; settings sections stay collapsible here", () => {
  const all = renderToStaticMarkup(
    React.createElement(OptionsBody, { sections: ["build", "scene", "theme", "performance", "spacemouse", "shortcuts"] }),
  );
  for (const t of ["Build:", "Scene config", "Theme", "Performance", "3D mouse", "Shortcut Keys"]) assert.match(all, new RegExp(t));
  assert.ok(all.indexOf("Scene config") < all.indexOf("Theme") && all.indexOf("Theme") < all.indexOf("Performance"));
  const some = renderToStaticMarkup(React.createElement(OptionsBody, { sections: ["performance", "theme"] }));
  assert.doesNotMatch(some, /Scene config|3D mouse|Shortcut Keys|Build:/);
  assert.ok(some.indexOf("Performance") < some.indexOf("Theme"), "in the order given");
  const hidden = renderToStaticMarkup(
    React.createElement(OptionsBody, { sections: ["build", "theme", "shortcuts"], hiddenSections: ["build", "shortcuts"] }),
  );
  assert.doesNotMatch(hidden, /Build:|Shortcut Keys/);
  assert.match(hidden, /Theme/);
});

test("Options, flat: a settings section drawn open, without the header to click (a shell's one-page-per-section Settings)", () => {
  const flat = renderToStaticMarkup(React.createElement(OptionsBody, { sections: ["scene"], flat: true }));
  assert.match(flat, /data-settings-section="scene"/);
  assert.doesNotMatch(flat, /Scene config/, "no collapsible header");
  assert.match(flat, /<input/, "its controls are there at once");
  const folded = renderToStaticMarkup(React.createElement(OptionsBody, { sections: ["scene"] }));
  assert.match(folded, /Scene config/);
  assert.doesNotMatch(folded, /data-settings-section/);
});

test("a shell's own Settings window: core's open-a-setting commands open it on the setting's page", async () => {
  const { setSettingsHost } = await import("@/components/settings/settingsTab");
  const { openOption } = await import("@/layout/optionCommands");
  const asked: (string | null)[] = [];
  const undo = setSettingsHost((tab) => void asked.push(tab));
  const doc = document as unknown as { querySelector?: unknown };
  const had = doc.querySelector;
  doc.querySelector = () => null;
  try {
    openOption("camera-drag", "Camera controls");
    openOption("point-size", "Display");
    assert.deepEqual(asked, ["camera", "scene"]);
    await new Promise((r) => setTimeout(r, 80)); // the focus step finds nothing, quietly
  } finally {
    undo();
    doc.querySelector = had;
  }
});

test("Settings: one tab per available section, in the classic order, the first open, the build line below", () => {
  const html = renderToStaticMarkup(React.createElement(SettingsBody));
  const tabs = [...html.matchAll(/role="tab"[^>]*>([^<]+)</g)].map((m) => m[1]);
  // The REST-only sections (Session restore, Conversion engine) are left out outside REST mode; the
  // desktop viewer offers External controls (a local script driving it through its websocket server).
  assert.deepEqual(tabs, [
    "Scene config",
    "Appearance",
    "Theme",
    "Performance",
    "Calculations",
    "Controls",
    "Settings profiles",
    "3D mouse",
    "Grid &amp; snapping",
    "External controls",
  ]);
  assert.match(html, /aria-selected="true"[^>]*>Scene config</);
  assert.match(html, /role="tabpanel" aria-label="Scene config"/);
  assert.match(html, /Build:/);
  const camera = renderToStaticMarkup(React.createElement(SettingsBody, { initialTab: "camera" }));
  assert.match(camera, /aria-selected="true"[^>]*>Controls</);
});

test("Controls keeps only the controls-and-shortcuts profile; the settings profile is its own page", () => {
  const controls = renderToStaticMarkup(React.createElement(SettingsBody, { initialTab: "camera" }));
  assert.match(controls, /data-controls-profile=""/);
  assert.doesNotMatch(controls, /data-settings-profile=""/, "moved out to its own Settings page");

  const profiles = renderToStaticMarkup(React.createElement(SettingsBody, { initialTab: "settings-profiles" }));
  assert.match(profiles, /aria-selected="true"[^>]*>Settings profiles</);
  assert.match(profiles, /data-settings-profile=""/);
  assert.doesNotMatch(profiles, /data-controls-profile=""/);
});

test("a command that opens a setting has a Settings tab, and its control is on that tab", async () => {
  const { optionDescriptors, SETTINGS_TAB_OF_GROUP } = await import("@/layout/optionCommands");
  const { showSettingsTab, settingsTab } = await import("@/components/settings/settingsTab");
  const pages = new Map<string, string>();
  for (const d of optionDescriptors()) {
    if (d.kind !== "open") continue;
    const tab = SETTINGS_TAB_OF_GROUP[d.group];
    assert.ok(tab, `${d.id}: the group "${d.group}" has no Settings tab`);
    if (!pages.has(tab)) pages.set(tab, inViewer(React.createElement(SettingsBody, { initialTab: tab })));
    if (tab === "spacemouse") continue; // its sliders are drawn only with a 3D mouse enabled, which needs a browser
    assert.ok(pages.get(tab)!.includes(`data-option="${d.focus}"`), `${d.id}: no data-option="${d.focus}" on the ${tab} tab`);
  }
  // The window opens on the tab last asked for.
  showSettingsTab("appearance");
  assert.equal(settingsTab(), "appearance");
  assert.match(inViewer(React.createElement(SettingsBody)), /aria-selected="true"[^>]*>Appearance</);
});

test("Simulation without its built-in tabs: plugin tabs only, and a line when there are none", () => {
  const plain = inViewer(React.createElement(SimulationBody));
  assert.match(plain, /No results loaded/);
  const bare = inViewer(React.createElement(SimulationBody, { builtinTabs: false }));
  assert.match(bare, /No simulation tools for this model/);
  assert.doesNotMatch(bare, /No results loaded|role="tablist"/);
});
