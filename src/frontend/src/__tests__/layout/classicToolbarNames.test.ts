// One name per thing: a panel is called the same in the top bar, its heading, the palette and the
// shortcuts dialog, and the names it had before still find it in the palette.

import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";

await import("../fixtures/panelRealm");
const {CLASSIC_TOOLBAR} = await import("@/layout/presets/classicRules");
const {CORE_PANEL_IDS, corePanelSpecs} = await import("@/layout/corePanels");
const {commandRank} = await import("@/layout/commands");
const {coreCommandSpecs} = await import("@/layout/coreCommands");
const {CORE_SHORTCUTS} = await import("@/layout/coreShortcutTable");

const src = (p: string) => readFileSync(new URL(`../../${p}`, import.meta.url), "utf8");
const title = (id: string) => corePanelSpecs().find((p) => p.id === id)!.title;

test("classic top bar: every core toolbar panel has a button recipe", () => {
    for (const p of corePanelSpecs()) {
        if (p.toolbar) assert.ok(CLASSIC_TOOLBAR[p.id], `${p.id} is in the top bar with no recipe`);
    }
});

test("a panel's heading is its title", () => {
    const headings: [string, string][] = [
        [CORE_PANEL_IDS.objectInfo, "components/info_box_selected_object/ObjectInfoBoxComponent.tsx"],
        [CORE_PANEL_IDS.scene, "components/info_box_scene/SceneInfoBox.tsx"],
        [CORE_PANEL_IDS.serverInfo, "components/server_info/ServerInfoBox.tsx"],
        [CORE_PANEL_IDS.wsStatus, "components/WebsocketStatusMenu.tsx"],
        [CORE_PANEL_IDS.options, "components/OptionsComponent.tsx"],
        [CORE_PANEL_IDS.convert, "components/convert/ConvertPage.tsx"],
        [CORE_PANEL_IDS.simulations, "components/simulations/SimulationsPanel.tsx"],
        [CORE_PANEL_IDS.componentControls, "components/component_view/ConnectionBuilderPanel.tsx"],
    ];
    for (const [id, file] of headings) {
        const t = title(id);
        assert.match(src(file), new RegExp(`(heading="${t}"|>${t}</|_TITLE = "${t}")`), `${id}: the heading is not "${t}"`);
    }
});

test("the shortcuts dialog calls them the same", () => {
    const label = (id: string) => CORE_SHORTCUTS.find((s) => s.id === id)!.label;
    assert.ok(label("core:toggle-options").startsWith(title(CORE_PANEL_IDS.options)));
    assert.ok(label("core:toggle-admin").startsWith(title(CORE_PANEL_IDS.admin)));
    const gallery = coreCommandSpecs().find((c) => c.shortcut === "core:toggle-gallery")!;
    assert.ok(label("core:toggle-gallery").startsWith(gallery.label));
});

test("the names a thing had before still find it in the palette", () => {
    // (a panel's command, `layout/commands.ts`: labelled by its title, its aliases as search words)
    const panels = corePanelSpecs().map((p) => ({id: `panel:${p.id}`, label: p.title, keywords: p.aliases, group: "Panels"}));
    const all = [...panels, ...coreCommandSpecs()];
    const finds = (q: string) => all.filter((c) => commandRank(q, c) !== null).map((c) => c.id);
    const old: [string, string][] = [
        ["toggle options drawer", CORE_PANEL_IDS.options],
        ["show selection tree", CORE_PANEL_IDS.tree],
        ["selected object info", CORE_PANEL_IDS.objectInfo],
        ["toggle scene info", CORE_PANEL_IDS.scene],
        ["toggle simulation panel", CORE_PANEL_IDS.simulation],
        ["toggle simulations panel", CORE_PANEL_IDS.simulations],
        ["toggle connections", CORE_PANEL_IDS.componentControls],
        ["toggle procedural cellbuilder panel", CORE_PANEL_IDS.cellbuilder],
        ["adapy converter", CORE_PANEL_IDS.convert],
    ];
    for (const [q, id] of old) assert.ok(finds(q).includes(`panel:${id}`), `"${q}" does not find ${id}`);
    const gallery = coreCommandSpecs().find((c) => c.label === "Gallery walk")!;
    assert.ok(finds("toggle gallery mode").includes(gallery.id));
});
