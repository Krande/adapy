// The models and the view of a feedback item, apart from the form: whose choice counts, what a model
// taken out leaves behind, and a view put back into a scene drawn by another offset.

import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

await import("../fixtures/panelRealm");
const {hider, namesOf} = await import("@/utils/feedback/hideModels");
const choice = await import("@/utils/feedback/modelChoice");
const {hiderFor, traceWithout, recordedNames} = await import("@/utils/feedback/withoutModels");
const view = await import("@/utils/feedback/reportView");
const {useAppearanceStore, APPEARANCE_DEFAULTS} = await import("@/state/appearanceStore");
const {useOptionsStore} = await import("@/state/optionsStore");
const {useProjectionStore} = await import("@/state/projectionStore");
const {useSectionStore} = await import("@/state/sectionStore");
const {resetSceneFrame, setSceneOffset} = await import("@/state/sceneFrameStore");
const {canOpen, engineNote, stateInWords, whyNoneOpens} = await import("@/utils/feedback/reportedModels");
const {reportIdOf, reportViewerUrl} = await import("@/hooks/reportLink");
type ModelRef = import("@/utils/feedback/modelChoice").ModelRef;
type TraceDoc = import("@/utils/feedback/traceBuilder").TraceDoc;

const stored = (path: string, scope = "shared"): ModelRef => ({kind: "stored", path, scope});
const A = stored("parts/Bracket One.glb");
const B = stored("rig.step", "project:p1");

test("a name is found in any letter case, encoded, inside an address and without its extension", () => {
    const hide = hider(namesOf([A.path, "a/Br\u00e4cke.v2.step", "ab"]));
    assert.equal(hide("load BRACKET ONE.GLB, then bracket%20one"), "load [model], then [model]");
    assert.equal(hide("GET https://h.example/api/scopes/project:p1/blobs/parts%2FBracket%20One.glb?x=1 failed"), "GET [model] failed");
    assert.equal(hide(encodeURIComponent(encodeURIComponent(A.path))), "[model]");
    assert.equal(hide("Bra\u0308cke and br%c3%a4cke.v2"), "[model] and [model]");
    assert.equal(hide("ab cab 100% %zz %e4"), "[model] cab 100% %zz %e4");
    assert.equal(hider([])("left as it is"), "left as it is");
});

test("the item follows what is open until the user changes it", () => {
    const line = (c: import("@/utils/feedback/modelChoice").ModelChoice | null, open: ModelRef[]) => choice.modelLine(c, open);
    assert.equal(line(null, []), "No model open");
    assert.equal(line(null, [A]), "Model: Bracket One.glb, with the view");
    assert.equal(line(null, [A, B]), "Model: Bracket One.glb and 1 more, with the view");
    const out = choice.takeOut(null, [A, B], A);
    assert.deepEqual([choice.referredModels(out, [A, B]), choice.hiddenModels(out, [A, B])], [[B], [A]]);
    // Opened afterwards: not sent, and so not named either.
    const C = stored("late.glb");
    assert.deepEqual(choice.hiddenModels(out, [A, B, C]), [A, C]);
    assert.equal(line(choice.takeOut(out, [A, B], B), [A, B]), "No model");
    const swapped = choice.putModel(null, [A, B], A, C);
    assert.deepEqual([swapped.models, swapped.out], [[C, B], [A]]);
    // Taken out and chosen again: sent, and named.
    const again = choice.putModel(out, [A, B], null, A);
    assert.deepEqual([again.models, again.out, choice.hiddenModels(again, [A, B])], [[B, A], [], []]);
    assert.deepEqual(choice.putModel(null, [A, B], A, B).models, [B]);
    const none = choice.leaveOut(out, [A, B]);
    assert.deepEqual([choice.referredModels(none, [A, B]), line(none, [A, B])], [[], "Model and view left out"]);
    assert.deepEqual(new Set(choice.hiddenModels(none, [A, B]).map((m) => m.path)), new Set([A.path, B.path]));
});

test("a kept choice is read back, and anything else is none", () => {
    const c = choice.takeOut(null, [A, B], A);
    assert.deepEqual(choice.readChoice(JSON.parse(JSON.stringify(c))), c);
    for (const bad of [null, [], {models: [], out: []}, {...c, models: [{kind: "stored", path: "x"}]}, {...c, out: ["x"]}]) assert.equal(choice.readChoice(bad), null);
});

const TRACE: TraceDoc = {
    format: "ada.viewer/feedback-trace@1",
    started_at: "",
    duration_ms: 1,
    truncated: false,
    scene: {models: [A, B], builder: null},
    env: {renderer: "webgpu", gpu: "card", adapy_version: "1"},
    device: {viewport: {width: 1}, gpu_renderer: "card", cores: 2},
    events: [
        {t: 0, kind: "model", sources: [A.path, B.path, "closed.glb"]},
        {t: 1, kind: "action", label: "load Bracket One.glb", state: "done"},
        {t: 2, kind: "camera", position: [1, 2, 3], target: [0, 0, 0]},
        {t: 3, kind: "console", level: "error", message: "GET /blobs/parts/Bracket%20One.glb: closed.glb is in the way"},
        {t: 4, kind: "note", text: "rig.step stays"},
    ],
};

test("a model taken out is in no event, no text and not in the scene of the trace", () => {
    const out = traceWithout(TRACE, [A], false, hiderFor([A]));
    assert.ok(!/bracket/i.test(JSON.stringify(out)));
    assert.deepEqual((out.scene as {models: ModelRef[]}).models, [B]);
    assert.deepEqual(out.events[0], {t: 0, kind: "model", sources: [B.path, "closed.glb"]});
    assert.equal(out.events.length, 5);
    assert.ok(JSON.stringify(out).includes("rig.step stays") && out.device.gpu_renderer === "card");
    assert.equal(traceWithout(TRACE, [], false, (t) => t), TRACE);
    // One recorded before its models had a scope each.
    const old = traceWithout({...TRACE, scene: {scope: "project:x", source: A.path, sources: [A.path, B.path], builder: {name: "Study"}}}, [A], false, hiderFor([A]));
    assert.deepEqual(old.scene, {sources: [B.path], builder: {name: "Study"}});
});

test("everything left out: no model event, no camera, no name of a model closed since; the screen stays", () => {
    const out = traceWithout(TRACE, [A, B], true, hiderFor([A, B], recordedNames(TRACE)));
    assert.deepEqual(out.events.map((e) => e.kind), ["action", "console", "note"]);
    assert.ok(!/bracket|rig|closed/i.test(JSON.stringify(out)));
    assert.deepEqual([out.scene, out.device, out.env], [null, TRACE.device, TRACE.env]);
});

test("files named after the words of the format leave these words as they are", () => {
    const levels = ["log", "info", "warn", "error", "debug"];
    const structure = ["action", "camera", "selection", "model", "console", "note", "done", "undone", "stored", "local", "other", "builder", "shared", "project", "webgpu"];
    const files = [...structure, ...levels].map((w) => stored(`${w}.glb`));
    const kept = {...stored("kept/plate.glb", "project:shared"), claimed: {last_modified: "2026-01-01T00:00:00Z"}};
    const texts = files.map((f) => `load ${f.path}`).join(", ");
    const trace: TraceDoc = {
        ...TRACE,
        scene: {models: [...files, kept, {kind: "local", path: "desk/plate.glb"}], builder: {modelId: "m1", name: "Study of console.glb", revision: 3}},
        events: [
            {t: 1, kind: "action", label: texts, state: "undone"},
            {t: 2, kind: "action", label: texts, state: "done"},
            {t: 3, kind: "camera", position: [1, 2, 3], target: [0, 0, 0]},
            {t: 4, kind: "selection", count: 2},
            {t: 5, kind: "model", sources: [...files.map((f) => f.path), kept.path]},
            ...levels.map((level, i) => ({t: 6 + i, kind: "console" as const, level, message: texts})),
            {t: 20, kind: "note", text: texts},
        ],
    };
    const shape = (events: TraceDoc["events"]) => events.map((e) => [e.t, e.kind, "level" in e ? e.level : null, "state" in e ? e.state : null]);
    for (const [hidden, all] of [...files.map((f) => [[f], false] as const), [files, false] as const, [[...files, kept], true] as const]) {
        const out = traceWithout(trace, hidden, all, hiderFor(hidden, all ? recordedNames(trace) : []));
        assert.deepEqual(shape(out.events), shape(trace.events.filter((e) => !all || (e.kind !== "model" && e.kind !== "camera"))));
        const said = JSON.stringify(out);
        for (const f of hidden) assert.ok(!new RegExp(`(?<![a-z])${f.path}`).test(said), f.path);
        assert.deepEqual(out.env, trace.env);
        if (all) assert.equal(out.scene, null);
        else assert.deepEqual((out.scene as {models: ModelRef[]}).models.slice(-2), [kept, {kind: "local", path: "desk/plate.glb"}]);
    }
});

test("an event of a kind this version does not know is cleaned in every field but its kind", () => {
    const odd = {t: 1, kind: "model.glb later", where: {file: "model.glb"}, words: ["model.glb"]};
    const out = traceWithout({...TRACE, events: [odd as never]}, [stored("model.glb")], false, hiderFor([stored("model.glb")]));
    assert.deepEqual(out.events, [{t: 1, kind: odd.kind, where: {file: "[model]"}, words: ["[model]"]}]);
});

test("the view goes along only while a model referred to is open", () => {
    const C = stored("closed.glb");
    const why = choice.whyNoView;
    assert.equal(why(null, [A]), null);
    assert.equal(why(null, []), "no model is open");
    assert.equal(why(choice.putModel(null, [A], A, C), [A]), "this file isn't open");
    assert.equal(why(choice.putModel(null, [A], null, C), [A]), null);
    assert.equal(why(choice.takeOut(null, [A], A), [A]), "no model is chosen");
    assert.equal(why(choice.putModel(choice.putModel(null, [A], A, C), [A], null, B), [A]), "none of these files is open");
    assert.ok(why(choice.leaveOut(null, [A]), [A]));
});

// ── The view ──

const cells = () => JSON.stringify([localStorage.getItem("ada-view-options"), localStorage.getItem("ada-appearance"), localStorage.getItem("ada:camera-projection")]);

beforeEach(() => {
    resetSceneFrame();
    useSectionStore.setState({planes: [], activeId: null, capsVisible: true, capUseGeometryColor: true, capColor: "#9099a1"});
});
afterEach(() => view.backToOwnLook());

test("section planes stay on the same spot of the model when it is drawn by another offset", async () => {
    setSceneOffset([-100, 20, 0]);
    const tilted: [number, number, number] = [0.6, 0.8, 0];
    // World x = 5 is model x = 105.
    useSectionStore.setState({
        planes: [
            {id: "sp_1", label: "X", normal: [1, 0, 0], constant: -5, enabled: false},
            {id: "sp_2", label: "T", normal: tilted, constant: 1, enabled: true},
        ],
        capsVisible: false,
    });
    const taken = await view.captureReportView();
    assert.equal(taken.planes[0].constant, -105);
    assert.deepEqual([taken.planes[0].enabled, taken.caps?.visible], [false, false]);

    setSceneOffset([7, 0, 3]);
    useSectionStore.setState({planes: [], capsVisible: true});
    const read = view.readReportView(JSON.parse(JSON.stringify(taken)))!;
    view.borrowLook(read);
    view.applyReportPlanes(read);
    const now = useSectionStore.getState();
    assert.equal(now.planes[0].constant, -112);
    // On the tilted plane: model point p with n.p + c = 0 is drawn at p + offset, and lies on the plane drawn.
    const c = taken.planes[1].constant;
    const drawn = tilted.map((n, i) => -c * n + [7, 0, 3][i]);
    assert.ok(Math.abs(tilted.reduce((s, n, i) => s + n * drawn[i], now.planes[1].constant)) < 1e-9);
    assert.deepEqual([now.capsVisible, now.activeId], [false, now.planes[1].id]);
    view.backToOwnLook();
    assert.equal(useSectionStore.getState().capsVisible, true, "how cuts are filled is a display setting too");
});

test("the reporter's display settings are shown without being kept, and one's own come back", async () => {
    useOptionsStore.getState().setShowEdges(true);
    useAppearanceStore.getState().setBackground("#010203");
    const before = cells();
    const reported = {options: {showEdges: false, orthographic: true}, appearance: {background: "#a0b0c0", brightness: 99}};
    view.borrowLook(reported);
    assert.deepEqual([useOptionsStore.getState().showEdges, useProjectionStore.getState().orthographic, useAppearanceStore.getState().background], [false, true, "#a0b0c0"]);
    assert.equal(useAppearanceStore.getState().brightness, 2, "a value out of range is brought into it");
    assert.equal(cells(), before);
    // Another report on top, and a setting changed by hand meanwhile: the user's own are still theirs.
    view.borrowLook({appearance: {background: "#111111"}});
    useAppearanceStore.getState().setBackground("#222222");
    assert.equal(cells(), before);
    view.backToOwnLook();
    assert.deepEqual([useOptionsStore.getState().showEdges, useProjectionStore.getState().orthographic, useAppearanceStore.getState().background], [true, false, "#010203"]);
    assert.equal(useAppearanceStore.getState().brightness, APPEARANCE_DEFAULTS.brightness);
    assert.equal(cells(), before);
    // And are kept again from then on.
    useAppearanceStore.getState().setBackground("#040506");
    assert.ok(localStorage.getItem("ada-appearance")!.includes("#040506"));
});

test("a stored view of another shape is none", () => {
    for (const raw of [null, undefined, {}, {v: 2, planes: []}, {v: 1}]) assert.equal(view.readReportView(raw), null);
    assert.equal(view.readReportView({v: 1, planes: [null, {normal: [1]}], camera: {position: [1]}})!.camera, undefined);
});

// ── What an admin reads ──

test("each state has its words, and the button its reason", () => {
    const m = (state: "ok" | "changed" | "gone" | "refused", reason?: string) => ({kind: "stored" as const, path: "a/x.glb", state, reason});
    assert.deepEqual([m("ok"), m("changed"), m("gone"), m("refused")].map(canOpen), [true, true, false, false]);
    assert.match(stateInWords(m("changed")), /changed after/);
    assert.match(stateInWords(m("gone")), /deleted or moved/);
    for (const [reason, words] of [["personal", "personal files"], ["project", "aren't a member"], ["local", "own computer"], ["unverified", "could not confirm"], ["else", "refused"]]) assert.ok(stateInWords(m("refused", reason)).includes(words));
    assert.equal(whyNoneOpens([m("gone"), m("changed")]), null);
    assert.equal(whyNoneOpens([m("gone")]), "x.glb can't be opened: it was deleted or moved.");
    assert.equal(engineNote("webgpu", "webgpu"), null);
    assert.match(engineNote("webgpu", "three.js")!, /reporter used the WebGPU engine; this is the standard one/);
    assert.equal(engineNote(undefined, "three.js"), null);
});

test("the viewer's address carries the report's id alone", () => {
    const id = "11111111-2222-3333-4444-555555555555";
    assert.equal(reportViewerUrl(id), `/?report=${id}`);
    assert.equal(reportIdOf(`?report=${id}`), id);
    assert.equal(reportIdOf("?report=../x"), null);
});
