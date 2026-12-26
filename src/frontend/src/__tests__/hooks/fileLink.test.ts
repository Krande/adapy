import {test} from "node:test";
import assert from "node:assert/strict";

import {
    copyLinkReason,
    encodeView,
    linkCopiedNotice,
    linkOfScene,
    originsAfterListing,
    parseView,
    searchWithFileLink,
    shareUrl,
    type SourceOrigin,
} from "@/hooks/fileLink";

const A = {file: "models/a.step", scope: "user:me"};
const origin = (o: Partial<SourceOrigin> = {}): SourceOrigin => ({scope: "user:me", linkable: true, listed: true, ...o});

test("file link: the model on top, else the last loaded stored file still in the scene", () => {
    const origins = new Map([
        ["models/a.step", origin()],
        ["b.glb", origin({scope: "project:p"})],
        ["dropped.glb", origin({linkable: false, listed: false})],
    ]);
    assert.deepEqual(linkOfScene(["models/a.step"], "models/a.step", origins), A);
    assert.deepEqual(linkOfScene(["models/a.step", "b.glb"], "b.glb", origins), {file: "b.glb", scope: "project:p"});
    assert.deepEqual(linkOfScene(["b.glb", "models/a.step"], "b.glb", origins), {file: "b.glb", scope: "project:p"});
    assert.deepEqual(linkOfScene(["models/a.step", "dropped.glb"], "dropped.glb", origins), A, "a file from disk has no link of its own");
    assert.equal(linkOfScene(["dropped.glb"], "dropped.glb", origins), null);
    assert.equal(linkOfScene([], null, origins), null);
});

test("file link: a listing makes its own scope's files linkable, and takes the link of a deleted one", () => {
    const origins = new Map([
        ["a", origin({linkable: false, listed: false})],
        ["gone", origin()],
        ["other", origin({scope: "project:p"})],
        ["linked", origin({listed: false})],
    ]);
    const next = originsAfterListing(origins, "user:me", new Set(["a"]));
    assert.equal(next.get("a")?.linkable, true);
    assert.equal(next.get("gone")?.linkable, false);
    assert.equal(next.get("other")?.linkable, true, "another scope's listing says nothing of it");
    assert.equal(next.get("linked")?.linkable, true, "a link opened it though no listing has it");
});

test("file link: the query keeps the other params, and ?derived= only for the file it came with", () => {
    assert.equal(
        searchWithFileLink("?mode=build&derived=_derived/x.glb&ui=demo", A),
        "?mode=build&ui=demo&file=models%2Fa.step&scope=user%3Ame",
    );
    assert.equal(searchWithFileLink("?file=x&derived=y", {file: "x", scope: "shared", derived: "y"}), "?file=x&derived=y&scope=shared");
    assert.equal(searchWithFileLink("?file=a&scope=user%3Ame", null), "");
    assert.equal(searchWithFileLink("?file=a&mode=build", null), "?mode=build");
    // Nothing to change: not one character is.
    assert.equal(searchWithFileLink("?scope=user:me&plugins&file=models/a.step", A), "?scope=user:me&plugins&file=models/a.step");
    assert.equal(searchWithFileLink("?plugins&grid=0.5", null), "?plugins&grid=0.5");
});

test("view: nine short numbers there and back; anything else is no camera", () => {
    const view = {position: [1234567.891, -2.5, 0.1 + 0.2], target: [0, 0, 1], up: [0, 0, 1]} as Parameters<typeof encodeView>[0];
    const raw = encodeView(view);
    assert.equal(raw, "1234568,-2.5,0.3,0,0,1,0,0,1");
    assert.deepEqual(parseView(raw), {position: [1234568, -2.5, 0.3], target: [0, 0, 1], up: [0, 0, 1]});
    for (const bad of [null, "", "1,2,3", "1,2,3,4,5,6,7,8,x", "1,2,3,4,5,6,7,8,", "0,0,0,0,0,0,0,0,1", "1,0,0,0,0,0,0,0,0", "Infinity,0,0,0,0,0,0,0,1"])
        assert.equal(parseView(bad), null, String(bad));
});

test("share URL: the file, its scope and the camera, with the page's other params", () => {
    assert.equal(
        shareUrl("https://viewer.example/app/?mode=build#x", A),
        "https://viewer.example/app/?mode=build&file=models%2Fa.step&scope=user%3Ame#x",
    );
    const view = {position: [1, 2, 3], target: [0, 0, 0], up: [0, 0, 1]} as Parameters<typeof encodeView>[0];
    const url = new URL(shareUrl("https://viewer.example/?view=old", A, view)!);
    assert.deepEqual(parseView(url.searchParams.get("view")), view);
    assert.equal(shareUrl("https://viewer.example/", null), null);
});

test("share URL: nothing secret goes with it", () => {
    const secret = ["ada_token", "access_token", "code", "state", "session_state", "sig", "X-Amz-Signature", "X-Goog-Credential", "x-ms-date", "ticket", "apiKey", "password"];
    const q = secret.map((k) => `${k}=S3CRET`).join("&");
    const url = shareUrl(`https://me:S3CRET@viewer.example/?${q}&ui=demo&preset=wide&plugins=a#access_token=S3CRET`, A)!;
    assert.doesNotMatch(url, /S3CRET/);
    assert.equal(url, "https://viewer.example/?ui=demo&preset=wide&plugins=a&file=models%2Fa.step&scope=user%3Ame");
});

test("copy link: disabled with a reason without a server or a stored file", () => {
    assert.match(copyLinkReason(false, true) ?? "", /server/);
    assert.match(copyLinkReason(true, false) ?? "", /storage/);
    assert.equal(copyLinkReason(true, true), null);
});

test("copied notice: only a link into one's own storage says that it works for nobody else", () => {
    const own = "Link copied. The file is in your own storage, so the link works only for you.";
    assert.equal(linkCopiedNotice({file: "a.step", scope: "user:me"}), own);
    for (const scope of ["shared", "project:p", "project:user", "corpus:c", "providers"])
        assert.equal(linkCopiedNotice({file: "a.step", scope}), "Link copied", scope);
});
