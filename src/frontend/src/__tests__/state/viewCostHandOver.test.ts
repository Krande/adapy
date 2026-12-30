// Measuring both viewports: what the switch between them would lose keeps it from being made, and what it takes away
// comes back, however long the models take and whatever the user opens, closes or deletes meanwhile. The reloads are
// the real ones; only the page that makes them, the viewports and the downloads are stand-ins.
import assert from "node:assert/strict";
import {afterEach, test} from "node:test";

await import("../fixtures/panelRealm");
const {startViewCost, useViewCostStore} = await import("@/state/viewCostStore");
const {useColorByStore} = await import("@/state/colorByStore");
const {applyColorBy, registerColorBySource, resetColorBy, unregisterColorBySource} = await import("@/utils/scene/colorBy");
const {useMeasureStore, removeMeasurement} = await import("@/state/measureStore");
const {bindMeasureDrawing} = await import("@/utils/measure/measureDrawing");
const {usePerfStore, useViewForNow} = await import("@/state/perfStore");
const {sceneRecordHeld} = await import("@/state/sceneRecordHold");
const {clearModelJournal, loadedModelJournal, modelReplayRunning, recordModelLoad, replayModelJournal} = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {useModelState} = await import("@/state/modelState");
const {useSectionStore} = await import("@/state/sectionStore");
const {useTreeViewStore} = await import("@/state/treeViewStore");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");
const {playbackClock} = await import("@/state/playbackClock");
const {registerSceneAnnotations} = await import("@/utils/scene/sceneAnnotations");
const {sceneOverlays} = await import("@/viewport/api/overlayManager");
type ViewMeasurer = import("@/viewport/api/viewMeasurer").ViewMeasurer;
type ViewportApi = import("@/viewport/api/viewportApi").ViewportApi;
type Kind = ViewportApi["kind"];

const element = () => ({style: {}, dataset: {}, appendChild() {}, addEventListener() {}, remove() {}, getContext: () => ({getExtension: () => null})});
Object.assign(globalThis.document, {createElement: element, addEventListener() {}, removeEventListener() {}, hidden: false});
const frame = (f: (t: number) => void) => setTimeout(() => f(performance.now()), 1);
Object.assign(globalThis, {requestAnimationFrame: frame, __adaViewCostBatches: 1});
Object.defineProperty(navigator, "gpu", {value: {requestAdapter: async () => ({})}, configurable: true});

const BACKEND = {three: "three", native: "adacpp-native"} as const;
const other = (kind: Kind): Kind => (kind === "three" ? "native" : "three");
const models = () => useModelState.getState();
const ended = () => ({result: useViewCostStore.getState().result, notice: useViewCostStore.getState().notice});
const until = async (what: () => unknown) => {
    for (const end = Date.now() + 20_000; !what(); await new Promise((r) => setTimeout(r, 5))) assert.ok(Date.now() < end, `waited for ${what}`);
};
const settle = () => new Promise((r) => setTimeout(r, 200));

/** The downloads the WebGPU view makes, by address; one that is held ends when `release` is called. */
const held = new Map<string, () => void>();
let holdNext: string | null = null;
globalThis.fetch = (async (input: unknown, init?: RequestInit) => {
    const url = String(input);
    // (The look whether an address can still be read has the entry's `headers`, also when there are none.)
    const looks = !!init && "headers" in init;
    if (url === holdNext && !looks) {
        holdNext = null;
        await new Promise<void>((r) => held.set(url, r));
    }
    return new Response(new Uint8Array([1, 2, 3]));
}) as typeof fetch;
const release = (name: string) => {
    held.get(`http://x/${name}`)?.();
    held.delete(`http://x/${name}`);
};

/** Time that goes by for whoever looks at the clock, without anyone waiting for it. */
let skipped = 0;
const {now} = performance;
performance.now = () => now.call(performance) + skipped;

const POSE = {eye: [1, 2, 3], target: [0, 0, 0], up: [0, 0, 1], fovDeg: 40};

/** The page with `names` open on the `first` viewport: a view that comes up is another object, and loads the models. */
function page(first: Kind, names: string[], onFrame: (view: Kind, n: number) => void = () => {}) {
    const views: {kind: Kind; colors: unknown[]; pose: typeof POSE}[] = [];
    names.forEach((n, i) => {
        recordModelLoad({sourceName: n, bytes: {from: "url", url: `http://x/${n}`}, placement: i ? "overlay" : "replace"});
        models().registerLoadedSourceName(n);
    });
    usePerfStore.getState().setRenderBackend(BACKEND[first]);
    let off = () => {};
    const show = (kind: Kind) => {
        const mine = {kind, colors: [] as unknown[], pose: views.length ? {...POSE, eye: [9, 9, 9]} : POSE};
        if (!views.length) mine.colors = [{source: names[0], id: "1", color: "#ff0000"}];
        views.push(mine);
        let frames = 0;
        const layer = new Proxy({}, {get: () => () => 0});
        const measurer: ViewMeasurer = {
            container: element() as unknown as HTMLElement, modelTriangles: () => 24, size: () => [8, 8], samples: () => ({moving: 1, resting: 4}),
            hold() {}, release() {}, back() {}, dispose() {},
            turn: () => void (skipped += 500), zoom: () => void (skipped += 500), variants: [], apply: () => () => {},
            frame: () => {
                for (const end = now.call(performance) + 2; now.call(performance) < end; );
                onFrame(kind, ++frames);
            },
            counts: () => ({draws: 1, triangles: 24, culling: "none"}), cardDone: async () => {}, drawn: () => performance.now(), lostBySwitch: () => null,
            coloredObjects: () => mine.colors as never, colorObjects: (c) => void (mine.colors = [...c]), onLost: () => () => {},
        };
        useNativeViewport.setState({state: kind === "native" ? "active" : "off"});
        off();
        off = setActiveViewport({
            kind, measurer: async () => measurer, hiddenCount: () => 0, cameraPose: () => mine.pose, overlays: () => layer, billboards: () => layer, clearModels() {}, unloadSource: () => true, captureState: () => ({selected: 0}), stateChange: () => null, modelBounds: () => null,
            setCameraPose: (eye: number[], target: number[]) => void (mine.pose = {...mine.pose, eye, target}),
        } as unknown as ViewportApi);
    };
    show(first);
    let switches = 0;
    const offView = useViewForNow.subscribe((s, p) => {
        const [to, from] = [s.backend ?? BACKEND[first], p.backend ?? BACKEND[first]];
        if (to === from) return;
        show(to === "three" ? "three" : "native");
        const mine = ++switches;
        void replayModelJournal([...loadedModelJournal().entries], () => switches === mine);
    });
    end = () => {
        offView();
        off();
    };
    return {views, onScreen: () => views[views.length - 1]};
}
let end = () => {};
let takeAway = () => {};
let track: {remove(): void} | null = null;

afterEach(async () => {
    end();
    [...held.values()].forEach((r) => r());
    held.clear();
    holdNext = null;
    skipped = 0;
    await until(() => !modelReplayRunning());
    models().clearLoadedSources();
    clearModelJournal();
    useMeasureStore.setState({measurements: []});
    useSectionStore.setState(useSectionStore.getInitialState());
    useTreeViewStore.setState({treeData: null});
    useNativeViewport.setState({state: "off", model: null});
    usePerfStore.getState().setRenderBackend("three");
});

const asTheyWere = (view: {colors: unknown[]; pose: typeof POSE}) => {
    assert.deepEqual(view.colors, [{source: "a.glb", id: "1", color: "#ff0000"}]);
    assert.deepEqual(view.pose.eye, POSE.eye);
};
const over = () => {
    assert.equal(sceneRecordHeld(), false);
    assert.equal(useViewCostStore.getState().progress, null);
};

for (const first of ["three", "native"] as const) {
    test(`with "Colour by" on, a plugin's source too, only the view on screen is measured (${first} first)`, async () => {
        registerColorBySource({id: "of-a-plugin", label: "Of a plugin", apply: () => {}}, "test");
        const {views} = page(first, ["a.glb"]);
        await applyColorBy("of-a-plugin");
        await startViewCost(first);
        const {result, notice} = ended();
        assert.deepEqual(result?.views.map((v) => v.view), [first]);
        assert.match(result!.notMeasured!, /was not: "Colour by" is on, and its colours can't be handed over to it\.$/);
        assert.equal(notice, null);
        assert.equal(views.length, 1, "no switch was made");
        assert.equal(useColorByStore.getState().activeId, "of-a-plugin");
        await resetColorBy();
        unregisterColorBySource("of-a-plugin");
        over();
    });

    test(`both are measured, and the colours, the camera and the measurements come back (${first} first)`, async () => {
        bindMeasureDrawing();
        const {views, onScreen} = page(first, ["a.glb", "b.glb"]);
        useMeasureStore.setState({measurements: [measured(1, "a.glb"), measured(2)]});
        await startViewCost(first);
        const {result, notice} = ended();
        assert.deepEqual([result?.views.map((v) => v.view), result?.notMeasured, notice], [[first, other(first)], null, null]);
        assert.deepEqual(views.map((v) => v.kind), [first, other(first), first]);
        asTheyWere(onScreen());
        assert.deepEqual(useMeasureStore.getState().measurements.map((m) => m.id), [1, 2]);
        over();
    });
}

for (const [what, set, undo, said] of [
    ["a model turned upright", () => recordModelLoad({...loadedModelJournal().entries[0], sourceUpAxis: "y"}), () => {}, /turned upright/],
    ["a timeline that is playing", () => {
        track = playbackClock.addTrack({id: "t", duration: 5, show: () => {}});
        playbackClock.play();
    }, () => track?.remove(), /timeline/],
    ["annotations only one view draws", () => void (takeAway = registerSceneAnnotations({id: "x", lines: () => [{id: "l", from: [0, 0, 0], to: [1, 0, 0]}] as never}, "test")), () => takeAway(), /only one of the views shows/],
    ["highlighted objects", () => {
        const marks = sceneOverlays.register({owner: "test", lifetime: {kind: "scene"}});
        marks.setMarks([{model: "m", id: "1"}], "#ff0000");
        takeAway = () => marks.remove();
    }, () => takeAway(), /highlighted/],
] as [string, () => void, () => void, RegExp][]) {
    test(`${what}: the switch isn't made, and why is said`, async () => {
        const {views} = page("three", ["a.glb"]);
        set();
        await startViewCost("three");
        undo();
        assert.match(ended().result?.notMeasured ?? "nothing", said);
        assert.equal(views.length, 1);
        over();
    });
}

/** A measurement made on the model of `source`; without one it isn't known. */
function measured(id: number, source?: string) {
    // As the Scene tree lists the models before they are loaded again under new keys.
    const children = ["a.glb", "b.glb"].map((n) => ({id: n, name: n, children: [], model_key: `key of ${n}`, source_name: n}));
    useTreeViewStore.setState({treeData: {id: "__roots__", name: "", children} as never});
    const at = [0, 0, 0] as [number, number, number];
    return {id, tool: "point" as const, points: [{world: at, model: at, kind: "corner" as const, ...(source ? {modelKey: `key of ${source}`} : {})}]};
}

test("a model that takes over a minute to load leaves the second view without a number, for that reason", async () => {
    const {onScreen} = page("three", ["a.glb", "b.glb"]);
    holdNext = "http://x/b.glb";
    const run = startViewCost("three");
    await until(() => held.size);
    await settle();
    skipped += 61_000;
    await run;
    const {result, notice} = ended();
    assert.deepEqual(result?.views.map((v) => v.view), ["three"]);
    assert.equal(result?.notMeasured, "adacpp WebGPU couldn't be measured: a model took longer than a minute to load there.");
    assert.equal(notice, null);
    assert.deepEqual([...models().loadedSourceNames], ["a.glb", "b.glb"]);
    asTheyWere(onScreen());
    release("b.glb");
});

test("on the way back a model may take longer than a minute: what it showed is put back when it is there", async () => {
    const {views, onScreen} = page("native", ["a.glb", "b.glb"], (view, n) => void (view === "three" && n === 1 && (holdNext = "http://x/b.glb")));
    let over1 = false;
    const run = startViewCost("native").then(() => (over1 = true));
    await until(() => held.size);
    await settle();
    skipped += 200_000;
    await settle();
    assert.equal(over1, false, "still waiting");
    assert.equal(views.length, 3);
    release("b.glb");
    await run;
    const {result, notice} = ended();
    assert.deepEqual([result?.views.length, notice], [2, null]);
    asTheyWere(onScreen());
    over();
});

for (const [what, change, left] of [
    ["opens", () => models().registerLoadedSourceName("c.glb"), ["a.glb", "b.glb", "c.glb"]],
    ["closes", () => void models().unregisterLoadedSource("a.glb"), ["b.glb"]],
] as const) {
    test(`a file the user ${what} while the second view loads stops it, and is as they left it`, async () => {
        bindMeasureDrawing();
        const {onScreen} = page("three", ["a.glb", "b.glb"]);
        useMeasureStore.setState({measurements: [measured(1, "a.glb"), measured(2, "b.glb"), measured(3)]});
        holdNext = "http://x/b.glb";
        const run = startViewCost("three");
        await until(() => held.size && models().loadedSourceNames.has("a.glb"));
        if (what === "opens") recordModelLoad({sourceName: "c.glb", bytes: {from: "url", url: "http://x/c.glb"}, placement: "overlay"});
        change();
        release("b.glb");
        await run;
        const {result, notice} = ended();
        assert.deepEqual([result, notice], [null, "Stopped: the open models changed."]);
        assert.deepEqual([...models().loadedSourceNames].sort(), [...left]);
        assert.deepEqual(onScreen().pose.eye, [9, 9, 9], "the camera stays with what is on screen now");
        assert.deepEqual(useMeasureStore.getState().measurements.map((m) => m.id), what === "opens" ? [1, 2, 3] : [2], "those whose models are open");
        over();
    });
}

for (const [what, closed, notice] of [
    ["the only one", "a.glb", "Stopped: the open models changed."],
    ["one of two", "b.glb", "Stopped: the open models changed."],
] as const) {
    test(`a model closed during its own load into the second view stops it, and stays closed (${what})`, async () => {
        const {unload_source_from_scene} = await import("@/utils/scene/handlers/unload_source_from_scene");
        page("three", closed === "a.glb" ? ["a.glb"] : ["a.glb", "b.glb"]);
        holdNext = `http://x/${closed}`;
        const run = startViewCost("three");
        await until(() => held.size);
        unload_source_from_scene(closed);
        release(closed);
        await run;
        assert.deepEqual(ended(), {result: null, notice});
        assert.deepEqual([...models().loadedSourceNames], closed === "a.glb" ? [] : ["a.glb"]);
        over();
    });
}

test("a model that never comes back is said, with or without a name", async () => {
    const {views} = page("native", ["a.glb", "b.glb"], (view, n) => void (view === "three" && n === 1 && Object.assign(globalThis, {fetch: async () => new Response(null, {status: 404})})));
    recordModelLoad({sourceName: "", bytes: {from: "url", url: "http://x/unnamed"}, placement: "overlay"});
    const {fetch} = globalThis;
    const {error} = console;
    console.error = () => {};
    try {
        await startViewCost("native");
    } finally {
        globalThis.fetch = fetch;
        console.error = error;
    }
    assert.deepEqual([ended().result?.views.length, ended().notice], [2, "Not every model could be opened again."]);
    assert.equal(views.length, 3);
    over();
});

test("a file opened on the way back is said, and the numbers are kept", async () => {
    const {onScreen} = page("native", ["a.glb", "b.glb"], (view, n) => void (view === "three" && n === 1 && (holdNext = "http://x/b.glb")));
    const run = startViewCost("native");
    await until(() => held.size);
    recordModelLoad({sourceName: "c.glb", bytes: {from: "url", url: "http://x/c.glb"}, placement: "overlay"});
    models().registerLoadedSourceName("c.glb");
    release("b.glb");
    await run;
    const {result, notice} = ended();
    assert.deepEqual([result?.views.length, notice], [2, "The open models changed while your view was put back."]);
    assert.deepEqual([...models().loadedSourceNames].sort(), ["a.glb", "b.glb", "c.glb"]);
    assert.deepEqual(onScreen().pose.eye, [9, 9, 9]);
    over();
});

test("a measurement the user deletes meanwhile stays deleted", async () => {
    bindMeasureDrawing();
    page("three", ["a.glb"], (view, n) => void (view === "three" && n === 3 && removeMeasurement(1)));
    useMeasureStore.setState({measurements: [measured(1, "a.glb"), measured(2, "a.glb")]});
    await startViewCost("three");
    assert.equal(ended().result?.views.length, 2);
    assert.deepEqual(useMeasureStore.getState().measurements.map((m) => m.id), [2]);
});

test("a colour given while a view is measured stops it: the numbers would be of two pictures", async () => {
    const {views, onScreen} = page("three", ["a.glb"], (_, n) => void (n === 3 && (onScreen().colors = [])));
    await startViewCost("three");
    assert.deepEqual(ended(), {result: null, notice: "Stopped: what is shown was changed while measuring."});
    assert.equal(views.length, 1);
});

for (const first of ["three", "native"] as const) {
    test(`a stored model that is gone meanwhile stays on screen: only that view is measured (${first} first)`, async () => {
        const {capabilities} = await import("@/services/capabilities");
        const files = capabilities.files as unknown as Record<string, unknown>;
        const {requestDownloadUrl, blobUrl} = files;
        const {fetch} = globalThis;
        Object.assign(files, {requestDownloadUrl: async () => Promise.reject(new Error("no links")), blobUrl: () => "http://x/gone"});
        globalThis.fetch = (async () => new Response(null, {status: 404})) as typeof globalThis.fetch;
        try {
            const {views} = page(first, ["a.glb"]);
            recordModelLoad({sourceName: "a.glb", bytes: {from: "storage", scope: "s", glbKey: "a.glb"}});
            await startViewCost(first);
            assert.match(ended().result?.notMeasured ?? "nothing", /was not: an open model can't be read again\.$/);
            assert.equal(views.length, 1, "nothing was unloaded");
            assert.deepEqual([...models().loadedSourceNames], ["a.glb"]);
            over();
        } finally {
            Object.assign(files, {requestDownloadUrl, blobUrl});
            globalThis.fetch = fetch;
        }
    });
}

/** Two section planes, the first on and with the gizmo, the second off. */
const planes = () => {
    const plane = {normal: [1, 0, 0] as [number, number, number], constant: -1, enabled: true};
    useSectionStore.setState({planes: [{...plane, id: "on", label: "X"}, {...plane, id: "off", label: "X-2", enabled: false}], activeId: "on"});
};
const section = () => useSectionStore.getState();
const CHANGED = {result: null, notice: "Stopped: what is shown was changed while measuring."};

for (const [what, change] of [
    ["added", () => section().addPlane("y")],
    ["moved", () => section().setConstant("on", -2)],
    ["turned", () => section().flip("on")],
    ["switched on", () => section().toggle("off")],
    ["switched off", () => section().toggle("on")],
    ["switched off and on again", () => (section().toggle("on"), section().toggle("on"))],
    ["removed", () => section().removePlane("on")],
    ["no longer filled", () => section().setCapsVisible(false)],
    ["filled with a colour of its own", () => section().setCapUseGeometryColor(false)],
    ["shown without its gizmo", () => section().setGizmoVisible(false)],
] as [string, () => void][]) {
    test(`a section plane ${what} while a view is measured stops it`, async () => {
        const {views} = page("three", ["a.glb"], (_, n) => void (n === 3 && change()));
        planes();
        await startViewCost("three");
        assert.deepEqual(ended(), CHANGED);
        assert.equal(views.length, 1);
        over();
    });
}

test("another colour of the fill stops it where the fill has that colour", async () => {
    page("three", ["a.glb"], (_, n) => void (n === 3 && section().setCapColor("#ff0000")));
    planes();
    section().setCapUseGeometryColor(false);
    await startViewCost("three");
    assert.deepEqual(ended(), CHANGED);
});

test("a section plane moved while the second view loads or is measured stops it, and stays where it was moved", async () => {
    for (const when of ["loads", "is measured"]) {
        const {onScreen} = page("three", ["a.glb"], (view, n) => void (when === "is measured" && view === "native" && n === 3 && section().setConstant("on", -2)));
        planes();
        if (when === "loads") holdNext = "http://x/a.glb";
        const run = startViewCost("three");
        if (when === "loads") {
            await until(() => held.size);
            section().setConstant("on", -2);
            release("a.glb");
        }
        await run;
        assert.deepEqual(ended(), CHANGED, when);
        assert.equal(section().planes[0].constant, -2);
        asTheyWere(onScreen());
        over();
        end();
        models().clearLoadedSources();
        clearModelJournal();
    }
});

test("what changes nothing in the picture, and the same planes set again by the switch, don't stop it", async () => {
    const {views} = page("three", ["a.glb"], (_, n) => {
        if (n !== 3) return;
        section().setConstant("off", -7);
        section().flip("off");
        section().removePlane("off");
        section().setCapColor("#ff0000"); // the fill has the colour of the geometry
    });
    planes();
    const again = useViewForNow.subscribe(() => useSectionStore.setState({planes: section().planes.map((p) => ({...p}))}));
    await startViewCost("three");
    again();
    assert.deepEqual([ended().result?.views.length, ended().result?.notMeasured, ended().notice], [2, null, null]);
    assert.equal(views.length, 3);
});

test("with every section plane off, its fill and gizmo change nothing", async () => {
    page("three", ["a.glb"], (_, n) => void (n === 3 && (section().setCapsVisible(false), section().setGizmoVisible(false), section().setActive("off"))));
    planes();
    section().toggle("on");
    await startViewCost("three");
    assert.deepEqual([ended().result?.views.length, ended().notice], [2, null]);
});
