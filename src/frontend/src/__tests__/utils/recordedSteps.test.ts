// What a feedback recording says the user did: the steps the history recorded, undid and redid. An undo or redo
// that failed puts the history back as it was, or leaves a step out: neither is something the user did.
import assert from "node:assert/strict";
import {test} from "node:test";

await import("../fixtures/panelRealm");
Object.assign(window, {setInterval, clearInterval});
const {useViewerHistoryStore} = await import("@/state/viewerHistoryStore");
const {startRecording, stopRecording} = await import("@/utils/feedback/recording");
type TraceDoc = import("@/utils/feedback/traceBuilder").TraceDoc;
type Entry = import("@/state/viewerHistoryStore").ViewerHistoryEntry;

const st = () => useViewerHistoryStore.getState();
const nothing = () => {};
const step = (label: string): Entry => ({label, undo: nothing, redo: nothing});

/** What a recording of `act` holds: the actions, and the notes. */
async function recorded(t: {mock: {method: typeof import("node:test").mock.method}}, act: () => Promise<void> | void) {
    t.mock.method(console, "warn", nothing);
    let trace: TraceDoc | null = null;
    await startRecording(false, (doc) => void (trace = doc));
    try {
        await act();
    } finally {
        await stopRecording();
        st().reset();
    }
    const events = trace!.events;
    return {
        actions: events.flatMap((e) => (e.kind === "action" ? [`${e.state}: ${e.label}`] : [])),
        notes: events.flatMap((e) => (e.kind === "note" ? [e.text] : [])),
    };
}

test("a step, its undo and its redo are each said once", async (t) => {
    const {actions, notes} = await recorded(t, () => {
        st().record(step("hide 1 object"));
        st().undo();
        st().redo();
        st().record(step("hide 1 object"));
    });
    assert.deepEqual(actions, ["done: hide 1 object", "undone: undo: hide 1 object", "done: redo: hide 1 object", "done: hide 1 object"]);
    assert.deepEqual(notes, []);
});

for (const how of ["at once", "later"] as const) {
    const fail = (): void | Promise<void> => {
        if (how === "later") return Promise.reject(new Error("load failed"));
        throw new Error("load failed");
    };
    for (const direction of ["undo", "redo"] as const) {
        test(`${direction} that fails ${how}, and is skipped when it fails again, is no action`, async (t) => {
            // (what was there before the recording began)
            const stack = [step("far"), {label: "near", undo: fail, redo: fail}];
            useViewerHistoryStore.setState(direction === "undo" ? {past: stack} : {past: [step("earlier")], future: stack});
            const {actions, notes} = await recorded(t, async () => {
                for (let i = 0; i < 2; i++) {
                    st()[direction]();
                    await st().pending;
                }
                assert.deepEqual((direction === "undo" ? st().past : st().future).map((e) => e.label), ["far"], "skipped");
            });
            assert.deepEqual(actions, []);
            assert.deepEqual(notes, [`${direction} failed: near`, `${direction} failed: near`]);
        });
    }
}
