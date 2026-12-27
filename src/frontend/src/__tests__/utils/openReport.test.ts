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
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");
type ViewportApi = import("@/viewport/api/viewportApi").ViewportApi;

const ID = "00000000-0000-4000-8000-000000000001";
const api = issueReportsApi as unknown as Record<string, unknown>;
const files = capabilities.files as unknown as Record<string, unknown>;
const {get, models} = api;
const {listFiles} = files;
const {enqueue} = useLoadQueueStore.getState();
let asked: {title: string; body?: unknown}[] = [];
let offs: (() => void)[] = [];
let load: Record<string, "ok" | "fails" | "stopped"> = {};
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
    api.models = async () => ({models: Object.entries(paths).map(([path, state]) => ({kind: "stored", path, scope: ["ok", "changed"].includes(state) ? "shared" : null, state, reason}))});
}
const said = () => useReportedView.getState().notes;
const background = () => useAppearanceStore.getState().background;
const keptBackground = () => JSON.parse(localStorage.getItem("ada-appearance")!).state.background;

beforeEach(() => {
    asked = [];
    load = {};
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
    Object.assign(api, {get, models});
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
