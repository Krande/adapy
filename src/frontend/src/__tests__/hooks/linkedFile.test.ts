import assert from "node:assert/strict";
import {afterEach, test} from "node:test";

await import("../fixtures/panelRealm");
const {capabilities} = await import("@/services/capabilities");
const {ApiError} = await import("@/services/api/client");
const {linkProblemText, loadLinkedFile, scopeReadable, whyNotOpened} = await import("@/hooks/linkedFile");

const w = window as unknown as {CONVERT_ENABLED?: boolean};
afterEach(() => void delete w.CONVERT_ENABLED);

const answer = (fn: () => unknown) => {
    capabilities.files.listFiles = (async () => fn()) as never;
};
const refuse = (status: number) => () => {
    throw new ApiError("no", status);
};

test("why a linked file did not open", async () => {
    answer(() => [{key: "a.glb"}]);
    assert.equal(await whyNotOpened("shared", "a.glb"), "failed");
    assert.equal(await whyNotOpened("shared", "b.glb"), "gone");
    assert.equal(await whyNotOpened("shared", "a.glb", new ApiError("no", 403)), "refused");
    answer(refuse(403));
    assert.equal(await whyNotOpened("shared", "a.glb"), "refused");
    answer(refuse(502));
    assert.equal(await whyNotOpened("shared", "a.glb"), "failed", "a server that is away says nothing about the file");
});

test("a file that needs a conversion on a server without one", async () => {
    answer(() => [{key: "a.step"}, {key: "a.glb"}, {key: "a.sif"}]);
    assert.equal(await whyNotOpened("shared", "a.step"), "convert");
    assert.equal(await whyNotOpened("shared", "a.step", undefined, "_derived/a.ifc"), "convert");
    assert.equal(await whyNotOpened("shared", "a.step", undefined, "_derived/a.glb"), "failed");
    assert.equal(await whyNotOpened("shared", "a.glb"), "failed");
    assert.equal(await whyNotOpened("shared", "a.sif"), "failed", "a result is streamed, not converted");
    assert.equal(await whyNotOpened("shared", "b.step"), "gone");
    assert.equal(await whyNotOpened("shared", "a.step", "broken"), "failed", "it failed for another reason");
    w.CONVERT_ENABLED = true;
    assert.equal(await whyNotOpened("shared", "a.step"), "failed");
});

test("a load the user cancelled is told from one that failed", async () => {
    const {useLoadQueueStore} = await import("@/state/loadQueueStore");
    const enqueue = useLoadQueueStore.getState().enqueue;
    w.CONVERT_ENABLED = true;
    try {
        useLoadQueueStore.setState({enqueue: () => undefined});
        assert.deepEqual(await loadLinkedFile("a.step"), {ok: false, error: undefined, cancelled: true});
        useLoadQueueStore.setState({enqueue: ({name}) => useLoadQueueStore.setState({errors: [{name, message: "broken"}]})});
        assert.deepEqual(await loadLinkedFile("a.step"), {ok: false, error: "broken", cancelled: false});
        assert.deepEqual(useLoadQueueStore.getState().errors, [], "the link's own line says it");
    } finally {
        useLoadQueueStore.setState({enqueue, errors: []});
    }
});

test("whether a scope that is not in the user's list can be read", async () => {
    answer(() => []);
    assert.equal(await scopeReadable("project:p"), "yes");
    answer(refuse(403));
    assert.equal(await scopeReadable("project:p"), "no");
    answer(refuse(502));
    assert.equal(await scopeReadable("project:p"), "unknown");
});

test("the messages name the file, not its path, and what happened", () => {
    assert.match(linkProblemText("gone", "a/b/c.step", "shared"), /^c\.step is no longer in storage/);
    assert.match(linkProblemText("refused", "c.step", "shared"), /permission to open c\.step/);
    assert.match(linkProblemText("scope", "c.step", "project:p"), /project:p/);
    assert.match(linkProblemText("viewport", "a/c.step", "shared"), /^c\.step was not opened: the 3D view did not start/);
    assert.match(linkProblemText("convert", "a/c.step", "shared"), /^c\.step was not opened: .*does not convert files/);
});

test("a failed link says why, when that is known", () => {
    const said = (error?: unknown) => linkProblemText("failed", "a/c.glb", "shared", error);
    assert.equal(said(new Error("cannot read it")), "c.glb could not be opened: cannot read it.");
    assert.equal(said("cannot read it."), "c.glb could not be opened: cannot read it.");
    assert.equal(said("cannot\n read it...  "), "c.glb could not be opened: cannot read it.");
    const trace = 'Traceback (most recent call last):\n  File "a.py", line 1, in f\nValueError: no solids\n';
    assert.equal(said(trace), "c.glb could not be opened: ValueError: no solids.");
    assert.equal(said(`the conversion failed\n${trace}`), "c.glb could not be opened: the conversion failed.");
    assert.equal(said("is it a model?"), "c.glb could not be opened: is it a model?");
    for (const unknown of [undefined, "", " . ", new Error(""), {}]) {
        assert.equal(said(unknown), "c.glb could not be opened. It is still in storage: open it from there to see what is wrong.");
    }
    for (const problem of ["scope", "gone", "refused", "viewport", "convert"] as const) {
        assert.equal(linkProblemText(problem, "c.glb", "shared", "HTTP 500"), linkProblemText(problem, "c.glb", "shared"));
    }
});
