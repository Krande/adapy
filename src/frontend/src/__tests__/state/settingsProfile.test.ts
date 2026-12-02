// A settings profile bundles features' own settings -- today just the cell builder's grid step
// and snap distance -- under one name, kept in the browser (localStorage, one versioned
// document), with named profiles, export/import, and a Default that reproduces today's hard
// defaults. The camera mapping and the shortcut keys are a separate mechanism
// (state/controlsProfileStore.ts, its own controls and shortcuts profile): this store never
// registers a section for them, and never applies anything at module load.

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const {
  DEFAULT_SETTINGS_PROFILE_ID, applySections, captureSections, defaultSections, importSettingsProfiles,
  exportSettingsProfiles, registerSettingsSection, registeredSettingsSectionIds, sanitizeSettingsProfile,
} = await import("@/utils/settings/settingsProfile");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
// Importing the store is what registers the built-in "grid" section (same as importing
// controlsProfileStore.ts wires its subscriptions): pull it in before relying on it.
const S = await import("@/state/settingsProfileStore");

function resetLive() {
  useCellBuilderStore.getState().setGridStep(0.1);
  useCellBuilderStore.getState().setSnapThreshold(0.25);
}
function resetStore() {
  S.useSettingsProfileStore.setState({ custom: [], activeId: DEFAULT_SETTINGS_PROFILE_ID, explicit: false });
  resetLive();
}

test("the built-in grid section is registered once the store module is imported", () => {
  assert.ok(registeredSettingsSectionIds().includes("grid"));
});

test("the Default profile reproduces today's defaults: grid 0.1, snap 0.25", () => {
  resetStore();
  useCellBuilderStore.getState().setGridStep(0.65);
  useCellBuilderStore.getState().setSnapThreshold(0.5);
  S.useSettingsProfileStore.getState().choose(DEFAULT_SETTINGS_PROFILE_ID);
  assert.equal(useCellBuilderStore.getState().gridStep, 0.1);
  assert.equal(useCellBuilderStore.getState().snapThreshold, 0.25);
  resetStore();
});

test("a profile made from the settings in force captures the grid/snap, and choosing it again restores them", () => {
  resetStore();
  useCellBuilderStore.getState().setGridStep(0.65);
  useCellBuilderStore.getState().setSnapThreshold(0.5);
  const id = S.useSettingsProfileStore.getState().createFromCurrent("  Desk   setup  ");
  assert.equal(S.allSettingsProfiles().find((p) => p.id === id)!.name, "Desk setup");
  assert.equal(S.useSettingsProfileStore.getState().activeId, id);
  // Back to defaults, then the profile is chosen again (an explicit action: never automatic).
  resetLive();
  S.useSettingsProfileStore.getState().choose(id);
  assert.equal(useCellBuilderStore.getState().gridStep, 0.65);
  assert.equal(useCellBuilderStore.getState().snapThreshold, 0.5);
  resetStore();
});

test("renamed, deleted (deleting the chosen one chooses Default and applies it)", () => {
  resetStore();
  useCellBuilderStore.getState().setGridStep(0.65);
  const id = S.useSettingsProfileStore.getState().createFromCurrent("Desk");
  assert.match(S.useSettingsProfileStore.getState().rename(id, "mouse ONLY") ?? "", /needs a name|^$/); // same name: no clash with itself
  assert.equal(S.useSettingsProfileStore.getState().rename(id, "Office"), null);
  assert.equal(S.allSettingsProfiles().find((p) => p.id === id)!.name, "Office");
  assert.match(S.useSettingsProfileStore.getState().rename(DEFAULT_SETTINGS_PROFILE_ID, "Mine") ?? "", /own/);
  S.useSettingsProfileStore.getState().remove(id);
  assert.equal(S.useSettingsProfileStore.getState().activeId, DEFAULT_SETTINGS_PROFILE_ID);
  assert.equal(useCellBuilderStore.getState().gridStep, 0.1, "Default applied on delete of the chosen profile");
  resetStore();
});

test("export and import: names and sections travel; a bad file says why", () => {
  resetStore();
  useCellBuilderStore.getState().setGridStep(0.65);
  const id = S.useSettingsProfileStore.getState().createFromCurrent("Desk");
  const text = exportSettingsProfiles(S.allSettingsProfiles().filter((p) => p.id === id));
  const data = JSON.parse(text);
  assert.equal(data.format, "ada-settings-profile");
  assert.equal(data.profiles[0].id, undefined, "ids stay home");
  assert.equal(data.profiles[0].sections.grid.gridStep, 0.65);
  assert.equal(S.useSettingsProfileStore.getState().importText(text), 1);
  const names = S.allSettingsProfiles().map((p) => p.name);
  assert.deepEqual(names.slice(-2), ["Desk", "Desk (2)"]);
  assert.throws(() => importSettingsProfiles("{", () => "x"), /not JSON/);
  assert.throws(() => importSettingsProfiles("[1, 2]", () => "x"), /no settings profile/);
  assert.throws(() => importSettingsProfiles(JSON.stringify({ profiles: [{ sections: {} }] }), () => "x"), /name/);
  resetStore();
});

test("sanitize (migration): a garbage value for a registered section is repaired to its default; an unregistered section -- including an older export's own controls section -- is dropped silently", () => {
  const p = sanitizeSettingsProfile(
    { name: "Odd", sections: { grid: { gridStep: "nope", snapThreshold: -1 }, controls: { mapping: {} }, "no-such-section": { x: 1 } } },
    "x",
  )!;
  assert.deepEqual(p.sections.grid, { gridStep: 0.1, snapThreshold: 0.25 }, "a bad numeric field falls back to the section's own default");
  assert.equal("controls" in p.sections, false, "nothing registers a controls section here any more, so it is dropped, never applied");
  assert.equal("no-such-section" in p.sections, false, "nothing registered for it either: dropped, not thrown");
});

test("a brand-new section a profile never captured is simply absent, never thrown or defaulted into the stored profile", () => {
  const off = registerSettingsSection({ id: "t-new-section", get: () => 0, apply: () => {}, sanitize: (raw) => (typeof raw === "number" ? raw : 0) });
  try {
    const p = sanitizeSettingsProfile({ name: "Old export", sections: { grid: { gridStep: 0.3, snapThreshold: 0.2 } } }, "x")!;
    assert.equal("t-new-section" in p.sections, false);
    applySections(p.sections); // must not throw for the section it never captured
  } finally {
    off();
  }
});

test("a capture (what Export and Save as new both use) always reflects the live values, never a stale stored snapshot", () => {
  resetStore();
  useCellBuilderStore.getState().setGridStep(0.65);
  const id = S.useSettingsProfileStore.getState().createFromCurrent("Desk");
  // An edit made after the profile was saved (and is still chosen) does not silently rewrite the
  // stored profile -- there is no "live follow" here -- but a fresh capture sees it right away.
  useCellBuilderStore.getState().setGridStep(0.8);
  assert.equal((captureSections() as { grid: { gridStep: number } }).grid.gridStep, 0.8);
  const stored = S.allSettingsProfiles().find((p) => p.id === id)!.sections as { grid: { gridStep: number } };
  assert.equal(stored.grid.gridStep, 0.65, "the stored profile is untouched until choosing or re-saving it");
  resetStore();
});

test("updateActive overwrites the active custom profile's own stored sections in place -- never appends a new one -- and is a no-op for Default", () => {
  resetStore();
  useCellBuilderStore.getState().setGridStep(0.65);
  const id = S.useSettingsProfileStore.getState().createFromCurrent("Desk");
  // An edit made after saving, then "Update" (unlike a plain edit) DOES write it back.
  useCellBuilderStore.getState().setGridStep(0.8);
  S.useSettingsProfileStore.getState().updateActive();
  const stored = S.allSettingsProfiles().find((p) => p.id === id)!.sections as { grid: { gridStep: number } };
  assert.equal(stored.grid.gridStep, 0.8, "Update writes the live value into the SAME profile");
  assert.equal(S.allSettingsProfiles().length, 2, "Default plus the one profile -- Update never appends a new one");
  // Default is not one of the user's own profiles: nothing to overwrite.
  S.useSettingsProfileStore.getState().choose(DEFAULT_SETTINGS_PROFILE_ID);
  S.useSettingsProfileStore.getState().updateActive();
  assert.deepEqual(S.allSettingsProfiles().find((p) => p.id === DEFAULT_SETTINGS_PROFILE_ID)!.sections, {}, "Update on Default changes nothing");
  resetStore();
});

test("applySections leaves a section alone that the values given do not name; defaultSections answers every registered section's own default", () => {
  resetStore();
  useCellBuilderStore.getState().setGridStep(0.65);
  applySections({}); // names nothing
  assert.equal(useCellBuilderStore.getState().gridStep, 0.65, "untouched");
  const def = defaultSections();
  assert.deepEqual(def.grid, { gridStep: 0.1, snapThreshold: 0.25 });
  assert.deepEqual(captureSections().grid, { gridStep: 0.65, snapThreshold: 0.25 });
  resetStore();
});
