// The Scene panel's Sequences tab: a row per sequence of the scope (play, open on the timeline,
// rename, download, delete), the write rule (the shared scope is an administrator's), the names a
// sequence may have, and the step edits the tab and the timeline make (one undo step each).
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";
const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");

const {default: SequencesTab} = await import("@/components/asset_browser/SequencesTab");
const S = await import("@/state/animation/sequences");
const {deleteSteps, retimeSteps, sequenceSummary} = await import("@/state/animation/sequenceEdits");
const {SEQUENCE_FORMAT} = await import("@/state/animation/animatedSequence");
const {useScopeStore} = await import("@/state/scopeStore");
const {useMeStore} = await import("@/state/meStore");

type Doc = import("@/state/animation/animatedSequence").AnimatedSequenceDoc;

const doc = (): Doc => ({
    format: SEQUENCE_FORMAT,
    name: "Two-storey module",
    createdAt: "2026-01-01T00:00:00.000Z",
    duration: 10,
    range: null,
    camera: {name: "cam", shot: {position: [0, 0, 0], target: [0, 1, 0], fovDeg: 50}, keys: []},
    channels: {
        "builder-model": {label: "Model", initial: null, steps: [{t: 1, value: "a"}, {t: 2, value: "b"}, {t: 3, value: "c"}]},
        "builder-view": {label: "Builder view", initial: "topology", steps: [{t: 5, value: "simulation"}]},
    },
});

const stored = [
    {key: "animated-sequences/Two-storey-module.sequence.json", name: "Two-storey-module", size: 1000, lastModified: "2026-12-03T10:00:00Z"},
    {key: "animated-sequences/Pipes.sequence.json", name: "Pipes", size: 1000, lastModified: null},
];

/** The scope's sequences where this viewer keeps them without a server (the browser's storage): what
 *  the tab lists when it mounts. */
function storeLocally(entries: readonly {key: string}[], scope = "user:me"): void {
    const w = globalThis as unknown as {window?: {localStorage?: Storage}; localStorage?: Storage};
    const storage: Record<string, unknown> = {};
    const keys = entries.map((e) => `ada.viewer.sequence:${scope}:${e.key}`);
    // `Object.keys(localStorage)` is how the tab lists them: the keys are own properties.
    const text = JSON.stringify(doc());
    for (const k of keys) storage[k] = text;
    Object.defineProperties(storage, {
        getItem: {value: (k: string) => (keys.includes(k) ? text : null), enumerable: false},
        setItem: {value: () => {}, enumerable: false},
        removeItem: {value: () => {}, enumerable: false},
    });
    if (w.window) w.window.localStorage = storage as unknown as Storage;
    w.localStorage = storage as unknown as Storage;
}

/** The tab mounted (as the panel mounts it), check run on it, then unmounted. */
async function mounted(check: () => void): Promise<void> {
    const root = createRoot(dom.container() as unknown as Element);
    try {
        await act(async () => root.render(React.createElement(SequencesTab)));
        check();
    } finally {
        await act(async () => root.unmount());
    }
}
const el = (sel: string) => dom.miniDocument.querySelector(sel);

beforeEach(() => {
    S.useSequences.setState({stored: [], loaded: null, busy: null, error: null, recording: null});
    useScopeStore.setState({current: {kind: "user", id: "me", name: "Personal"}} as never);
    useMeStore.setState({isAdmin: false} as never);
});

test("a row per sequence of the scope, with play, timeline, rename, download and delete", async () => {
    storeLocally(stored);
    await mounted(() => {
        assert.equal(dom.miniDocument.querySelectorAll("[data-sequence-row]").length, 2);
        for (const label of ["Play Two-storey-module", "Edit Pipes in the timeline", "Rename Pipes", "Download Pipes", "Delete Pipes"]) {
            assert.ok(el(`[aria-label="${label}"]`), label);
        }
        assert.equal(el("[aria-label=\"Delete Pipes\"]")!.getAttribute("disabled"), null, "a personal scope is the user's to change");
        assert.ok(el("[data-sequence-record]"), "a new one is recorded from here");
        assert.ok(el("[aria-label=\"Recording smoothing\"]"), "with the camera recording's settings");
    });
});

test("in the shared scope only an administrator renames or deletes, and the button says why", async () => {
    storeLocally(stored, "shared");
    useScopeStore.setState({current: {kind: "shared", id: null, name: "Shared"}} as never);
    await mounted(() => {
        const del = el("[aria-label=\"Delete Pipes\"]")!;
        assert.notEqual(del.getAttribute("disabled"), null);
        assert.equal(del.getAttribute("title"), "Only an administrator renames or deletes the files of Shared");
    });
    useMeStore.setState({isAdmin: true} as never);
    assert.equal(S.sequenceWriteRefusal("change"), null);
});

test("whoever opens a scope saves a sequence in it, and the administrators' stores take none", () => {
    const refusals = (kind: string) => {
        useScopeStore.setState({current: {kind, id: "x", name: "Here"}} as never);
        return [S.sequenceWriteRefusal("add") === null, S.sequenceWriteRefusal("change") === null];
    };
    assert.deepEqual(refusals("user"), [true, true]);
    assert.deepEqual(refusals("shared"), [true, false]);
    assert.deepEqual(refusals("project"), [true, false]);
    assert.deepEqual(refusals("corpus"), [false, false]);
});

test("saved over somebody else's sequence, it asks for another name and is stored under that one", async () => {
    const {runtime} = await import("@/runtime/config");
    const {filesApi} = await import("@/services/api/files");
    const {answerError} = await import("@/services/api/client");
    const {setDialogHost} = await import("@/plugins/dialogs");
    const before = {rest: runtime.isRestMode, put: filesApi.putBlob, list: filesApi.listFiles};
    const files = new Map([["animated-sequences/Pipes.sequence.json", "theirs"]]);
    runtime.isRestMode = () => true;
    filesApi.putBlob = (async (_scope: string, key: string, body: Blob) => {
        const refusal = {detail: "Pipes is stored already.", code: "file_not_yours"};
        if (files.has(key)) throw answerError("putBlob", 409, "Conflict", JSON.stringify(refusal));
        files.set(key, await body.text());
    }) as never;
    filesApi.listFiles = (async () => []) as never;
    const asked: unknown[] = [];
    setDialogHost({prompt: async (o) => (asked.push([o.body, o.initial]), "Pipes/north")});
    try {
        S.loadSequence(doc(), null);
        const key = await S.saveSequenceAs("Pipes");
        assert.equal(key, "animated-sequences/Pipes-north.sequence.json");
        assert.deepEqual(asked, [["Pipes is stored already.", "Pipes-2"]]);
        assert.equal(files.get("animated-sequences/Pipes.sequence.json"), "theirs");
        assert.equal(JSON.parse(files.get(key!)!).name, "Pipes-north");
        assert.equal(S.useSequences.getState().loaded?.name, "Pipes-north");
        assert.equal(S.useSequences.getState().error, null);
    } finally {
        S.closeSequence();
        setDialogHost(null);
        runtime.isRestMode = before.rest;
        filesApi.putBlob = before.put;
        filesApi.listFiles = before.list;
    }
});

test("an empty scope says how a sequence is made", async () => {
    storeLocally([]);
    await mounted(() => assert.match(el("[data-sequences-tab]")!.textContent, /No sequences in this scope yet/));
});

test("a name must say something, have no folder, and not be another sequence's here", () => {
    S.useSequences.setState({stored});
    assert.match(S.sequenceNameRefusal("  ")!, /needs a name/);
    assert.match(S.sequenceNameRefusal("a/b")!, /no folder/);
    assert.match(S.sequenceNameRefusal("Pipes")!, /already/);
    assert.equal(S.sequenceNameRefusal("Pipes", "animated-sequences/Pipes.sequence.json"), null, "its own name, when renamed");
    assert.equal(S.sequenceNameRefusal("Fly-through"), null);
});

test("steps retimed and deleted; the sum of what a sequence holds", () => {
    const d = doc();
    const moved = retimeSteps(d, "builder-model", new Map([[0, 2.5], [2, 12]]));
    assert.deepEqual(moved.channels["builder-model"].steps.map((s) => [s.t, s.value]), [[2, "b"], [2.5, "a"], [12, "c"]]);
    assert.equal(moved.duration, 12, "lengthened to its last step");
    assert.equal(retimeSteps(d, "nope", new Map([[0, 1]])), d);
    const fewer = deleteSteps(d, "builder-model", [1]);
    assert.deepEqual(fewer.channels["builder-model"].steps.map((s) => s.value), ["a", "c"]);
    assert.deepEqual(sequenceSummary(d), {
        duration: 10,
        steps: 4,
        cameraKeys: 0,
        tracks: [{id: "builder-model", label: "Model", steps: 3}, {id: "builder-view", label: "Builder view", steps: 1}],
    });
});
