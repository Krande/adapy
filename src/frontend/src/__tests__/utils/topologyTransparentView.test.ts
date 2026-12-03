// Applying/clearing Topology Output's Transparent view over every loaded design model, and
// the store/apply pairing (setTopologyViewMode) the toolbar and the palette command both go
// through. Same lightweight-stub convention `labelsColorBy.test.tsx` uses for a CustomBatchedMesh
// stand-in (Object.create(CustomBatchedMesh.prototype)), since the real constructor needs a WebGL-
// shaped geometry/material this test has no use for.

import assert from "node:assert/strict";
import {test} from "node:test";
import * as THREE from "three";

import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";

const {loadedSourceGroups} = await import("@/state/modelState");
const {useLineageStore} = await import("@/state/lineageStore");
const {useTopologyViewStore} = await import("@/state/topologyViewStore");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const TV = await import("@/utils/scene/topologyTransparentView");

/** A stand-in CustomBatchedMesh that records `setTransparentView` calls instead of touching a
 *  real geometry/material. */
function stubMesh(ids: string[], isDesign: boolean) {
    const m = Object.create(CustomBatchedMesh.prototype) as InstanceType<typeof CustomBatchedMesh> & {
        calls: (ReadonlySet<string> | null)[];
    };
    Object.assign(m, {drawRanges: new Map(ids.map((i) => [i, [0, 3]])), is_design: isDesign, calls: []});
    m.setTransparentView = ((ids2: ReadonlySet<string> | null) => void m.calls.push(ids2)) as never;
    return m;
}

function group(m: unknown): THREE.Group {
    return {traverse: (cb: (o: unknown) => void) => cb(m)} as unknown as THREE.Group;
}

/** Same stand-in group, carrying `id_hierarchy` the way a loaded model's own group does
 *  (prepareLoadedModel.ts) -- a compiled procedural model's draw-range ids are a plain running
 *  integer, resolved to the display name `metadataByName` is keyed by via this map. */
function groupWithHierarchy(m: unknown, idHierarchy: Record<string, [string, string | number]>): THREE.Group {
    return {traverse: (cb: (o: unknown) => void) => cb(m), userData: {id_hierarchy: idHierarchy}} as unknown as THREE.Group;
}

function setup() {
    useLineageStore.getState().clear();
    loadedSourceGroups.clear();
    useTopologyViewStore.setState({mode: "default"});
}

test("off: every design mesh is told null (clear), nothing computed", () => {
    setup();
    try {
        const m = stubMesh(["Beam1", "Plate1"], true);
        loadedSourceGroups.set("ship.glb", group(m));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Beam1: {type: "Beam"}, Plate1: {type: "Plate"}},
        });
        TV.applyTopologyTransparentView(false);
        assert.deepEqual(m.calls, [null]);
    } finally {
        setup();
    }
});

test("on: a Beam stays out of the transparent set; a Plate, and anything untagged, is in it", () => {
    setup();
    try {
        const m = stubMesh(["Beam1", "Plate1", "Untagged1"], true);
        loadedSourceGroups.set("ship.glb", group(m));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Beam1: {type: "Beam"}, Plate1: {type: "Plate"}}, // Untagged1: no entry at all
        });
        TV.applyTopologyTransparentView(true);
        assert.equal(m.calls.length, 1);
        assert.deepEqual([...m.calls[0]!].sort(), ["Plate1", "Untagged1"], "untagged defaults to translucent, Beam stays opaque");
    } finally {
        setup();
    }
});

// A plugin UI's own "compare with a compiled output" toggle (Topology > Input drawing the
// compiled model beside the cell builder's own editable cells) reuses this outright for the
// compiled model -- safe only because the loop below is driven by `useLineageStore`'s registered
// CAD entries, never by walking the whole scene or even all of `loadedSourceGroups`. The builder's
// own cells are drawn in their own three.js group (never loaded as a CAD/GLB asset, so never
// registered in useLineageStore) -- even one that happened to sit in `loadedSourceGroups` under
// the builder's own group name, with no lineage entry, is never reached.
test("on: never reaches a mesh with no lineage entry, even one sitting in loadedSourceGroups (the cell builder's own layer)", () => {
    setup();
    try {
        const ship = stubMesh(["Beam1"], true);
        const builderCells = stubMesh(["Cell1"], true);
        loadedSourceGroups.set("ship.glb", group(ship));
        // Stands in for the cell builder's own scene group: present, but never registered with
        // useLineageStore -- the one thing that matters here.
        loadedSourceGroups.set("__cellbuilder__", group(builderCells));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Beam1: {type: "Beam"}},
        });
        TV.applyTopologyTransparentView(true);
        assert.equal(ship.calls.length, 1, "the loaded design model IS visited");
        assert.deepEqual(builderCells.calls, [], "the builder's own layer is never visited");
    } finally {
        setup();
    }
});

test("on: a compiled model's INTEGER draw-range ids resolve through id_hierarchy before the metadata lookup", () => {
    setup();
    try {
        // "5"/"6"/"7" are the GLB's own draw-range ids (a plain running integer, as a compiled
        // procedural model's are); the Beam/Plate display names metadataByName is keyed by are
        // only reachable through id_hierarchy.
        const m = stubMesh(["5", "6", "7"], true);
        loadedSourceGroups.set("ship.glb", groupWithHierarchy(m, {
            "5": ["Leg_07", "4"],
            "6": ["Floor_02_pl", "4"],
            "7": ["Unrelated_no_metadata", "4"],
        }));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Leg_07: {type: "Beam"}, Floor_02_pl: {type: "Plate"}}, // range "7" resolves to a name with no entry at all
        });
        TV.applyTopologyTransparentView(true);
        assert.equal(m.calls.length, 1);
        assert.deepEqual([...m.calls[0]!].sort(), ["6", "7"], "range 6 (a Plate) and the untagged range 7 are translucent; range 5 (a Beam) stays out");
    } finally {
        setup();
    }
});

test("a PlateCurved range is also translucent", () => {
    setup();
    try {
        const m = stubMesh(["Hull1"], true);
        loadedSourceGroups.set("ship.glb", group(m));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Hull1: {type: "PlateCurved"}},
        });
        TV.applyTopologyTransparentView(true);
        assert.deepEqual([...m.calls[0]!], ["Hull1"]);
    } finally {
        setup();
    }
});

test("a non-design mesh (an FEA result, say) is never touched", () => {
    setup();
    try {
        const m = stubMesh(["Elem1"], false);
        loadedSourceGroups.set("result.glb", group(m));
        useLineageStore.getState().register({
            kind: "cad", fileName: "result.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Elem1: {}},
        });
        TV.applyTopologyTransparentView(true);
        assert.deepEqual(m.calls, [], "is_design is false: left alone");
    } finally {
        setup();
    }
});

test("setTopologyViewMode moves the store AND applies to the scene in one call", () => {
    setup();
    try {
        const m = stubMesh(["Plate1"], true);
        loadedSourceGroups.set("ship.glb", group(m));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Plate1: {type: "Plate"}},
        });
        TV.setTopologyViewMode("transparent");
        assert.equal(useTopologyViewStore.getState().mode, "transparent");
        assert.deepEqual([...m.calls[0]!], ["Plate1"]);

        TV.setTopologyViewMode("default");
        assert.equal(useTopologyViewStore.getState().mode, "default");
        assert.deepEqual(m.calls[1], null);
    } finally {
        setup();
    }
});

test("reapplyTopologyTransparentView: a no-op in 'default', re-applies the current pick in 'transparent' -- for a freshly loaded result", () => {
    setup();
    try {
        const m = stubMesh(["Plate1"], true);
        loadedSourceGroups.set("ship.glb", group(m));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Plate1: {type: "Plate"}},
        });
        TV.reapplyTopologyTransparentView();
        assert.deepEqual(m.calls, [null], "default: still told to clear (idempotent), not skipped");

        useTopologyViewStore.getState().setMode("transparent");
        TV.reapplyTopologyTransparentView();
        assert.deepEqual([...m.calls[1]!], ["Plate1"]);
    } finally {
        setup();
    }
});

test("notifyActiveModeTopologyView: leaving the mode that shows the View toolbar puts the scene back to Default, without losing the user's own pick", () => {
    setup();
    try {
        const m = stubMesh(["Plate1"], true);
        loadedSourceGroups.set("ship.glb", group(m));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Plate1: {type: "Plate"}},
        });
        useTopologyViewStore.getState().setMode("transparent"); // the user's pick, from a previous visit.

        TV.notifyActiveModeTopologyView(true); // entering Topology Output (its mode's `toolbars` names "view").
        assert.deepEqual([...m.calls[0]!], ["Plate1"], "in scope: the pick is applied");

        TV.notifyActiveModeTopologyView(false); // switched to a mode with no View toolbar at all.
        assert.deepEqual(m.calls[1], null, "out of scope: back to Default on the SCREEN...");
        assert.equal(useTopologyViewStore.getState().mode, "transparent", "...but the user's own pick is untouched");

        TV.notifyActiveModeTopologyView(true); // back to Topology Output.
        assert.deepEqual([...m.calls[2]!], ["Plate1"], "returning restores the pick exactly as it was left");
    } finally {
        setup();
    }
});

test("notifyActiveModeTopologyView: a no-op (still Default) while the stored pick is 'default', in or out of scope", () => {
    setup();
    try {
        const m = stubMesh(["Plate1"], true);
        loadedSourceGroups.set("ship.glb", group(m));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Plate1: {type: "Plate"}},
        });
        TV.notifyActiveModeTopologyView(true);
        assert.deepEqual(m.calls, [null], "in scope, but the pick is Default: told to clear (idempotent)");
        TV.notifyActiveModeTopologyView(false);
        assert.deepEqual(m.calls, [null, null], "out of scope too: still Default, nothing new to undo");
    } finally {
        setup();
    }
});

test("also calls the active viewport's generic setTransparentView, with the BEAM ids to KEEP opaque -- the inverse of what CustomBatchedMesh is told", () => {
    setup();
    const calls: Array<{keep: ReadonlyMap<string, ReadonlySet<string>>; opacity: number} | null> = [];
    const withdraw = setActiveViewport({
        kind: "three",
        unavailable: () => null,
        setTransparentView: (view: {keep: ReadonlyMap<string, ReadonlySet<string>>; opacity: number} | null) => void calls.push(view),
    } as never);
    try {
        const m = stubMesh(["Beam1", "Plate1"], true);
        loadedSourceGroups.set("ship.glb", group(m));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Beam1: {type: "Beam"}, Plate1: {type: "Plate"}},
        });

        TV.applyTopologyTransparentView(true);
        assert.equal(calls.length, 1);
        assert.equal(calls[0]!.opacity, CustomBatchedMesh.TRANSPARENT_VIEW_OPACITY);
        assert.deepEqual([...calls[0]!.keep.get("ship.glb")!], ["Beam1"], "the beam, not the plate -- the opposite set from CustomBatchedMesh's own");

        TV.applyTopologyTransparentView(false);
        assert.equal(calls[1], null, "off: the viewport is told null too");
    } finally {
        withdraw();
        setup();
    }
});

test("the viewport's keep set also resolves a compiled model's INTEGER range ids through id_hierarchy -- BEAM range ids, not names", () => {
    setup();
    const calls: Array<{keep: ReadonlyMap<string, ReadonlySet<string>>; opacity: number} | null> = [];
    const withdraw = setActiveViewport({
        kind: "native",
        unavailable: () => null,
        setTransparentView: (view: {keep: ReadonlyMap<string, ReadonlySet<string>>; opacity: number} | null) => void calls.push(view),
    } as never);
    try {
        const m = stubMesh(["5", "6"], true);
        loadedSourceGroups.set("ship.glb", groupWithHierarchy(m, {
            "5": ["Leg_07", "4"],
            "6": ["Floor_02_pl", "4"],
        }));
        useLineageStore.getState().register({
            kind: "cad", fileName: "ship.glb", assemblyGuid: "a1", root: null, objectGuids: {},
            objectMetadata: {Leg_07: {type: "Beam"}, Floor_02_pl: {type: "Plate"}},
        });

        TV.applyTopologyTransparentView(true);
        assert.equal(calls.length, 1);
        // Range "5" (Leg_07, a Beam) -- the native viewport's own draw-range id space, never the
        // resolved display name, and never range "6" (the Plate).
        assert.deepEqual([...calls[0]!.keep.get("ship.glb")!], ["5"]);
    } finally {
        withdraw();
        setup();
    }
});
