// The tool rail per mode: a command names the modes it applies to (`modes` / `exceptModes`, core's
// in `coreCommandModes.ts`); in another mode it is off the rail and its keys do nothing. A command
// that names none applies everywhere, as before.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { inActiveMode, registerCommand, shortcutOffInMode, unregisterCommand } from "@/layout/commands";
import { CORE_COMMAND_IDS } from "@/layout/coreCommandIds";
import { commandInMode, CORE_COMMAND_MODES } from "@/layout/coreCommandModes";
import { DESKTOP_RAIL_TOOLS } from "@/layout/desktop/desktopShell";
import { Mode } from "@/layout/modes";
import { setShellModes, setShellMode, type ShellMode } from "@/layout/shellModes";
import { isRailSeparator } from "@/layout/toolRailModel";

const railIn = (mode: string) => DESKTOP_RAIL_TOOLS.filter((id) => !isRailSeparator(id) && commandInMode({ id }, mode));

describe("core's rail per mode", () => {
  it("partition keeps fit, views, hide / show, clear selection, undo / redo; drops the rest", () => {
    const kept = railIn(Mode.FemPartition);
    for (const id of [CORE_COMMAND_IDS.fitAll, CORE_COMMAND_IDS.fitSelection, CORE_COMMAND_IDS.resetCamera, CORE_COMMAND_IDS.hideSelected, CORE_COMMAND_IDS.hideOthers, CORE_COMMAND_IDS.showAll, CORE_COMMAND_IDS.clearSelection, CORE_COMMAND_IDS.undo, CORE_COMMAND_IDS.redo]) assert.ok(kept.includes(id), id);
    for (const id of [CORE_COMMAND_IDS.openFile, CORE_COMMAND_IDS.selectParent, CORE_COMMAND_IDS.dataDock, CORE_COMMAND_IDS.feaClearIsolation]) assert.ok(!kept.includes(id), id);
    // The order stays the shell's.
    assert.deepEqual(kept, DESKTOP_RAIL_TOOLS.filter((id) => kept.includes(id)));
  });

  it("FEA clear-isolation only in the FE model and results; results drops CAD-tree nav; other modes keep the rest", () => {
    const res = railIn(Mode.FemResults);
    assert.ok(res.includes(CORE_COMMAND_IDS.feaClearIsolation));
    for (const id of [
      CORE_COMMAND_IDS.selectAll,
      CORE_COMMAND_IDS.selectParent,
      CORE_COMMAND_IDS.selectChild,
      CORE_COMMAND_IDS.selectPrevSibling,
      CORE_COMMAND_IDS.selectNextSibling,
    ]) {
      assert.ok(!res.includes(id), `FemResults drops ${id}`);
    }
    assert.ok(!railIn(Mode.TopologyOutput).includes(CORE_COMMAND_IDS.feaClearIsolation));
    const all = DESKTOP_RAIL_TOOLS.filter((id) => !isRailSeparator(id));
    assert.deepEqual(railIn(Mode.TopologyOutput), all.filter((id) => id !== CORE_COMMAND_IDS.feaClearIsolation));
    // A shell without modes: everything.
    assert.ok(Object.keys(CORE_COMMAND_MODES).every((id) => commandInMode({ id }, null)));
  });
});

describe("a plugin's tool", () => {
  it("declared for its own mode is offered only there, and its core shortcut does nothing elsewhere", () => {
    const modes: ShellMode[] = [
      { id: "plugin-mode", label: "Plugin", order: 1 } as ShellMode,
      { id: Mode.FemPartition, label: "Partition", order: 2 } as ShellMode,
    ];
    setShellModes(modes, "plugin-mode");
    registerCommand({ id: "plugin:tool", label: "Tool", run: () => {}, modes: ["plugin-mode"], shortcut: "core:select-all" }, "plugin");
    registerCommand({ id: "plugin:any", label: "Any", run: () => {} }, "plugin");
    assert.equal(inActiveMode({ id: "plugin:tool", modes: ["plugin-mode"] }), true);
    assert.equal(shortcutOffInMode("core:select-all"), false);
    setShellMode(Mode.FemPartition);
    assert.equal(inActiveMode({ id: "plugin:tool", modes: ["plugin-mode"] }), false);
    assert.equal(inActiveMode({ id: "plugin:any" }), true);
    assert.equal(shortcutOffInMode("core:select-all"), true);
    unregisterCommand("plugin:tool");
    unregisterCommand("plugin:any");
    setShellModes([]);
  });
});
