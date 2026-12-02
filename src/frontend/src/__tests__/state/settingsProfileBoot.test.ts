// Regression: importing the settings-profile store module must never touch the camera mapping.
// An earlier version registered a "controls" section here too and applied the active settings
// profile (Default, for almost every user) as soon as the module loaded -- which meant "apply
// today's hard-coded mapping" on every single page, overwriting whatever a persisted controls
// profile (GeniE's, say) had put there a moment earlier through its own store
// (`cameraControlsStore.ts`, the camera mapping's one owner both before and after this fix).
//
// The store does now apply ONE thing at boot -- the "grid" section of a profile the user
// EXPLICITLY chose (`state/settingsProfileStore.ts`'s own header explains why that is safe). The
// tests below pin both halves of that: a chosen profile's grid step/snap distance really do
// survive a fresh module import, and that boot step still never reaches for anything but "grid" --
// Default is left alone, and the camera mapping stays untouched even while a grid section IS
// applied.
//
// Browser globals (including localStorage, pre-seeded below) must be in place BEFORE the dynamic
// imports, same as `../fixtures/panelRealm`'s own header says -- a static import is resolved
// before that stubbing module has run.

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

// Seed localStorage exactly as a real browser would hand it back on this page's very first load:
// a GeniE mapping already persisted by `cameraControlsStore.ts`'s own `persist` -- before anything
// in this module graph has run a line of code yet.
const { CAMERA_PRESETS, presetOf } = await import("@/utils/camera/cameraMapping");
window.localStorage.setItem(
  "ada-camera-controls",
  JSON.stringify({ state: { mapping: CAMERA_PRESETS.genie.mapping }, version: 2 }),
);

// `persist`'s localStorage hydration runs synchronously as part of `create()`, so the mapping is
// already GeniE's as soon as this import resolves.
const { useCameraControlsStore } = await import("@/state/cameraControlsStore");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { DEFAULT_SETTINGS_PROFILE_ID } = await import("@/utils/settings/settingsProfile");

// cellbuilder/cellsSlice.ts's own initial state -- what a fresh load already shows, and what
// nothing here should ever force the live stores back to on its own.
const HARD_DEFAULT_GRID_STEP = 0.1;
const HARD_DEFAULT_SNAP_THRESHOLD = 0.25;

function resetGrid(): void {
  useCellBuilderStore.getState().setGridStep(HARD_DEFAULT_GRID_STEP);
  useCellBuilderStore.getState().setSnapThreshold(HARD_DEFAULT_SNAP_THRESHOLD);
}

function seedExplicitDeskProfile(activeId: string, explicit: boolean): void {
  window.localStorage.setItem(
    "ada-settings-profiles",
    JSON.stringify({
      state: {
        custom: [{ id: "desk", name: "Desk", sections: { grid: { gridStep: 0.65, snapThreshold: 0.5 } } }],
        activeId,
        explicit,
      },
      version: 1,
    }),
  );
}

let bustCount = 0;
/** A fresh `state/settingsProfileStore.ts` module instance: its own top-level boot code runs
 *  again, reading whatever is in `window.localStorage` right now -- same as a real page's very
 *  first load would. The query string defeats the ESM module cache (the plain specifier is
 *  already resolved once this file has imported it, same as `services/auth/oidc.ts`'s own tests
 *  already rely on for a module that keeps state at module scope). */
async function freshSettingsProfileStore(): Promise<void> {
  await import(`@/state/settingsProfileStore?boot=${++bustCount}`);
}

test("the persisted GeniE mapping is in force as soon as its own store loads", () => {
  assert.equal(presetOf(useCameraControlsStore.getState().mapping), "genie");
});

test("a fresh import of the settings-profile store leaves a persisted GeniE mapping alone, even while it applies an explicitly-chosen profile's grid section at boot", async () => {
  // Imported only now, well after the mapping above is already in force -- as it would be by
  // whatever component mounts the settings panel on a real page. If this still clobbered the
  // mapping to Default the way the earlier version did, this would catch it. An explicitly-chosen
  // custom profile with its own grid section is seeded first, exactly as `choose()` would have
  // left it, so this is the new "apply grid at boot" path, not an inert one.
  seedExplicitDeskProfile("desk", true);
  resetGrid();
  await import("@/state/settingsProfileStore");
  assert.equal(presetOf(useCameraControlsStore.getState().mapping), "genie", "the settings-profile module must not touch the camera mapping on import");
  assert.equal(useCellBuilderStore.getState().gridStep, 0.65, "the grid section was in fact applied -- this is not a vacuous pass");
  resetGrid();
});

test("a profile explicitly chosen, with a non-default grid/snap captured, survives a fresh module import", async () => {
  seedExplicitDeskProfile("desk", true);
  resetGrid();
  await freshSettingsProfileStore();
  assert.equal(useCellBuilderStore.getState().gridStep, 0.65, "the explicitly-chosen profile's grid step survives a fresh boot");
  assert.equal(useCellBuilderStore.getState().snapThreshold, 0.5, "...and its snap distance too");
  resetGrid();
});

test("no persisted settings-profile state at all applies nothing at boot", async () => {
  window.localStorage.removeItem("ada-settings-profiles");
  resetGrid();
  useCellBuilderStore.getState().setGridStep(0.33); // a value boot must leave alone either way
  await freshSettingsProfileStore();
  assert.equal(useCellBuilderStore.getState().gridStep, 0.33, "boot never force-applies defaultSections() when there is nothing persisted");
  resetGrid();
});

test("the implicit Default profile applies nothing at boot, whatever grid section a custom profile is carrying", async () => {
  // activeId is Default here (not "desk"): boot must ignore the custom profile's grid section
  // entirely, exactly as if `explicit` were false.
  seedExplicitDeskProfile(DEFAULT_SETTINGS_PROFILE_ID, true);
  resetGrid();
  useCellBuilderStore.getState().setGridStep(0.33); // a value boot must leave alone
  await freshSettingsProfileStore();
  assert.equal(useCellBuilderStore.getState().gridStep, 0.33, "Default is never boot-applied, so this is untouched rather than reset to 0.1");
  resetGrid();
});

test("an active profile that was never explicitly chosen (explicit: false) applies nothing at boot", async () => {
  seedExplicitDeskProfile("desk", false);
  resetGrid();
  useCellBuilderStore.getState().setGridStep(0.33); // a value boot must leave alone
  await freshSettingsProfileStore();
  assert.equal(useCellBuilderStore.getState().gridStep, 0.33, "activeId alone is not enough -- explicit must also be true");
  resetGrid();
});
