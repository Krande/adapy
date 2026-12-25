import assert from "node:assert/strict";
import {test} from "node:test";

await import("../fixtures/panelRealm");
const {capabilities} = await import("@/services/capabilities");
const {ApiError} = await import("@/services/api/client");
const {linkProblemText, scopeReadable, whyNotOpened} = await import("@/hooks/linkedFile");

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
});
