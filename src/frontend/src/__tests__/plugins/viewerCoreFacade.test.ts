// Enforces the `@/viewer-core` fence — the thing that makes the facade a
// contract rather than a suggestion.
//
// Three rules, each a failure mode we would otherwise only discover when an
// out-of-tree UI repo broke on an adapy release:
//
//   1. A plugin package (feature plugin or UI shell) imports core ONLY through
//      `@/viewer-core*`. Deep imports are unbounded coupling: every internal
//      rename becomes a breaking change for a repo we cannot grep.
//   2. The facade re-exports from LEAF modules — never `@/plugins`, whose
//      loader barrel imports the plugin packages, which import the facade. That
//      cycle would bite at module-init time, in the browser, at boot.
//   3. The root entry point stays dependency-free, and the heavier surface stays
//      behind /app, /scene and /plugins — so a canvas-less shell profile does not
//      drag the 3D code into its chunk, and a plugin that only declares itself
//      can be unit-tested with no DOM.
//
// The allowlist exists for a deliberate, reviewed exception; it is empty, and a
// non-empty entry should carry a reason in the PR that adds it.

import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "../../..");
const pluginsDir = join(frontendRoot, "packages/plugins");
const facadeDir = join(frontendRoot, "src/viewer-core");

const allowlist: string[] = JSON.parse(
  readFileSync(join(here, "viewerCoreImports.allowlist.json"), "utf8"),
);

function walk(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    if (name === "node_modules" || name === "dist") continue;
    const p = join(dir, name);
    if (statSync(p).isDirectory()) out.push(...walk(p));
    else if (/\.(ts|tsx)$/.test(name)) out.push(p);
  }
  return out;
}

/** Every module specifier in `from "…"` / `import("…")` position. */
function importSpecifiers(src: string): string[] {
  const out: string[] = [];
  for (const m of src.matchAll(/\bfrom\s+["']([^"']+)["']/g)) out.push(m[1]);
  for (const m of src.matchAll(/\bimport\s*\(\s*["']([^"']+)["']\s*\)/g)) out.push(m[1]);
  return out;
}

// Normalised to forward slashes: `join`/`walk` hand back the platform separator,
// so on Windows every path here came out `src\viewer-core\index.ts` and the
// assertions -- which spell the expected paths the POSIX way, as the repo does
// everywhere else -- failed on a tree with nothing wrong with it.
const rel = (p: string) => p.slice(frontendRoot.length + 1).split(sep).join("/");

test("plugin packages import core only through @/viewer-core", () => {
  const offenders: string[] = [];
  for (const file of walk(pluginsDir)) {
    if (allowlist.includes(rel(file))) continue;
    for (const spec of importSpecifiers(readFileSync(file, "utf8"))) {
      if (!spec.startsWith("@/")) continue; // relative + npm deps are the plugin's own business
      if (spec === "@/viewer-core" || spec.startsWith("@/viewer-core/")) continue;
      offenders.push(`${rel(file)} -> ${spec}`);
    }
  }
  assert.deepEqual(
    offenders,
    [],
    "plugin packages must import core through @/viewer-core (add the export to the " +
      "facade, or the file to viewerCoreImports.allowlist.json with a reason):\n" +
      offenders.join("\n"),
  );
});

test("the facade re-exports leaf modules, never the @/plugins barrel (cycle guard)", () => {
  const offenders: string[] = [];
  for (const file of walk(facadeDir)) {
    for (const spec of importSpecifiers(readFileSync(file, "utf8"))) {
      if (spec === "@/plugins") offenders.push(`${rel(file)} -> ${spec}`);
    }
  }
  assert.deepEqual(
    offenders,
    [],
    "@/plugins imports registry.generated -> the plugin packages -> this facade; " +
      "re-export the leaf module instead:\n" + offenders.join("\n"),
  );
});

test("the root @/viewer-core entry point is dependency-free", async () => {
  // The proof is the import itself: this runs under plain `node --test` with no
  // DOM, so anything that reaches a store, `window` or three throws here. That is
  // what keeps a plugin which merely DECLARES itself headless-testable — the same
  // property @/plugins/registry is written for.
  const facade = await import("@/viewer-core");
  assert.equal(typeof facade.registerPlugin, "function");
  assert.equal(typeof facade.listUiShells, "function");
  assert.equal(typeof facade.registerPanel, "function");
  assert.equal(typeof facade.reveal, "function");
  assert.equal(typeof facade.VIEWER_CORE_API_VERSION, "string");
});

test("the root entry point re-exports only the dependency-free leaves", () => {
  // Belt to the previous test's braces: node might tolerate a heavy module that
  // a browser build would still pay for. Anything else belongs in /app, /scene
  // or /plugins.
  const DEP_FREE_LEAVES = [
    "@/plugins/registry",
    "@/plugins/uiShells",
    "@/plugins/sceneTreeRoots",
    "@/plugins/propertyProviders",
    "@/plugins/dialogs",
    "@/plugins/loadClaims",
    "@/utils/fileDrop/fileDropHandler",
    "@/layout/panel",
    "@/layout/registry",
    "@/layout/reveal",
    "@/layout/bindings",
    "@/layout/layout",
    "@/layout/corePanelIds",
    "@/layout/splitTree",
    "@/layout/shellModes",
    "@/layout/modes",
    "@/layout/shortcuts",
    "@/layout/coreShortcutTable",
    "@/layout/shortcutDispatch",
    "@/layout/popout",
    "@/layout/windowBus",
    "@/layout/windowMirror",
    "@/layout/sceneTreeMirror",
    "@/layout/commands",
    "@/layout/coreCommandIds",
    "@/layout/desktop/desktopShell",
    "@/layout/viewportOverlays",
    "@/layout/markingMenuModel",
    "@/layout/toolRailModel",
  "@/layout/statusItems",
    "@/layout/toastSlots",
    "@/layout/playbackActions",
    "@/state/cellbuilder/builderDefaults",
    // `setSettingsHost`: a module of plain state (a type-only import), so a shell registers its Settings
    // window without loading the panels.
    "@/components/settings/settingsTab",
    // The Model panel's helpers: pure (type-only imports of the builder's types).
    "@/utils/cellbuilder/modelTree",
    "@/utils/cellbuilder/include",
    "@/utils/cellbuilder/refInclude",
    "@/utils/cellbuilder/blueprintColours",
    // The builder refs' types (type-only here; the module's own imports are types too).
    "@/state/cellbuilder/refsSlice",
    // Topology Input's per-kind "Show" toggles: a plain persisted store (zustand + localStorage,
    // no DOM/scene) and its pure classification rule (type-only imports of the builder's types).
    "@/state/kindVisibilityStore",
    "@/utils/cellbuilder/kindVisibility",
    // Builder cell-menu items: a plain module-level registry, no store or DOM (unlike builder
    // refs, which need the store to refresh their projection).
    "@/plugins/builderCellMenuItems",
    // Builder mirror riders: same shape -- a plain module-level registry, no store or DOM.
    "@/plugins/builderMirrorRiders",
    "@/plugins/registryTypes/scene",
    // Weld types as people read them: the symbols (generated geometry, no imports) and the short names.
    "@/utils/weldSymbols",
    "@/utils/weldTypeNames",
    // Settings profile sections: the registry and its types only, no imports at all.
    "@/utils/settings/settingsProfile",
    // The group-colour-override read seam (1.48.0): a plain zustand store, no DOM/three.js.
    "@/state/cellbuilder/groupViewStore",
  ];
  const specs = importSpecifiers(readFileSync(join(facadeDir, "index.ts"), "utf8"));
  const offenders = specs.filter((s) => !DEP_FREE_LEAVES.includes(s));
  assert.deepEqual(
    offenders,
    [],
    `@/viewer-core may only re-export ${DEP_FREE_LEAVES.join(", ")}; move these to ` +
      "@/viewer-core/app, /scene or /plugins:\n" + offenders.join("\n"),
  );
});

test("the @/viewer-core/elements entry point is dependency-free and re-exports only its leaves", async () => {
  // Same property as the root: a plugin that only DECLARES elements imports it under plain node.
  const el = await import("@/viewer-core/elements");
  assert.equal(typeof el.defineElement, "function");
  assert.equal(typeof el.registerElement, "function");
  assert.ok(el.CORE_ELEMENTS.length > 0);
  const specs = importSpecifiers(readFileSync(join(facadeDir, "elements.ts"), "utf8"));
  assert.deepEqual(
    specs.filter((s) => !["@/layout/elements", "@/layout/coreElements"].includes(s)),
    [],
    "@/viewer-core/elements re-exports the element modules only",
  );
});

test("core's elements name real commands and panels in `drives`, and real topics in `reads`", async () => {
  // What an element says it runs and follows is part of the contract a shell or tour reads; a
  // renamed command id or a topic that does not exist must fail here, not as a dead button.
  const el = await import("@/viewer-core/elements");
  const root = await import("@/viewer-core");
  const commands = new Set<string>(Object.values(root.CORE_COMMAND_IDS as Record<string, string>));
  const panels = new Set<string>(Object.values(root.CORE_PANEL_IDS as Record<string, string>));
  const bad: string[] = [];
  for (const e of el.CORE_ELEMENTS) {
    for (const d of e.drives ?? []) {
      const ok = d.startsWith("panel:") ? panels.has(d.slice("panel:".length)) : commands.has(d);
      if (!ok) bad.push(`${e.id} drives ${d}`);
    }
    for (const t of e.reads ?? []) if (!el.CORE_TOPICS.includes(t)) bad.push(`${e.id} reads ${t}`);
    for (const v of Object.values(e.variants)) {
      if (v.panel && !panels.has(v.panel)) bad.push(`${e.id} shows unknown panel ${v.panel}`);
      if (v.command && !commands.has(v.command)) bad.push(`${e.id} runs unknown command ${v.command}`);
    }
  }
  assert.deepEqual(bad, []);
});

test("every facade entry point declares the contract version exactly once", () => {
  const decls = walk(facadeDir).filter((f) =>
    /export const VIEWER_CORE_API_VERSION/.test(readFileSync(f, "utf8")),
  );
  assert.deepEqual(decls.map(rel), ["src/viewer-core/index.ts"]);
});

test("the layout entry publishes every split core panel's content", () => {
  // A shell frames these itself instead of copying the panels; dropping one is a
  // breaking change for it, so the list is held here.
  const src = readFileSync(join(facadeDir, "layout.ts"), "utf8");
  for (const name of [
    "SceneBody",
    "ObjectInfoBody",
    "StorageBody",
    "OptionsBody",
    "SimulationBody",
    "FeaTableBody",
    "CellBuilderBody",
    "ComponentControlsBody",
    "TreeBody",
    "SceneTreeBody",
    "AttributeSearchBody",
    "ConvertBody",
    "ServerInfoBody",
    "WebsocketStatusBody",
    "PanelFrame",
    "FloatingWindow",
    "LayoutHost",
  ]) {
    assert.match(src, new RegExp(`\\b${name}\\b`), `${name} is not on @/viewer-core/layout`);
  }
});