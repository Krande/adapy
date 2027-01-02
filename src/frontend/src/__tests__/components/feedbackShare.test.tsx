// Sharing a model with a feedback report: the box is off until it is pressed, for that report and that
// model alone; what is sent; the upload's progress, failure, cancel and retry; and stopping it.

import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const {fire, settle} = await import("../fixtures/miniFocus");
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
Object.assign(globalThis.window as object, {COMMS_MODE: "rest", innerWidth: 390, innerHeight: 844, devicePixelRatio: 2});
const {default: FeedbackPanel} = await import("@/components/feedback/FeedbackPanel");
const {resetFileUrlSync, startFileUrlSync} = await import("@/hooks/fileUrlSync");
const {setDialogHost} = await import("@/plugins/dialogs");
const {capabilities} = await import("@/services/capabilities");
const {useModelState} = await import("@/state/modelState");
const {useNoticeToastStore} = await import("@/state/noticeToast");
const {useScopeStore} = await import("@/state/scopeStore");
const {useServerInfoStore} = await import("@/state/serverInfoStore");
const {createDraftKeeper} = await import("@/utils/feedback/draftKeeper");
const {createDraftStore, useFeedbackConfig, useFeedbackDraft} = await import("@/utils/feedback/draftStore");
const {followOpenedModels} = await import("@/utils/feedback/openModels");
const {CATEGORIES} = await import("@/utils/feedback/feedbackModel");
const {useFeedbackSend} = await import("@/utils/feedback/sendFeedback");
const {useListedSizes, useSharedFiles} = await import("@/utils/feedback/shareChoice");
const {resetShareJobs, startSharing, useShareJobs} = await import("@/utils/feedback/shareUploads");
const {forgetLocalSource, markLocalSource} = await import("@/utils/groups/localSources");

const MIB = 1024 ** 2;
const SHARE = {enabled: true, reason: null, max_bytes: 2 * 1024 ** 3, max_files: 10, upload: "stream" as const, kept_days: {after_closing: 30, at_most: 180}};
const REPORT = "0123abcd-ffff";
const MINE = {kind: "user" as const, id: "me", name: "Personal"};

// ── A stand-in server ──

type Json = Record<string, unknown>;
let posts: Json[] = [];
let calls: string[] = [];
let answers: Json[] | undefined;
let shares: Json;
let logItems: Json[] = [];
let completed: [number, unknown];
let shareStatus = 200;
let sendStatus = 201;
globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
    const [u, method] = [String(url), init?.method ?? "GET"];
    calls.push(`${method} ${u.replace(/^.*\/api\//, "")}`);
    let body: unknown = {};
    let status = 200;
    if (u.endsWith("/feedback") && method === "POST") {
        posts.push(JSON.parse(String(init?.body)));
        body = {id: REPORT, ...(answers ? {share: answers} : {})};
        status = sendStatus;
    } else if (u.endsWith("/share")) {
        if (method === "DELETE") shares = {...shares, shared: false, files_shared: 0, files_waiting: 0, ended_at: "2026-01-03T10:00:00Z", ended_by: "reporter", end_reason: "withdrawn", deleted: true};
        [status, body] = [shareStatus, shares];
    } else if (u.endsWith("/complete")) [status, body] = completed;
    else if (u.includes("/feedback/mine")) body = {items: logItems, all: false, configured: true};
    return new Response(JSON.stringify(body), {status, headers: {"Content-Type": "application/json"}});
}) as typeof fetch;
const FILE = {id: "f1", model: 0, name: "desk.glb", size: 2048, state: "shared", reason: null, opens: "viewer"};
const SUMMARY = {shared: true, files_shared: 1, files_waiting: 0, expires_at: "2099-01-01T00:00:00Z", ended_at: null, ended_by: null, end_reason: null, deleted: false, opened: {count: 0, last_at: null}};

/** The uploads, settled by the test. */
class Xhr {
    static all: Xhr[] = [];
    upload: {onprogress?: (e: {loaded: number}) => void} = {};
    onload?: () => void;
    onerror?: () => void;
    onabort?: () => void;
    status = 0;
    responseText = "";
    url = "";
    headers: Record<string, string> = {};
    body: unknown;
    open(_method: string, url: string) {
        this.url = url;
    }
    setRequestHeader(k: string, v: string) {
        this.headers[k] = v;
    }
    send(body: unknown) {
        this.body = body;
        Xhr.all.push(this);
    }
    abort() {
        this.onabort?.();
    }
    async answer(status: number, body: unknown = {}) {
        this.status = status;
        this.responseText = JSON.stringify(body);
        await act(async () => this.onload?.());
        await settle();
    }
}
(globalThis as Json).XMLHttpRequest = Xhr;

(globalThis as Json).FileReader = class {
    result: string | null = null;
    onload: (() => void) | null = null;
    readAsDataURL(b: Blob) {
        void b.arrayBuffer().then((a) => {
            this.result = `data:${b.type};base64,${Buffer.from(a).toString("base64")}`;
            this.onload?.();
        });
    }
};

// ── The panel ──

let root: ReturnType<typeof createRoot> | null = null;
let offs: (() => void)[] = [];
let asked: {title: string; body?: unknown}[] = [];
const files = capabilities.files as unknown as Record<string, unknown>;
const {listFiles} = files;
const all = (sel: string) => dom.miniDocument.body.querySelectorAll(sel);
const one = (sel: string) => all(sel)[0] ?? assert.fail(`no ${sel}`);
const click = (sel: string) => fire(one(sel), "onClick");
const press = (label: string) => fire(all("button").find((b) => b.textContent.trim() === label) ?? assert.fail(`no button ${label}`), "onClick");
const line = () => one("[data-feedback-about-line]").textContent.replace(/^[▸▾]/, "");
const box = (i = 0) => one(`[data-share-model="${i}"]`) as unknown as {checked: boolean} & ReturnType<typeof one>;
const off = (i = 0) => box(i).hasAttribute("disabled");
const check = (on: boolean, i = 0) => fire(box(i), "onChange", {target: {checked: on}});
const why = () => all("[data-share-why]").map((e) => e.textContent);
const draft = () => useFeedbackDraft.getState();
const show = (...names: string[]) => act(async () => useModelState.setState({loadedSourceNames: new Set(names), loadedSourceName: names.at(-1) ?? null}));
const config = (share: object | undefined) => useFeedbackConfig.setState({config: {enabled: true, notes_to_tracker: false, share: share as never}, failed: false});
const job = () => useShareJobs.getState().jobs[0];

async function openPanel(tab?: "log") {
    root = createRoot(dom.container() as unknown as Element);
    await act(async () => root!.render(<FeedbackPanel onClose={() => {}} tab={tab} />));
    await settle();
}
async function closePanel() {
    await act(async () => root?.unmount());
    root = null;
}
async function unfolded() {
    await openPanel();
    await click("[data-feedback-about-line]");
    await settle();
}
async function send(): Promise<Json> {
    const before = posts.length;
    await act(async () => draft().set({category: "question", summary: "A made-up title", notes: "How is it meant to look?"}));
    await press("Send");
    for (let i = 0; i < 500 && (posts.length === before || useFeedbackSend.getState().state.phase === "sending"); i++) await settle(20);
    return posts[before];
}
function openFromDisk(size = 2048) {
    const file = new File([new Uint8Array(size)], "desk.glb");
    markLocalSource("desk.glb", size, file);
    return file;
}
/** Send a report that shares a file from disk; the server takes it as `via` says. */
async function sendFromDisk(upload: Json = {via: "stream", method: "PUT", url: "/api/x", expires_in: 7200}) {
    const file = openFromDisk();
    await show("desk.glb");
    answers = [{model: 0, id: "f1", state: "uploading", reason: null, upload}];
    await unfolded();
    await check(true);
    const body = await send();
    await settle();
    return {file, body};
}

beforeEach(async () => {
    posts = [];
    calls = [];
    asked = [];
    logItems = [];
    answers = undefined;
    shares = {...SUMMARY, files: [FILE]};
    shareStatus = 200;
    sendStatus = 201;
    completed = [200, {...FILE, state: "copying"}];
    Xhr.all = [];
    resetFileUrlSync();
    resetShareJobs();
    await show();
    useServerInfoStore.setState({serverFileObjects: ["parts/bracket.glb", "parts/arm.glb"].map((name) => ({name, lastModified: "2026-01-01T00:00:00Z"})) as never});
    useScopeStore.setState({current: MINE, available: [MINE]});
    offs = [startFileUrlSync(), followOpenedModels(), setDialogHost({confirm: async (o) => (asked.push(o), true)})];
    files.listFiles = async () => [
        {key: "parts/bracket.glb", size: 3 * MIB},
        {key: "parts/arm.glb", size: MIB},
    ];
    useListedSizes.setState({sizes: {}});
    useNoticeToastStore.setState({message: null});
    useFeedbackSend.setState({state: {phase: "idle"}});
    config(SHARE);
    draft().reset();
});
afterEach(async () => {
    await closePanel();
    for (const off of offs) off();
    Object.assign(files, {listFiles});
    forgetLocalSource("desk.glb");
});

test("the box is off, says the file and its size, who reads the copy and how long it is kept", async () => {
    await show("parts/bracket.glb");
    await unfolded();
    assert.deepEqual([box().checked, off()], [false, false]);
    assert.match(one("[data-feedback-model] label").textContent, /Share this model with the developers \(bracket\.glb, 3 MB\)/);
    const terms = one("[data-share-terms]").textContent;
    for (const words of ["administrators of this server", "30 days after the issue is closed", "after 180 days", "My feedback"]) assert.ok(terms.includes(words), words);
    assert.equal(line(), "Model: bracket.glb, with the view");
    // Numbers the server doesn't give aren't made up.
    await act(async () => config({...SHARE, kept_days: undefined}));
    assert.ok(!/\d/.test(one("[data-share-terms]").textContent));
});

test("without the tick nothing of sharing is sent; with it the model's place in the list", async () => {
    await show("parts/arm.glb", "parts/bracket.glb");
    await unfolded();
    assert.ok(!("share" in (await send())));
    await press("Send more");
    answers = [{model: 1, id: "f2", state: "copying", reason: null, upload: null}];
    await click("[data-feedback-about-line]");
    // Off again for the next report.
    assert.equal(box(1).checked, false);
    await check(true, 1);
    assert.equal(line(), "Model: bracket.glb and 1 more, with the view, 1 shared");
    const body = await send();
    assert.deepEqual(body.share, [{model: 1}]);
    assert.equal((body.models as Json[])[1].path, "parts/arm.glb");
    await press("Send more");
    assert.deepEqual([line(), draft().shared], ["Model: bracket.glb and 1 more, with the view", []]);
});

test("the builder's model takes no place in the list that is counted", async () => {
    const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
    const {shareWishes} = await import("@/utils/feedback/shareChoice");
    await show("parts/bracket.glb");
    await act(async () => useCellBuilderStore.setState({active: {modelId: "m1", name: "Study"}} as never));
    try {
        await unfolded();
        assert.deepEqual(why(), ["It is not a file."]);
        assert.deepEqual([off(0), off(1)], [false, true]);
    } finally {
        await act(async () => useCellBuilderStore.setState({active: null} as never));
    }
    const [a, b] = ["a.glb", "b.glb"].map((path) => ({kind: "stored" as const, path, scope: "shared"}));
    assert.deepEqual(shareWishes([a, b], [b]), [{model: 1}]);
});

/** Desk.glb as the draft names it after a reload, picked again: 4096 bytes. */
async function pickedAgain(): Promise<File> {
    const ref = {kind: "local" as const, path: "desk.glb", claimed: {size: 2048}};
    await act(async () => draft().set({about: {models: [ref], out: [], leaveOut: false}, shared: [ref]}));
    await unfolded();
    const file = new File([new Uint8Array(4096)], "desk.glb");
    await fire(one("[data-share-file]"), "onChange", {target: {files: [file], value: ""}});
    assert.match(one("[data-feedback-model] label").textContent, /desk\.glb, 4 KB/);
    return file;
}
const sizes = () => [one("[data-feedback-model] label").textContent.match(/desk\.glb, ([^)]+)\)/)?.[1], one("[data-feedback-model] p").textContent.split(" · ")[1].split(",")[0].replace(".0 ", " ")];
/** Send, and what goes: the size announced and the file uploaded. */
async function sentFile(): Promise<[unknown, unknown]> {
    answers = [{model: 0, id: "f1", state: "uploading", reason: null, upload: {via: "stream", method: "PUT", url: "/api/x", expires_in: 7200}}];
    const body = await send();
    await settle();
    return [(body.share as Json[])[0].size, Xhr.all.at(-1)?.body];
}

for (const [how, drop] of [
    ["unticked", () => check(false)],
    ["taken out", async () => (await click('[data-take-out="0"]'), await click("[data-follow]"))],
    ["left out", async () => (await click("[data-leave-out]"), await click("[data-put-back]"))],
] as const) {
    test(`a file picked again and ${how}: another of its name, opened and ticked, is the one that is shown and sent`, async () => {
        await pickedAgain();
        await drop();
        const b = openFromDisk(3072);
        await show("desk.glb");
        await check(true);
        const shown = sizes();
        const [size, file] = await sentFile();
        assert.deepEqual([shown, size, file === b], [["3 KB", "3 KB"], 3072, true]);
    });
}

test("a ticked file is the one that was open then, whatever is opened under its name later", async () => {
    // (of the same size too: nothing on the page tells the two apart)
    for (const later of [2048, 3072]) {
        const a = openFromDisk();
        await show("desk.glb");
        await unfolded();
        await check(true);
        const b = openFromDisk(later);
        await show();
        await show("desk.glb");
        const shown = [box().checked, sizes(), all("[data-share-pick]").length];
        assert.deepEqual(shown, [true, ["2 KB", "2 KB"], 0]);
        const [size, file] = await sentFile();
        assert.deepEqual([size, file === a, file === b], [2048, true, false]);
        await press("Send more");
        resetShareJobs();
        await closePanel();
    }
});

test("a file that could not be opened is not the one that is shared under its name", async () => {
    const {openLocalFiles} = await import("@/utils/scene/handlers/open_local_file");
    const {localSourceFile} = await import("@/utils/groups/localSources");
    const a = openFromDisk();
    await show("desk.glb");
    const {createObjectURL} = URL;
    offs.push(() => void (URL.createObjectURL = createObjectURL));
    URL.createObjectURL = () => {
        throw new Error("not a model");
    };
    offs.push(setDialogHost({confirm: async () => false, alert: async (o: {title: string}) => void asked.push(o)} as never));
    await act(async () => openLocalFiles([new File([new Uint8Array(3072)], "desk.glb")], {placement: "add"}));
    assert.match(asked[0]?.title ?? "it was opened", /Could not open desk\.glb/);
    assert.equal(localSourceFile("desk.glb"), a);
});

test("a draft reset or restored without the tick keeps no file", async () => {
    openFromDisk();
    await show("desk.glb");
    for (const drop of [() => draft().reset(), () => useFeedbackDraft.setState({about: null, shared: []})]) {
        await unfolded();
        await check(true);
        assert.equal(Object.keys(useSharedFiles.getState().files).length, 1);
        await act(async () => drop());
        assert.deepEqual(useSharedFiles.getState().files, {});
        await closePanel();
    }
});

test("taken out, left out or following what is open again: not shared, also when it comes back", async () => {
    await show("parts/bracket.glb");
    await unfolded();
    await check(true);
    assert.equal(line(), "Model: bracket.glb, with the view, shared");
    // Opened later: no part of it.
    await show("parts/bracket.glb", "parts/arm.glb");
    assert.equal(all("[data-share-model]").length, 1);
    await click('[data-take-out="0"]');
    assert.deepEqual(draft().shared, []);
    await click("[data-follow]");
    assert.deepEqual([box(0).checked, box(1).checked], [false, false]);
    await check(true, 1);
    await click("[data-leave-out]");
    assert.equal(line(), "Model and view left out");
    await click("[data-put-back]");
    assert.deepEqual([box(0).checked, box(1).checked], [false, false]);
    assert.ok(!("share" in (await send())));
});

test("a model put in the place of another loses the tick it had", async () => {
    await show("parts/arm.glb", "parts/bracket.glb");
    await unfolded();
    await check(true, 0);
    await check(true, 1);
    // The first becomes the second, which is ticked already.
    await click('[data-change-file="0"]');
    await settle();
    await fire(all("[data-picker-file]").find((b) => b.textContent === "parts/arm.glb")!, "onClick");
    assert.deepEqual([all("[data-share-model]").length, box().checked, draft().shared], [1, false, []]);
});

test("who can read the copy is said before the first box", async () => {
    await show("parts/bracket.glb");
    await unfolded();
    const html = all("[data-share-terms], [data-share-model]");
    assert.deepEqual(html.map((e) => e.hasAttribute("data-share-terms")), [true, false]);
    assert.equal(box().getAttribute("aria-describedby"), one("[data-share-terms]").id);
});

test("another file in its place isn't shared", async () => {
    await show("parts/bracket.glb");
    await unfolded();
    await check(true);
    await click('[data-change-file="0"]');
    await settle();
    await fire(all("[data-picker-file]").find((b) => b.textContent === "parts/arm.glb")!, "onClick");
    assert.equal(box().checked, false);
    assert.ok(!line().includes("shared"));
});

test("why it can't be shared: said beside the box, and no box when it is switched off", async () => {
    await show("parts/bracket.glb");
    await unfolded();
    const now = async (share: object | undefined) => (await act(async () => config(share)), {why: why(), boxes: all("[data-share-model]").length});
    assert.deepEqual(await now({enabled: false, reason: "off"}), {why: [], boxes: 0});
    assert.deepEqual(await now(undefined), {why: [], boxes: 0});
    assert.deepEqual(await now({...SHARE, enabled: false, reason: "full"}), {why: ["The server's storage for shared models is full."], boxes: 1});
    assert.deepEqual([off(), box().getAttribute("aria-describedby")], [true, all("[data-share-why]")[0].id]);
    assert.deepEqual((await now({...SHARE, max_bytes: 2 * MIB})).why, ["It is larger than the limit of 2 MB."]);
    await now(SHARE);
    await show("made here");
    assert.deepEqual(why(), ["It is not a file."]);
    const {whyNotShared} = await import("@/utils/feedback/shareChoice");
    const [a, b, odd] = ["a.glb", "b.glb", "a.odd"].map((path) => ({kind: "stored" as const, path, scope: "shared", claimed: {size: 3}}));
    const size = (r: {claimed?: {size?: number}}) => r.claimed?.size ?? null;
    assert.equal(whyNotShared(odd, [], SHARE, size), "The server doesn't take .odd files.");
    assert.equal(whyNotShared(b, [a], {...SHARE, max_files: 1}, size), "At most 1 file can be shared with one report.");
    assert.equal(whyNotShared(b, [a], {...SHARE, max_bytes: 5}, size), "Together with the others it is over the limit of 5 B for one report.");
});

test("ticked, then switched off by the admin: the form says that it isn't shared", async () => {
    await show("parts/bracket.glb");
    await unfolded();
    await check(true);
    await act(async () => config({enabled: false, reason: "off"}));
    assert.match(one("[data-share-refused]").textContent, /bracket\.glb won't be shared\. Sharing is switched off/);
    assert.ok(!line().includes("shared"));
    assert.ok(!("share" in (await send())));
});

test("a file from disk: the report goes first, then the bytes, with their progress", async () => {
    const {file, body} = await sendFromDisk();
    assert.deepEqual(body.share, [{model: 0, size: 2048}]);
    assert.ok(!JSON.stringify(body).includes("base64"));
    assert.ok(one("[data-feedback-sent]"));
    assert.deepEqual([Xhr.all.length, Xhr.all[0].body, Xhr.all[0].url.endsWith(`/feedback/${REPORT}/share/files/f1`)], [1, file, true]);
    await act(async () => Xhr.all[0].upload.onprogress!({loaded: 512}));
    assert.equal(one('[role="progressbar"]').getAttribute("aria-valuenow"), "25");
    assert.match(one("[data-share-jobs]").textContent, /512 B of 2 KB/);
    await Xhr.all[0].answer(200, FILE);
    assert.match(one("[data-share-jobs]").textContent, /desk\.glb is shared/);
});

const TRACE = {format: "ada.viewer/feedback-trace@1" as const, started_at: "", duration_ms: 1000, truncated: false, scene: null, env: {}, device: {}, events: []};
const VIDEO = new Blob(["v"], {type: "video/webm"});

for (const {id: category} of CATEGORIES.filter((c) => c.id !== "bug")) {
    for (const failsFirst of [false, true]) {
        test(`${category}: a recording and a shared model go together, once each${failsFirst ? ", also when sending fails first" : ""}`, async () => {
            const file = openFromDisk();
            await show("desk.glb");
            answers = [{model: 0, id: "f1", state: "uploading", reason: null, upload: {via: "stream", method: "PUT", url: "/api/x", expires_in: 7200}}];
            await unfolded();
            await check(true);
            await act(async () => draft().set({category, summary: "A made-up title", notes: "How is it meant to look?", trace: TRACE, video: VIDEO, recordingNote: "A note"}));
            const sent = async (label: string) => {
                await press(label);
                for (let i = 0; i < 500 && useFeedbackSend.getState().state.phase === "sending"; i++) await settle(20);
                await settle();
            };
            if (failsFirst) {
                sendStatus = 500;
                await sent("Send");
                assert.equal(useFeedbackSend.getState().state.phase, "failed");
                assert.deepEqual([Xhr.all.length, draft().trace, draft().video, draft().shared.length, box().checked], [0, TRACE, VIDEO, 1, true]);
                sendStatus = 201;
            }
            await sent(failsFirst ? "Retry" : "Send");
            assert.equal(posts.length, failsFirst ? 2 : 1);
            const body = posts.at(-1)!;
            assert.deepEqual([body.category, body.video, body.share], [category, "data:video/webm;base64,dg==", [{model: 0, size: 2048}]]);
            assert.equal(JSON.parse(String(body.trace)).format, TRACE.format);
            assert.deepEqual([Xhr.all.length, Xhr.all[0].body === file], [1, true]);
            const {summary, notes, trace, video, recordingNote, about, shared, changed} = draft();
            assert.deepEqual([summary, notes, trace, video, recordingNote, about, shared, changed], ["", "", null, null, null, null, [], {}]);
            await Xhr.all[0].answer(200, FILE);
            assert.deepEqual([Xhr.all.length, job().state], [1, "shared"]);
        });
    }
}

test("changing the category keeps the recording and the tick", async () => {
    await show("parts/bracket.glb");
    await unfolded();
    await check(true);
    await act(async () => draft().set({trace: TRACE, video: VIDEO}));
    for (const {id} of [...CATEGORIES.slice(1), CATEGORIES[0]]) {
        await fire(one(`input[value="${id}"]`), "onChange");
        assert.deepEqual([draft().category, box().checked, draft().shared.length, draft().trace, draft().video], [id, true, 1, TRACE, VIDEO]);
        assert.match(one("[data-feedback-recording]").textContent, /^Recorded.*\+ screen video/);
    }
});

test("by link: without the sign-in, then completed and waited for; through the server when the link fails", async () => {
    const link = {via: "direct", method: "PUT", url: "https://store.example/x?signature=1", expires_in: 900, complete: "/api/x/complete"};
    await sendFromDisk(link);
    assert.deepEqual([Xhr.all[0].url, Xhr.all[0].headers], [link.url, {}]);
    await Xhr.all[0].answer(200);
    assert.ok(calls.includes(`POST feedback/${REPORT}/share/files/f1/complete`));
    assert.equal(job().state, "copying");
    for (let i = 0; i < 100 && job().state === "copying"; i++) await settle(50);
    assert.equal(job().state, "shared");
    await closePanel();
    resetShareJobs();
    useFeedbackSend.setState({state: {phase: "idle"}});
    Xhr.all = [];
    await sendFromDisk(link);
    await act(async () => Xhr.all[0].onerror!());
    await settle();
    assert.ok(Xhr.all[1].url.endsWith("/share/files/f1"));
});

test("a broken upload: the report is sent, the page says the model isn't shared, and it can be tried again", async () => {
    await sendFromDisk();
    waiting();
    await act(async () => Xhr.all[0].onerror!());
    await settle();
    assert.ok(one("[data-feedback-sent]"));
    assert.match(one("[data-share-job]").textContent, /desk\.glb isn't shared\. The upload did not get through\. The report was sent\./);
    await click("[data-share-retry]");
    await settle();
    assert.equal(Xhr.all.length, 2);
    // Too large is final.
    await Xhr.all[1].answer(413, {...FILE, state: "failed", reason: "too_large"});
    assert.match(one("[data-share-job]").textContent, /larger than the limit/);
    assert.equal(all("[data-share-retry]").length, 0);
});

/** The server still waits for the file, or has it in this state. */
const waiting = (over: Json = {}, share: Json = {}) => void (shares = {...SUMMARY, files_shared: 0, files_waiting: 1, files: [{...FILE, state: "uploading", opens: null, ...over}], ...share});
const NO = {...FILE, state: "failed", opens: null};
const OVER = {ended_at: "2026-01-03T10:00:00Z"};
for (const [what, status, body, state, words, before] of [
    ["too large", 413, {...NO, reason: "too_large"}, "failed", /larger than the limit/],
    ["too large, with the reason of the body", 413, {...NO, reason: "full"}, "failed", /storage for shared models is full/],
    ["too large, said by a proxy", 413, "<html>", "failed", /larger than the limit/],
    ["the sharing stopped, the file given up", 410, {...NO, reason: "timed_out"}, "failed", /sharing was stopped/],
    ["the sharing stopped", 410, {detail: "over"}, "failed", /sharing was stopped/],
    ["the sharing stopped after the file was there", 410, {...FILE, opens: null}, "failed", /sharing was stopped/],
    ["given up already", 409, {...NO, reason: "timed_out"}, "failed", /did not arrive in time/],
    ["empty", 409, {...NO, reason: "not_a_file"}, "failed", /The file is empty/],
    ["given up already, not said why", 409, {detail: "over"}, "failed", /did not arrive in time/, () => waiting({state: "failed", reason: "timed_out"})],
    ["there already", 409, {detail: "over"}, "shared", /is shared/, () => waiting({state: "shared"})],
    ["let go of since", 409, {detail: "under way"}, "broken", /could not take the upload/],
    ["no such upload", 404, {detail: "no"}, "failed", /could not take it/],
    ["broken off on the server", 400, {detail: "send it again"}, "broken", /could not take the upload/, () => waiting({state: "copying"})],
    ["storage failed for good", 503, {...NO, reason: "storage_error"}, "failed", /could not store it/],
    ["storage failed, still waited for", 503, {...FILE, state: "uploading", opens: null}, "broken", /could not take the upload/],
    ["not settled yet", 503, {...FILE, state: "copying", opens: null}, "copying", /being checked on the server/],
    ["under way", 409, {detail: "under way"}, "copying", /being checked on the server/, () => waiting({state: "copying"})],
    ["a proxy's fault, and no answer after it", 502, "<html>", "copying", /being checked on the server/, () => void (shareStatus = 503)],
    ["a proxy's fault", 502, "<html>", "broken", /could not take the upload/],
    ["a proxy's fault, the sharing over", 502, "<html>", "failed", /sharing was stopped/, () => waiting({}, OVER)],
] as [string, number, unknown, string, RegExp, (() => void)?][]) {
    test(`the upload is answered ${status} (${what}): ${state === "broken" ? "it can be tried again" : `it is ${state}`}`, async () => {
        await sendFromDisk();
        waiting();
        before?.();
        await Xhr.all[0].answer(status, body);
        await settle(20);
        assert.equal(job().state, state);
        assert.match(one("[data-share-job]").textContent, words);
        assert.equal(all("[data-share-retry]").length, state === "broken" ? 1 : 0);
    });
}

for (const [status, body, words] of [
    [413, {...NO, reason: "too_large"}, /larger than the limit/],
    [409, {...NO, reason: "timed_out"}, /did not arrive in time/],
    [503, {...NO, reason: "storage_error"}, /could not store it/],
    [410, {detail: "over"}, /sharing was stopped/],
] as const) {
    test(`by link: a refusal (${status}) when it is completed is the end, and the file isn't sent a second time`, async () => {
        completed = [status, body];
        await sendFromDisk({via: "direct", method: "PUT", url: "https://store.example/x", expires_in: 900});
        await Xhr.all[0].answer(200);
        await settle(20);
        assert.deepEqual([job().state, Xhr.all.length], ["failed", 1]);
        assert.match(one("[data-share-job]").textContent, words);
    });
}

/** Until the server is asked again and the job is `state`. */
const until = async (state: string) => {
    for (let i = 0; i < 100 && job().state !== state; i++) await settle(50);
    assert.equal(job().state, state);
};

test("503, not settled yet: the server is asked until the file is shared", async () => {
    await sendFromDisk();
    waiting({state: "copying"});
    await Xhr.all[0].answer(503, {...FILE, state: "copying", opens: null});
    await settle(20);
    assert.equal(all("[data-share-retry]").length, 0);
    waiting({state: "shared"});
    await until("shared");
});

test("tried again right after a cancel: refused while the server holds the first stream, offered again once it has let go", async () => {
    await sendFromDisk();
    waiting({state: "copying"});
    await click("[data-share-cancel]");
    await settle(20);
    // At once, though the server says "copying".
    assert.match(one("[data-share-job]").textContent, /You cancelled the upload/);
    await click("[data-share-retry]");
    await settle();
    await Xhr.all[1].answer(409, {detail: "under way already"});
    await settle(20);
    assert.deepEqual([job().state, all("[data-share-retry]").length], ["copying", 0]);
    waiting();
    await until("broken");
    await click("[data-share-retry]");
    await settle();
    await Xhr.all[2].answer(200, FILE);
    assert.deepEqual([job().state, Xhr.all.length, Xhr.all[2].body instanceof File], ["shared", 3, true]);
});

test("cancelled after the last byte: the server had it all, and the page says that it is shared", async () => {
    await sendFromDisk();
    waiting({state: "copying"});
    await click("[data-share-cancel]");
    await settle(20);
    assert.equal(job().state, "broken");
    waiting({state: "shared"});
    await until("shared");
});

test("by link: what the store has not, and what comes after the link's time, goes through the server", async (t) => {
    const link = (n: number) => ({via: "direct" as const, method: "PUT", url: `https://store.example/${n}`, expires_in: 900});
    const start = [0, 1].map((model) => ({model, name: `${model}.glb`, file: new File(["x"], `${model}.glb`)}));
    completed = [409, {detail: "the file has not arrived"}];
    startSharing(REPORT, start, start.map(({model}) => ({model, id: `f${model}`, state: "uploading" as const, reason: null, upload: link(model)})) as never);
    await settle();
    await Xhr.all[0].answer(200);
    assert.deepEqual([Xhr.all[0].url, Xhr.all[1].url.endsWith("/share/files/f0")], ["https://store.example/0", true]);
    const later = Date.now() + 15 * 60_000;
    t.mock.method(Date, "now", () => later);
    await Xhr.all[1].answer(200, {...FILE, id: "f0"});
    await settle(20);
    assert.deepEqual([Xhr.all.length, Xhr.all[2].url.endsWith("/share/files/f1")], [3, true]);
});

test("Try again hours later: offered while the server waits, whatever the clock says", async (t) => {
    await sendFromDisk();
    waiting();
    await click("[data-share-cancel]");
    await settle();
    const later = Date.now() + 20 * 3600_000;
    t.mock.method(Date, "now", () => later);
    await closePanel();
    logItems = [{kind: "feedback", id: REPORT, at: "2026-01-02T10:00:00Z", title: "A made-up title", category: "question", user: null, issue: null, status: {code: "open", label: "Open", release: [], tags: []}, attachments: [], share: SUMMARY}];
    await openPanel("log");
    await settle(20);
    assert.match(one("[data-share-job]").textContent, /You cancelled the upload/);
    await click("[data-share-retry]");
    await settle();
    assert.equal(Xhr.all.length, 2);
    await click("[data-share-cancel]");
    await closePanel();
    // It has given up by the time the list is looked at again.
    waiting({state: "failed", reason: "timed_out"});
    await openPanel("log");
    await settle(20);
    assert.equal(all("[data-share-retry]").length, 0);
    assert.match(one("[data-share-job]").textContent, /did not arrive in time/);
});

test("cancelled: not shared, and the focus on Try again", async () => {
    await sendFromDisk();
    waiting();
    await click("[data-share-cancel]");
    await settle();
    assert.match(one("[data-share-job]").textContent, /You cancelled the upload/);
    assert.equal(dom.miniDocument.activeElement, one("[data-share-retry]"));
});

test("the panel closed meanwhile: the upload goes on, leaving asks first, and a failure is said", async () => {
    const heard: string[] = [];
    const w = globalThis.window as unknown as Record<string, unknown>;
    const {addEventListener, removeEventListener} = w;
    w.addEventListener = (name: string) => heard.push(`+${name}`);
    w.removeEventListener = (name: string) => heard.push(`-${name}`);
    try {
        await sendFromDisk();
        assert.ok(heard.includes("+beforeunload"));
        await closePanel();
        assert.equal(job().state, "uploading");
        waiting();
        await act(async () => Xhr.all[0].onerror!());
        await settle(50);
        assert.ok(heard.includes("-beforeunload"));
        assert.match(useNoticeToastStore.getState().message ?? "", /desk\.glb isn't shared\..*The report was sent\./);
    } finally {
        Object.assign(w, {addEventListener, removeEventListener});
    }
});

test("the draft over a reload: the tick stays, and a file from disk has to be picked again before it is sent", async () => {
    const cells = new Map<string, unknown>();
    const backend = {
        get: async (k: string) => cells.get(k),
        write: async (v: Record<string, unknown>) => Object.entries(v).forEach(([k, x]) => (x === undefined ? cells.delete(k) : cells.set(k, structuredClone(x)))),
    };
    openFromDisk();
    await show("desk.glb");
    await unfolded();
    await check(true);
    const first = createDraftStore();
    const keeper = createDraftKeeper(first, backend as never, 1);
    await keeper.setOwner("s|u1");
    first.getState().set({about: draft().about, shared: draft().shared});
    await keeper.flush();
    await closePanel();
    // The next page: neither the model nor the file is there.
    forgetLocalSource("desk.glb");
    useSharedFiles.setState({files: {}});
    await show();
    const next = createDraftStore();
    await createDraftKeeper(next, backend as never, 1).setOwner("s|u1");
    const {about, shared} = next.getState();
    assert.deepEqual(shared.map((r) => r.path), ["desk.glb"]);
    draft().set({about, shared, category: "question", summary: "A made-up title", notes: "How is it meant to look?"});
    await openPanel();
    assert.match(one("[data-share-pick]").textContent, /To share desk\.glb, pick it again/);
    assert.ok(!line().includes("shared"));
    await press("Send");
    await settle();
    assert.equal(posts.length, 0);
    assert.match(one("[data-feedback-problem]").textContent, /pick desk\.glb again, or don't share it/);
    assert.ok(one("[data-share-pick]").contains(dom.miniDocument.activeElement!));
    const pick = (name: string) => fire(one("[data-share-file]"), "onChange", {target: {files: [new File([new Uint8Array(4096)], name)], value: ""}});
    await pick("other.glb");
    assert.match(one("[data-share-pick]").textContent, /That is another file, other\.glb/);
    await pick("desk.glb");
    assert.equal(all("[data-share-pick]").length, 0);
    assert.ok(line().endsWith(", shared"));
    answers = [{model: 0, id: "f1", state: "uploading", reason: null, upload: {via: "stream", method: "PUT", url: "/x", expires_in: 7200}}];
    assert.deepEqual((await send()).share, [{model: 0, size: 4096}]);
});

test("My feedback: how often it was opened, and Stop sharing asks, deletes and says so", async () => {
    const item = (id: string, share: Json | null) => ({
        kind: "feedback", id, at: "2026-01-02T10:00:00Z", title: `Title ${id}`, category: "question", user: null, issue: null,
        status: {code: "open", label: "Open", release: [], tags: []}, attachments: [], share,
    });
    logItems = [
        item("r1", {...SUMMARY, opened: {count: 2, last_at: "2026-01-02T12:00:00Z"}}),
        item("r2", null),
        item("r3", {...SUMMARY, shared: false, ended_at: "2026-01-02T12:00:00Z", end_reason: "issue_closed", deleted: true}),
    ];
    await openPanel("log");
    const lines = () => all("[data-share-line]").map((e) => e.textContent);
    assert.equal(lines().length, 2);
    assert.match(lines()[0], /^Model shared, opened 2 times, last on .+Stop sharing$/);
    assert.match(lines()[1], /^The sharing ended on .+: the issue was closed\.$/);
    assert.equal(all("[data-stop-sharing]").length, 1);
    await click("[data-stop-sharing]");
    await settle(20);
    assert.ok(calls.includes("DELETE feedback/r1/share"));
    const said = JSON.stringify(asked[0].body);
    for (const words of ["deleted at once, also while the issue is open", "already downloaded can't be called back", "The report stays"]) assert.ok(said.includes(words), words);
    assert.match(lines()[0], /^You stopped sharing the model on /);
    assert.equal(all("[data-stop-sharing]").length, 0);
    assert.ok(one("[data-share-line]").contains(dom.miniDocument.activeElement!));
});
