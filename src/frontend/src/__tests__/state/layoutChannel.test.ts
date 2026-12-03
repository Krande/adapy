// The layout channel: the top-level panels open are recorded with the arrangement and opened or
// closed to match when it is put back (a panel's open state is its own, not the layout store's);
// a value recorded before that is put back without touching which panels are open.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

import {bindStoreFlag, type FlagStore} from "@/layout/bindings";
import type {PanelSpec} from "@/layout/panel";
import {registerPanel, resetPanelRegistry} from "@/layout/registry";
import {setPanelController} from "@/layout/reveal";
import {captureLayout, layoutChannel, restoreLayout} from "@/state/animation/layoutChannel";

function flagStore(shown: boolean): FlagStore<{shown: boolean}> & {setState(p: {shown: boolean}): void} {
    let state = {shown};
    const listeners = new Set<(s: {shown: boolean}, p: {shown: boolean}) => void>();
    return {
        getState: () => state,
        setState(p) {
            const prev = state;
            state = {...state, ...p};
            for (const l of listeners) l(state, prev);
        },
        subscribe(l) {
            listeners.add(l);
            return () => void listeners.delete(l);
        },
    };
}

const body = async () => ({default: () => null});
const stores: Record<string, ReturnType<typeof flagStore>> = {};

function panel(id: string, shown: boolean): void {
    const store = flagStore(shown);
    stores[id] = store;
    const spec: PanelSpec = {id, title: id, body, binding: bindStoreFlag(store, (s) => s.shown, (open) => store.setState({shown: open}))};
    registerPanel(spec, "core");
}

beforeEach(() => {
    resetPanelRegistry();
    setPanelController(null);
    panel("core:storage", true);
    panel("core:properties", true);
    panel("core:outliner", false);
});

test("the open panels are recorded, and put back: opened and closed to match", () => {
    const v = captureLayout();
    assert.deepEqual(v.open, ["core:properties", "core:storage"]);
    stores["core:storage"].setState({shown: false});
    stores["core:outliner"].setState({shown: true});
    restoreLayout(v);
    assert.deepEqual([stores["core:storage"].getState().shown, stores["core:properties"].getState().shown, stores["core:outliner"].getState().shown], [true, true, false]);
});

test("a panel closed through its own flag is a step of the channel", () => {
    let changes = 0;
    const off = layoutChannel.subscribe(() => changes++);
    stores["core:properties"].setState({shown: false});
    assert.equal(changes, 1);
    off();
    stores["core:properties"].setState({shown: true});
    assert.equal(changes, 1, "unsubscribed");
});

test("the open panels are put back only in the mode they were recorded in", () => {
    const v = {...captureLayout(), openMode: "another mode"};
    stores["core:storage"].setState({shown: false});
    restoreLayout(v);
    assert.equal(stores["core:storage"].getState().shown, false, "another mode's panels are not opened here");
});

test("a value recorded without the open panels leaves them as they are", () => {
    const {open: _open, ...old} = captureLayout();
    stores["core:storage"].setState({shown: false});
    restoreLayout(old);
    assert.equal(stores["core:storage"].getState().shown, false);
});
