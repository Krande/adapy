// The partition mode's pane toggles: on its toolbar (not in an overflow menu), and in the Desktop
// UI's Window menu with the Object info and Query panel toggles. Synthetic boxes only.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { OpacityControl, PaneToggles, PickFilterButtons, VerifyButton } from "@/components/partition/PartitionToolbar";
import { encodeMeshVol } from "@/utils/partition/meshVol";
import { CORE_COMMAND_IDS } from "@/layout/coreCommandIds";
import { CORE_PANEL_IDS } from "@/layout/corePanelIds";
import { desktopMenus, menuCommandIds } from "@/layout/desktop/desktopMenus";
import { Mode } from "@/layout/modes";
import { usePartitionPanelStore } from "@/state/partition/partitionPanelStore";
import { usePartitionStore } from "@/state/partition/partitionStore";

import { boxSoup, cellsGlb, TWO_CELLS } from "./synthetic";

describe("the pane toggles", () => {
  it("render on the Partition toolbar, each showing whether its window is shown", () => {
    usePartitionStore.getState().open({ key: "feed:r1", glb: cellsGlb(TWO_CELLS.map((b, i) => ({ name: `j/${i}/sweep`, positions: boxSoup(b) }))), feed: { runId: "r1", report: null } });
    assert.equal(usePartitionStore.getState().error, null);
    assert.ok(usePartitionStore.getState().index, "opened");
    usePartitionPanelStore.setState({ panes: { input: true, adjusted: false, partition: true, mesh: false, verify: false } });
    // The toolbar renders the toggles from these flags (PartitionToolbar -> PaneToggles).
    const html = renderToStaticMarkup(React.createElement(PaneToggles, { panes: usePartitionPanelStore.getState().panes, onToggle: () => {} }));
    for (const p of ["input", "adjusted", "partition", "mesh", "verify"]) assert.match(html, new RegExp(`data-testid="pane-toggle-${p}"`));
    assert.match(html, /aria-pressed="false" data-testid="pane-toggle-mesh"/);
    assert.match(html, /aria-pressed="false" data-testid="pane-toggle-verify"/);
    assert.match(html, /aria-pressed="true" data-testid="pane-toggle-input"/);
    // The partition store follows the panel store (the Window menu drives the same flags).
    usePartitionPanelStore.getState().togglePane("mesh");
    assert.equal(usePartitionStore.getState().panes.mesh, true);
    // At least one window stays shown.
    usePartitionPanelStore.setState({ panes: { input: true, adjusted: false, partition: false, mesh: false, verify: false } });
    usePartitionPanelStore.getState().togglePane("input");
    assert.equal(usePartitionPanelStore.getState().panes.input, true);
  });

  it("are in the Window menu with Object info and Query, where the Partition mode is offered", () => {
    const menus = desktopMenus({ modes: [{ id: Mode.FemPartition }], workspaces: [], shells: [], themes: [] });
    const ids = menuCommandIds(menus);
    for (const id of [CORE_COMMAND_IDS.partitionPaneInput, CORE_COMMAND_IDS.partitionPaneAdjusted, CORE_COMMAND_IDS.partitionPanePartition, CORE_COMMAND_IDS.partitionPaneMesh, CORE_COMMAND_IDS.partitionPaneVerify, `panel:${CORE_PANEL_IDS.objectInfo}`, `panel:${CORE_PANEL_IDS.partitionQuery}`]) {
      assert.ok(ids.includes(id), id);
    }
    const without = menuCommandIds(desktopMenus({ modes: [{ id: Mode.TopologyOutput }], workspaces: [], shells: [], themes: [] }));
    assert.ok(!without.includes(CORE_COMMAND_IDS.partitionPaneInput));
  });
});

describe("the 3D geometry opacity control", () => {
  it("renders toggle + slider reflecting store opacity state and keeps opacity across feed runs", () => {
    const offHtml = renderToStaticMarkup(React.createElement(OpacityControl, { translucent: false, opacity: 0.3, onToggle: () => {}, onOpacity: () => {} }));
    assert.match(offHtml, /aria-pressed="false"[^>]*data-testid="opacity-toggle"/);
    assert.match(offHtml, /data-testid="opacity-slider"/);
    assert.match(offHtml, /data-testid="opacity-value">100%</);

    const onHtml = renderToStaticMarkup(React.createElement(OpacityControl, { translucent: true, opacity: 0.35, onToggle: () => {}, onOpacity: () => {} }));
    assert.match(onHtml, /aria-pressed="true"[^>]*data-testid="opacity-toggle"/);
    assert.match(onHtml, /data-testid="opacity-value">35%</);

    usePartitionStore.getState().set({ translucent: true, opacity: 0.25 });
    assert.equal(usePartitionStore.getState().translucent, true);
    assert.equal(usePartitionStore.getState().opacity, 0.25);
    usePartitionStore.getState().open({ key: "feed:r2", glb: cellsGlb(TWO_CELLS.map((b, i) => ({ name: `j/${i}/sweep`, positions: boxSoup(b) }))), feed: { runId: "r2", report: null } });
    assert.equal(usePartitionStore.getState().translucent, true);
    assert.equal(usePartitionStore.getState().opacity, 0.25);
  });
});

describe("the Element pick mode", () => {
  it("renders the Element button beside B-rep pick modes, disabled without meshVol and active when toggled", () => {
    const disabledHtml = renderToStaticMarkup(
      React.createElement(PickFilterButtons, { filter: "solid", pickElement: false, hasMeshVol: false, onFilter: () => {}, onPickElement: () => {} }),
    );
    assert.match(disabledHtml, /disabled=""[^>]*data-testid="pick-element-mode"/);
    assert.match(disabledHtml, />Element<\/button>/);

    const activeHtml = renderToStaticMarkup(
      React.createElement(PickFilterButtons, { filter: "solid", pickElement: true, hasMeshVol: true, onFilter: () => {}, onPickElement: () => {} }),
    );
    assert.match(activeHtml, /aria-pressed="true"[^>]*data-testid="pick-element-mode"/);
    assert.doesNotMatch(activeHtml, /aria-pressed="true"[^>]*>Cell</);

    const volBytes = encodeMeshVol({
      nodes: [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 1],
      blocks: [{ type: "hex8", cell: 0, conn: [0, 1, 2, 3, 4, 5, 6, 7] }],
    });
    usePartitionStore.getState().open({
      key: "feed:r3",
      glb: cellsGlb(TWO_CELLS.map((b, i) => ({ name: `j/${i}/sweep`, positions: boxSoup(b) }))),
      meshVol: volBytes,
      feed: { runId: "r3", report: null },
    });
    usePartitionStore.getState().setPickElement(true);
    assert.equal(usePartitionStore.getState().pickElement, true);
    usePartitionStore.getState().selectElement(0);
    const el = usePartitionStore.getState().selectedElement;
    assert.ok(el);
    assert.equal(el!.element, 0);
    assert.equal(el!.type, "hex8");
    assert.ok(Math.abs(el!.sj - 1) < 1e-9);
    assert.ok(Math.abs(el!.ar - 1) < 1e-9);
    assert.equal(el!.inverted, false);
    usePartitionStore.getState().setPickElement(false);
    assert.equal(usePartitionStore.getState().pickElement, false);
  });
});

describe("the Verify toolbar button", () => {
  it("disables without a mesh and reflects active / running states", () => {
    const disabledHtml = renderToStaticMarkup(
      React.createElement(VerifyButton, { hasMesh: false, active: false, running: false, onVerify: () => {} }),
    );
    assert.match(disabledHtml, /disabled=""[^>]*data-testid="verify-mesh"/);
    assert.match(disabledHtml, />Verify<\/button>/);

    const runningHtml = renderToStaticMarkup(
      React.createElement(VerifyButton, { hasMesh: true, active: false, running: true, onVerify: () => {} }),
    );
    assert.match(runningHtml, /disabled=""[^>]*data-testid="verify-mesh"/);
    assert.match(runningHtml, />Verifying…<\/button>/);

    const activeHtml = renderToStaticMarkup(
      React.createElement(VerifyButton, { hasMesh: true, active: true, running: false, onVerify: () => {} }),
    );
    assert.match(activeHtml, /aria-pressed="true"[^>]*data-testid="verify-mesh"/);
  });
});
