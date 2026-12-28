// The address bar follows the stored file in the scene: replaced, never added to the history, and
// written once for a burst of changes.

import assert from "node:assert/strict";
import {beforeEach, mock, test} from "node:test";

await import("../fixtures/panelRealm");
const {useModelState} = await import("@/state/modelState");
const {useServerInfoStore} = await import("@/state/serverInfoStore");
const {useScopeStore} = await import("@/state/scopeStore");
const {currentFileLink, expectLinkedFile, holdAddress, linkedFileSettled, pageLinkRead, resetFileUrlSync, startFileUrlSync} = await import("@/hooks/fileUrlSync");

let writes: string[] = [];
const win = window as unknown as {location: unknown; history: unknown};

function page(search = ""): void {
    const loc = {pathname: "/app/", search, hash: "#h"};
    writes = [];
    win.location = loc;
    win.history = {
        state: {kept: true},
        replaceState(state: unknown, _t: string, url: string) {
            assert.deepEqual(state, {kept: true});
            writes.push(url);
            loc.search = url.includes("?") ? url.slice(url.indexOf("?"), url.indexOf("#")) : "";
        },
        pushState: () => assert.fail("a file must not add to the history"),
    };
}
const list = (...names: string[]) => useServerInfoStore.setState({serverFileObjects: names.map((name) => ({name})) as never});
const show = (...names: string[]) =>
    useModelState.setState({loadedSourceNames: new Set(names), loadedSourceName: names[names.length - 1] ?? null});
const settle = () => mock.timers.tick(200);

beforeEach(() => {
    mock.timers.reset();
    mock.timers.enable({apis: ["setTimeout"]});
    resetFileUrlSync();
    page();
    show();
    list();
    useScopeStore.setState({current: {kind: "user", id: "me", name: "Mine"}});
    startFileUrlSync();
    pageLinkRead();
    settle();
});

test("opening, opening another, closing it, and clearing the scene", () => {
    list("a.glb", "b.glb");
    show("a.glb");
    settle();
    assert.equal(writes.at(-1), "/app/?file=a.glb&scope=user%3Ame#h");
    show("a.glb", "b.glb");
    settle();
    assert.equal(writes.at(-1), "/app/?file=b.glb&scope=user%3Ame#h");
    show("a.glb");
    settle();
    assert.equal(writes.at(-1), "/app/?file=a.glb&scope=user%3Ame#h");
    show();
    settle();
    assert.equal(writes.at(-1), "/app/#h");
    assert.equal(writes.length, 4);
});

test("a burst is written once, and what was there already is not written", () => {
    const names = Array.from({length: 200}, (_, i) => `m${i}.glb`);
    list(...names);
    names.forEach((_, i) => show(...names.slice(0, i + 1)));
    settle();
    assert.deepEqual(writes, ["/app/?file=m199.glb&scope=user%3Ame#h"]);
    list(...names);
    settle();
    assert.equal(writes.length, 1);
});

test("a file loaded before the listing is read is linked once it is listed; one from disk never", () => {
    show("a.glb");
    settle();
    assert.deepEqual(writes, []);
    list("a.glb");
    settle();
    assert.equal(writes.length, 1);
    show("a.glb", "disk.glb");
    settle();
    assert.equal(writes.length, 1, "the address stays on the stored file");
    show("disk.glb");
    settle();
    assert.equal(writes.at(-1), "/app/#h");
});

test("a deleted file leaves the address; a scope switch does not move it", () => {
    list("a.glb");
    show("a.glb");
    settle();
    useScopeStore.setState({current: {kind: "project", id: "p", name: "P"}});
    list("other.glb");
    settle();
    assert.deepEqual(currentFileLink(), {file: "a.glb", scope: "user:me"});
    useScopeStore.setState({current: {kind: "user", id: "me", name: "Mine"}});
    list("other.glb");
    settle();
    assert.equal(writes.at(-1), "/app/#h");
});

test("a link being opened keeps the address, then it says what came of it", () => {
    page("?file=x.step&scope=project%3Ap&derived=_derived%2Fx.glb&ui=demo");
    const release = holdAddress();
    expectLinkedFile({file: "x.step", scope: "project:p", derived: "_derived/x.glb"});
    show("x.step");
    settle();
    assert.deepEqual(writes, []);
    release();
    settle();
    assert.deepEqual(writes, [], "it opened: the address was right all along");
    assert.equal(currentFileLink()?.derived, "_derived/x.glb");

    page("?file=gone.step&scope=project%3Ap&ui=demo");
    show();
    const again = holdAddress();
    settle();
    again();
    again();
    settle();
    assert.deepEqual(writes, ["/app/?ui=demo#h"], "it did not open: the address no longer says so");
});

test("a restore loading other models on top of the link's file does not take its address", () => {
    page("?file=x.glb&scope=user%3Ame");
    list("x.glb", "old.glb", "new.glb");
    const release = holdAddress();
    expectLinkedFile({file: "x.glb", scope: "user:me"});
    show("x.glb");
    show("x.glb", "old.glb");
    linkedFileSettled();
    release();
    settle();
    assert.deepEqual(writes, []);
    show("x.glb", "old.glb", "new.glb");
    settle();
    assert.equal(writes.at(-1), "/app/?file=new.glb&scope=user%3Ame#h", "the user opened another");
    show("x.glb", "old.glb");
    settle();
    assert.equal(writes.at(-1), "/app/?file=old.glb&scope=user%3Ame#h");
});
