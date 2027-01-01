// Opening a stored report's models in the viewer: what would be lost is asked about first, what an earlier
// report left goes, and what is said afterwards is what happened. The files' loads are stood in for.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
Object.assign(globalThis.window as object, {COMMS_MODE: "rest"});
const {setDialogHost} = await import("@/plugins/dialogs");
const {capabilities} = await import("@/services/capabilities");
const {issueReportsApi} = await import("@/services/api/issueReports");
const {ApiError} = await import("@/services/api/client");
const {useAppearanceStore} = await import("@/state/appearanceStore");
const {useLoadQueueStore} = await import("@/state/loadQueueStore");
const {useModelState} = await import("@/state/modelState");
const {useReportedView} = await import("@/state/reportedView");
const {useSectionStore} = await import("@/state/sectionStore");
const {openReport} = await import("@/utils/feedback/openReport");
const {backToOwnLook, isLookBorrowed} = await import("@/utils/feedback/reportView");
const {forgetLocalSource, markLocalSource} = await import("@/utils/groups/localSources");
const {useScopeStore} = await import("@/state/scopeStore");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");
type ViewportApi = import("@/viewport/api/viewportApi").ViewportApi;

const ID = "00000000-0000-4000-8000-000000000001";
const api = issueReportsApi as unknown as Record<string, unknown>;
const files = capabilities.files as unknown as Record<string, unknown>;
const {get, models, share} = api;
const {listFiles} = files;
const {enqueue} = useLoadQueueStore.getState();
let asked: {title: string; body?: unknown}[] = [];
let offs: (() => void)[] = [];
/** `replaces`: as a streamed result does, which is alone in the scene once it is loaded. */
let load: Record<string, "ok" | "replaces" | "fails" | "stopped"> = {};
let queued: string[] = [];
const START = {eye: [9, 8, 7], target: [1, 1, 1], up: [0, 0, 1]};
let pose = START;

const VIEW = (background: string) => ({
    v: 1,
    camera: {position: [100, 0, 0], target: [0, 0, 0], up: [0, 0, 1], translation: null},
    planes: [{label: "X", normal: [1, 0, 0], constant: 0, enabled: true}],
    caps: {visible: false, own_color: true, color: "#9099a1"},
    appearance: {background},
});
/** A report on `paths`, in the state given with each. */
function report(paths: Record<string, string>, model: Record<string, unknown> = {}, reason: string | null = null) {
    api.get = async () => ({id: ID, env: {}, model});
    api.models = async () => ({models: Object.entries(paths).map(([path, state], index) => ({index, kind: "stored", path, scope: ["ok", "changed"].includes(state) ? "shared" : null, state, reason}))});
}
const said = () => useReportedView.getState().notes;
const background = () => useAppearanceStore.getState().background;
const keptBackground = () => JSON.parse(localStorage.getItem("ada-appearance")!).state.background;

beforeEach(() => {
    api.share = async () => null;
    asked = [];
    load = {};
    queued = [];
    pose = START;
    useNativeViewport.setState({state: "active"} as never);
    offs = [
        setDialogHost({
            confirm: async (options) => {
                asked.push(options);
                return false;
            },
        }),
        setActiveViewport({
            kind: "native",
            cameraPose: () => pose,
            setCameraPose: (eye: number[], target: number[]) => void (pose = {eye, target, up: [0, 0, 1]}),
            clearModels: () => {},
            selectionCount: () => 0,
        } as unknown as ViewportApi),
    ];
    files.listFiles = async () => Object.keys(load).map((key) => ({key, size: 1}));
    useLoadQueueStore.setState({
        errors: [],
        enqueue: ({name}: {name: string}) => {
            queued.push(name);
            if (load[name] === "replaces") useModelState.setState({loadedSourceNames: new Set([name]), loadedSourceName: name});
            if (load[name] === "ok") useModelState.setState((s) => ({loadedSourceNames: new Set([...s.loadedSourceNames, name]), loadedSourceName: name}));
            if (load[name] === "fails") useLoadQueueStore.setState({errors: [{name, message: "the file is cut short"}] as never});
        },
    } as never);
    useModelState.setState({loadedSourceNames: new Set(), loadedSourceName: null});
    useAppearanceStore.getState().setBackground("#010203");
    useSectionStore.setState({planes: [], activeId: null, capsVisible: true});
});
afterEach(() => {
    backToOwnLook();
    for (const off of offs) off();
    forgetLocalSource("desk.glb");
    Object.assign(api, {get, models, share});
    Object.assign(files, {listFiles});
    useLoadQueueStore.setState({enqueue, errors: []});
    useReportedView.setState({notes: null});
    useNativeViewport.setState({state: "off"} as never);
});

function openFromDisk() {
    markLocalSource("desk.glb", 5);
    useModelState.setState({loadedSourceNames: new Set(["desk.glb"]), loadedSourceName: "desk.glb"});
}
const untouched = () => {
    assert.deepEqual([...useModelState.getState().loadedSourceNames], ["desk.glb"]);
    assert.equal(said(), null);
};

test("a model opened from disk is asked about before it is closed, and stays when the answer is no", async () => {
    openFromDisk();
    report({"plates/a.glb": "ok"});
    // (not opened: a phone keeps the admin's window)
    assert.deepEqual(await openReport(ID), {opened: false, problem: null});
    assert.equal(asked.length, 1);
    assert.match(JSON.stringify(asked[0].body), /desk\.glb was opened from your computer/);
    untouched();
});

test("a report with no model this admin can open says why, asks nothing and closes nothing", async () => {
    openFromDisk();
    report({"plates/a.glb": "refused"}, {}, "personal");
    assert.match((await openReport(ID)).problem ?? "", /personal files/);
    assert.equal(asked.length, 0);
    untouched();
});

test("a report that is gone, or a user who is no admin, is said in words", async () => {
    openFromDisk();
    api.models = async () => ({models: []});
    for (const [status, words] of [[404, /not on this server/], [403, /administrator/], [500, /Try again/]] as const) {
        api.get = async () => {
            throw new ApiError("no", status);
        };
        assert.match((await openReport(ID)).problem ?? "", words);
    }
    untouched();
});

test("a report without a view after one with: the own settings are back and kept, no plane is left", async () => {
    load = {"a.glb": "ok", "b.glb": "ok"};
    report({"a.glb": "ok"}, {view: VIEW("#a0b0c0")});
    assert.deepEqual(await openReport(ID), {opened: true, problem: null});
    assert.deepEqual([said(), background(), useSectionStore.getState().planes.length], [["Opened as reported."], "#a0b0c0", 1]);
    assert.deepEqual(pose.eye, [100, 0, 0]);
    report({"b.glb": "ok"});
    await openReport(ID);
    assert.deepEqual([...useModelState.getState().loadedSourceNames], ["b.glb"]);
    assert.deepEqual([background(), useSectionStore.getState().planes, useSectionStore.getState().capsVisible], ["#010203", [], true]);
    assert.deepEqual([useReportedView.getState().borrowed, isLookBorrowed()], [false, false]);
    assert.deepEqual(said(), ["Opened.", "The report does not say how the view looked."]);
    useAppearanceStore.getState().setBackground("#040506");
    assert.equal(keptBackground(), "#040506");
});

test("a second report with another view: going back gives the user's own settings, not the first one's", async () => {
    load = {"a.glb": "ok", "b.glb": "ok"};
    report({"a.glb": "ok"}, {view: VIEW("#a0b0c0")});
    await openReport(ID);
    report({"b.glb": "ok"}, {view: VIEW("#d0d0d0")});
    await openReport(ID);
    assert.deepEqual([background(), useReportedView.getState().borrowed, useSectionStore.getState().planes.length], ["#d0d0d0", true, 1]);
    backToOwnLook();
    assert.deepEqual([background(), useReportedView.getState().borrowed], ["#010203", false]);
});

test("no model loaded: the reason is the answer, and nothing of the view is put on the empty scene", async () => {
    for (const [how, words] of [["fails", /a\.glb could not be opened: the file is cut short/], ["stopped", /a\.glb was not opened: its load was stopped/]] as const) {
        load = {"a.glb": how};
        useLoadQueueStore.setState({errors: []});
        // (changed since, and not opened: only the second is said)
        report({"a.glb": "changed"}, {view: VIEW("#a0b0c0")});
        const {opened, problem} = await openReport(ID);
        assert.equal(opened, false);
        assert.match(problem ?? "", words);
        assert.ok(!problem!.includes("can be opened"));
        assert.deepEqual([said(), background(), useReportedView.getState().borrowed, useSectionStore.getState().planes], [null, "#010203", false, []]);
        assert.deepEqual(pose.eye, START.eye);
    }
});

test("some loaded: the row says in part, and names the rest", async () => {
    load = {"a.glb": "ok", "b.glb": "fails"};
    report({"a.glb": "ok", "b.glb": "ok"}, {view: VIEW("#a0b0c0")});
    assert.deepEqual(await openReport(ID), {opened: true, problem: null});
    assert.deepEqual(said(), ["Opened in part.", "b.glb could not be opened: the file is cut short."]);
    assert.equal(background(), "#a0b0c0");
    // A builder's model is not opened either.
    report({"a.glb": "ok"}, {view: VIEW("#a0b0c0"), builder: {name: "Study"}});
    await openReport(ID);
    assert.deepEqual(said(), ["Opened in part.", "The model in the reporter's builder (Study) is not opened from a report."]);
});

// ── Copies shared with the report ──

const OPENING = "00000000-0000-4000-8000-0000000000aa";
const SCOPE = `report:${ID}.${OPENING}`;
type Copy = {opens?: string; model?: number; name?: string};
const shareOf = (copies: Copy[], over: object = {}) => ({
    shared: true, files_shared: copies.length, files_waiting: 0, expires_at: null, ended_at: null, ended_by: null, end_reason: null, deleted: false,
    opened: {count: 0, last_at: null}, openings: [],
    files: copies.map((c, i) => ({id: `f${i}`, model: i, name: "a.glb", size: 5, state: "shared", reason: null, opens: "viewer", ...c})),
    ...over,
});
/** The server as it answers openings, reads and conversions; each request is noted. */
function serve({open = 201, blob = 200, convert = 200, now = shareOf([{}]) as object, name = "a.glb", status = "done"} = {}) {
    const asked: string[] = [];
    const ext = name.split(".").pop();
    const {fetch} = globalThis;
    globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
        const u = decodeURIComponent(String(url)).replace(/^.*\/api\//, "");
        const method = init?.method ?? "GET";
        asked.push(`${method} ${u}`);
        const json = (status: number, body: unknown) => new Response(JSON.stringify(body), {status, headers: {"Content-Type": "application/json"}});
        if (u.endsWith("/open")) return json(open, open === 201 ? {scope: SCOPE, key: `f0.${ext}`, name, opens: "viewer", expires_at: ""} : {detail: "no"});
        if (u.endsWith("/share")) return json(200, now);
        if (u.includes("/derived?")) return json(200, {key: `_derived/f0.${ext}.glb`, exists: false, valid: false});
        if (u.endsWith("/convert")) return json(convert, convert === 200 ? {job_id: "", derived_key: `_derived/f0.${ext}.glb`, status, cached: status === "done", progress: 1, stage: ""} : {detail: "full"});
        if (u.includes("/blobs/")) return new Response(new Uint8Array([1, 2, 3]), {status: blob});
        return json(503, {detail: "no links"});
    }) as typeof globalThis.fetch;
    offs.push(() => void (globalThis.fetch = fetch));
    return asked;
}
const shown = () => useNativeViewport.getState().model as unknown as {sourceName: string; displayName?: string};
const openings = (asked: string[]) => asked.filter((a) => a.endsWith("/open")).length;

test("the original can't be opened: the copy is, once, in the same view, under the file's own name", async () => {
    const current = {kind: "project" as const, id: "p1", name: "Test project"};
    useScopeStore.setState({current, available: [current]});
    report({"parts/a.glb": "refused"}, {view: VIEW("#a0b0c0")}, "personal");
    api.share = async () => shareOf([{}]);
    const asked = serve();
    // Another file of that name is in the admin's own scope: listed there, and recorded for a reload.
    const {resetFileUrlSync, sourceOrigin, startFileUrlSync} = await import("@/hooks/fileUrlSync");
    const {describeLoadedModel} = await import("@/utils/scene/sceneRestore");
    const {updateSceneRecord} = await import("@/utils/scene/sceneRecord");
    const {useServerInfoStore} = await import("@/state/serverInfoStore");
    updateSceneRecord("project:p1", (r) => ({...r, models: [{kind: "file", name: "a.glb"}]}));
    useServerInfoStore.setState({serverFileObjects: [{name: "a.glb", lastModified: ""}] as never});
    offs.push(startFileUrlSync(), () => (resetFileUrlSync(), useServerInfoStore.setState({serverFileObjects: []}), localStorage.clear()));
    assert.notEqual(describeLoadedModel("a.glb"), null);
    const keys = () => JSON.stringify(Object.keys(localStorage).map((k) => [k, localStorage.getItem(k)]));
    assert.deepEqual(await openReport(ID), {opened: true, problem: null});
    assert.equal(openings(asked), 1);
    assert.deepEqual([...useModelState.getState().loadedSourceNames], ["a.glb"]);
    assert.deepEqual([shown().sourceName, shown().displayName], ["a.glb", "a.glb"]);
    assert.deepEqual(said(), ["Opened as reported.", "The shared copy is opened instead."]);
    assert.deepEqual([pose.eye, background()], [[100, 0, 0], "#a0b0c0"]);
    // Nothing of it stays: not the scope of the storage browser, no address, no record, no way back to it.
    const {openModels} = await import("@/utils/feedback/openModels");
    assert.deepEqual(useScopeStore.getState().current, current);
    assert.deepEqual([describeLoadedModel("a.glb"), sourceOrigin("a.glb"), openModels()], [null, null, [{kind: "other", path: "a.glb"}]]);
    assert.ok(!keys().includes(OPENING) && !keys().includes("f0.glb"));
});

test("both can be opened: the original while it is unchanged, else the copy, and the page says which", async () => {
    load = {"a.glb": "ok"};
    api.share = async () => shareOf([{}]);
    const asked = serve();
    report({"a.glb": "ok"}, {view: VIEW("#a0b0c0")});
    await openReport(ID);
    assert.equal(openings(asked), 0);
    assert.match(said()!.join(" "), /The original is opened: it is unchanged/);
    report({"a.glb": "changed"}, {view: VIEW("#a0b0c0")});
    await openReport(ID);
    assert.equal(openings(asked), 1);
    assert.match(said()!.join(" "), /The shared copy is opened: it is the file as it was/);
});

test("the sharing was stopped meanwhile: said so, and not tried again", async () => {
    report({"a.glb": "refused"}, {}, "local");
    api.share = async () => shareOf([{}]);
    const over = shareOf([{}], {shared: false, ended_by: "reporter", end_reason: "withdrawn"});
    let asked = serve({open: 410, now: over});
    assert.deepEqual(await openReport(ID), {opened: false, problem: "The reporter has stopped sharing this model."});
    assert.equal(openings(asked), 1);
    asked = serve({blob: 410, now: over});
    assert.equal((await openReport(ID)).problem, "The reporter has stopped sharing this model.");
    assert.deepEqual([openings(asked), asked.filter((a) => a.includes("/blobs/")).length], [1, 1]);
    // (known before the press: nothing is opened)
    api.share = async () => over;
    asked = serve();
    assert.match((await openReport(ID)).problem ?? "", /^The reporter has stopped sharing this model\.$/);
    assert.equal(openings(asked), 0);
});

test("a copy that needs a conversion: made by the server; without room, the download is offered", async () => {
    Object.assign(globalThis.window as object, {CONVERT_ENABLED: true});
    report({"a.stl": "refused"}, {}, "personal");
    api.share = async () => shareOf([{name: "a.stl", opens: "glb"}]);
    let asked = serve({name: "a.stl"});
    assert.equal((await openReport(ID)).opened, true);
    assert.ok(asked.some((a) => a.includes(`${SCOPE}/blobs/_derived/f0.stl.glb`)));
    assert.match(said()!.join(" "), /converted geometry, without results/);
    asked = serve({name: "a.stl", convert: 409});
    assert.match((await openReport(ID)).problem ?? "", /no room to convert the shared copy of a\.stl\. Download it instead/);
    assert.equal(openings(asked), 1);
    api.share = async () => shareOf([{name: "a.stl", opens: "download"}]);
    asked = serve();
    assert.equal((await openReport(ID)).opened, false);
    assert.equal(openings(asked), 0);
});

test("the page opened by its address alone asks before it opens a copy", async () => {
    report({"a.glb": "refused"}, {}, "personal");
    api.share = async () => shareOf([{}]);
    const requests = serve();
    assert.deepEqual(await openReport(ID, {pressed: false}), {opened: false, problem: null});
    assert.deepEqual([asked.length, openings(requests)], [1, 0]);
    assert.match(JSON.stringify(asked[0].body), /recorded/);
});

test("by its address alone: a copy in place of an original that fails is asked about as well, once", async () => {
    load = {"a.glb": "fails", "b.glb": "fails"};
    report({"a.glb": "ok", "b.glb": "ok"});
    api.share = async () => shareOf([{}, {name: "b.glb"}]);
    let requests = serve();
    let during = -1;
    let answer = false;
    offs.push(setDialogHost({confirm: async (o) => (asked.push(o), (during = openings(requests)), answer)}));
    const {opened, problem} = await openReport(ID, {pressed: false});
    assert.deepEqual([opened, asked.length, during, openings(requests)], [false, 1, 0, 0]);
    assert.match(problem ?? "", /^b\.glb could not be opened: the file is cut short\. a\.glb could not be opened: the file is cut short\.$/);
    // Yes: opened, and the second copy isn't asked about again.
    [answer, asked] = [true, []];
    useLoadQueueStore.setState({errors: []});
    requests = serve();
    assert.equal((await openReport(ID, {pressed: false})).opened, true);
    assert.deepEqual([asked.length, during, openings(requests)], [1, 0, 2]);
    // By a press nothing is asked.
    asked = [];
    useLoadQueueStore.setState({errors: []});
    requests = serve();
    await openReport(ID);
    assert.deepEqual([asked.length, openings(requests)], [0, 2]);
});

const inScene = () => [...useModelState.getState().loadedSourceNames].sort();

test("a copy that can't be converted falls back to the streamed original before the others are loaded", async () => {
    Object.assign(globalThis.window as object, {CONVERT_ENABLED: true});
    for (const paths of [{"model.glb": "ok", "b.rmed": "changed"}, {"b.rmed": "changed", "model.glb": "ok"}] as Record<string, string>[]) {
        load = {"model.glb": "ok", "b.rmed": "replaces"};
        report(paths, {view: VIEW("#a0b0c0")});
        api.share = async () => shareOf([{model: Object.keys(paths).indexOf("b.rmed"), name: "b.rmed", opens: "glb"}]);
        const requests = serve({name: "b.rmed", convert: 409});
        assert.equal((await openReport(ID)).opened, true);
        assert.deepEqual([inScene(), openings(requests)], [["b.rmed", "model.glb"], 1]);
        assert.equal(said()![0], "Opened as reported.");
    }
});

test("two streamed originals: the second takes the place of the first, which is said to be gone", async () => {
    load = {"x.rmed": "replaces", "y.rmed": "replaces", "a.glb": "ok"};
    report({"a.glb": "ok", "x.rmed": "ok", "y.rmed": "changed"}, {view: VIEW("#a0b0c0")});
    assert.deepEqual(await openReport(ID), {opened: true, problem: null});
    assert.deepEqual(inScene(), ["a.glb", "x.rmed"]);
    // (and not what else there was to know of it)
    assert.deepEqual(said(), ["Opened in part.", "y.rmed is no longer open: x.rmed was opened after it, and a result takes the place of everything that is open."]);
});

test("a copy leaves the name of a model that is still to be opened to that model", async () => {
    // Shared because it is refused, or opened because its original fails.
    for (const state of ["refused", "ok"]) {
        load = {"a.glb": "ok", "parts/a.glb": "fails"};
        useLoadQueueStore.setState({errors: []});
        report({"a.glb": "ok", "parts/a.glb": state}, {}, "personal");
        api.share = async () => shareOf([{model: 1}]);
        serve();
        assert.equal((await openReport(ID)).opened, true);
        assert.deepEqual(inScene(), ["a.glb", "parts/a.glb"], state);
    }
});

test("a load the user stopped is not made up for by the other file", async () => {
    Object.assign(globalThis.window as object, {CONVERT_ENABLED: true});
    api.share = async () => shareOf([{name: "a.stl", opens: "glb"}]);
    load = {"a.stl": "stopped"};
    report({"a.stl": "ok"});
    let requests = serve({name: "a.stl"});
    assert.deepEqual(await openReport(ID), {opened: false, problem: "a.stl was not opened: its load was stopped."});
    assert.deepEqual([openings(requests), queued], [0, ["a.stl"]]);
    // The other way round: the conversion of the copy.
    [load, queued] = [{"a.stl": "ok"}, []];
    report({"a.stl": "changed"});
    requests = serve({name: "a.stl", status: "cancelled"});
    assert.deepEqual(await openReport(ID), {opened: false, problem: "The conversion of a.stl was stopped."});
    assert.deepEqual([openings(requests), queued], [1, []]);
});

test("the scope of a copy is known, and never the one that is browsed", async () => {
    const {scopeFromUrlPart, scopeUrlPart} = await import("@/state/scopeStore");
    const scope = scopeFromUrlPart(SCOPE);
    assert.deepEqual([scope.kind, scopeUrlPart(scope)], ["report", SCOPE]);
    const before = useScopeStore.getState().current;
    useScopeStore.getState().setCurrent(scope);
    assert.deepEqual(useScopeStore.getState().current, before);
});
