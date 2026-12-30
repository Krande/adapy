// Measuring both viewports on the models that are open: the one on screen, then the other, which is shown for a while
// (state/perfStore `drawForNow`) and loads the same models (components/viewer/CanvasWrapper), then back. What
// the switch loses and can be put back is put back, however the measurement ends.
import {loadedModelJournal, modelReplayRunning, modelReplaysEnded, modelsNotReopened, onModelsChangedOutsideReplay} from "@/components/viewer/sceneHelpers/loadedModelJournal";
import {onMeasurementsForgotten, useMeasureStore, type Measurement} from "@/state/measureStore";
import {useModelState} from "@/state/modelState";
import {drawForNow, useViewForNow, viewBackend, type RenderBackend} from "@/state/perfStore";
import {holdSceneRecord} from "@/state/sceneRecordHold";
import {useSectionStore, type SectionState} from "@/state/sectionStore";
import {markViewCostRunning, type ViewCostProgress} from "@/state/viewCostStore";
import {useViewerHistoryStore} from "@/state/viewerHistoryStore";
import {modelViews} from "@/utils/scene/modelViews";
import type {RecordedSourceView} from "@/utils/scene/sceneRecord";
import {recordViewNow} from "@/utils/scene/sceneRestore";
import {sourceOfModel} from "@/utils/tree_view/modelSource";
import {useNativeViewport} from "@/viewport/native/nativeModel";
import {activeViewport, onActiveViewportChange, type ViewportApi, type ViewportCameraPose, type ViewportKind} from "@/viewport/api/viewportApi";
import type {ColoredObject, ViewMeasurer} from "@/viewport/api/viewMeasurer";
import {workLeftBehind} from "@/viewport/api/workLeftBehind";
import {measureView, nextFrame, pause} from "./measureView";
import {VIEW_NAMES, type BothViews, type ViewCost} from "./types";
import {lostBySwitch, whyCopiesLost, whyNotHandedOver} from "./whyNotHandedOver";

const BACKEND: Readonly<Record<ViewportKind, RenderBackend>> = {three: "three", native: "adacpp-native"};
const other = (kind: ViewportKind): ViewportKind => (kind === "three" ? "native" : "three");
/** A view whose models stop arriving for this long is given up on; not the user's own (see `arrival`). */
const LOAD_PATIENCE_MS = 60_000;
/** And one that is gone but still being drawn for this long: what is measured beside it would be wrong. */
const DRAWN_PATIENCE_MS = 60_000;

/** Why the measurement ends early, a sentence for the user: what `signal.reason` holds. */
type Stop = string;
/** The other view cannot be measured, for the reason in its message. */
class NotMeasured extends Error {}
const LOST = "its 3D view was lost while measuring";
const CHANGED: Stop = "Stopped: what is shown was changed while measuring.";

const nativeFailed = () => useNativeViewport.getState().state === "failed";
/** The viewport that is to be on screen now: a WebGPU view that failed is shown as three.js. */
const wantedKind = (): ViewportKind => (viewBackend() === "adacpp-native" && !nativeFailed() ? "native" : "three");
const loadedNames = () => useModelState.getState().loadedSourceNames;
const sameNames = (a: ReadonlySet<string>, b: ReadonlySet<string>) => a.size === b.size && [...a].every((n) => b.has(n));

/** Why this browser cannot show `kind` at all, or null. */
async function whyNotAvailable(kind: ViewportKind): Promise<string | null> {
    if (kind === "three") {
        const gl = document.createElement("canvas").getContext("webgl2");
        gl?.getExtension("WEBGL_lose_context")?.loseContext();
        return gl ? null : "this browser gives no WebGL";
    }
    const gpu = (navigator as {gpu?: {requestAdapter(o: object): Promise<unknown>}}).gpu;
    if (!gpu) return "this browser has no WebGPU";
    if (nativeFailed()) return "it failed earlier on this page";
    return (await gpu.requestAdapter({powerPreference: "high-performance"}).catch(() => null)) ? null : "WebGPU offers no graphics card here";
}

/** What a switch of viewport loses and the next one can be given. */
interface Shown {
    names: ReadonlySet<string>;
    pose: ViewportCameraPose | null;
    views: Map<string, RecordedSourceView>;
    hidden: number;
    colors: ColoredObject[];
}

function whatIsShown(viewport: ViewportApi, measurer: ViewMeasurer): Shown {
    const views = new Map<string, RecordedSourceView>();
    for (const name of loadedNames()) {
        const view = modelViews.captureView(name, modelViews.hold(name));
        if (view) views.set(name, view);
    }
    return {
        names: new Set(loadedNames()),
        pose: viewport.cameraPose(),
        views,
        hidden: viewport.hiddenCount?.() ?? 0,
        colors: measurer.coloredObjects(),
    };
}

async function lookFrom(viewport: ViewportApi, pose: ViewportCameraPose, givenUp: () => boolean): Promise<void> {
    const near = (a: readonly number[], b: readonly number[]) => {
        const size = Math.max(1, ...b.map(Math.abs));
        return a.every((v, i) => Math.abs(v - b[i]) < 1e-5 * size);
    };
    // A model just loaded is framed a frame or more later: the pose is set until it stays.
    for (let tries = 0; tries < 10 && !givenUp(); tries++) {
        viewport.setCameraFov?.(pose.fovDeg);
        viewport.setCameraPose(pose.eye, pose.target, pose.roll ?? 0);
        await pause(150);
        await nextFrame();
        await nextFrame();
        const now = viewport.cameraPose();
        if (now && near(now.eye, pose.eye) && near(now.target, pose.target)) return;
    }
}

/** Give the models in `viewport` the look they had, and the camera its place unless `changed` says the user has
 *  opened or closed a model: what is on screen now is theirs to look at. */
async function showAsBefore(viewport: ViewportApi, measurer: ViewMeasurer, shown: Shown, changed: () => boolean): Promise<void> {
    measurer.colorObjects(shown.colors);
    for (const [name, view] of shown.views) if (loadedNames().has(name)) await modelViews.applyView(name, view);
    if (shown.pose && !changed()) await lookFrom(viewport, shown.pose, changed);
}

/** The measurements on screen now would lose which model they were made on with a reload, which gives each model a new
 *  key: this tells it later, by the source. */
function measuredModels(): (m: Measurement) => Measurement {
    const keys = useMeasureStore.getState().measurements.flatMap((m) => m.points.map((p) => p.modelKey));
    const sources = new Map(keys.map((key) => [key, sourceOfModel(key)]));
    return (m) => ({...m, points: m.points.map((p) => ({...p, source: p.source ?? sources.get(p.modelKey) ?? undefined}))});
}

/** Bring back the measurements the reloads took away, those whose models are open: where that isn't known, every
 *  model that was. */
function putMeasurementsBack(gone: readonly Measurement[], names: ReadonlySet<string>): void {
    const open = loadedNames();
    const all = [...names].every((n) => open.has(n));
    const made = useMeasureStore.getState().measurements;
    const back = gone.filter((m) => !made.some((n) => n.id === m.id) && m.points.every((p) => (p.source ? open.has(p.source) : all)));
    if (back.length) useMeasureStore.setState({measurements: [...back, ...made]});
}

/** Whether two looks at the same viewport show the same: hidden parts, selection and colours. */
const samePicture = (a: Shown, b: Shown) =>
    a.hidden === b.hidden && JSON.stringify([[...a.views], a.colors]) === JSON.stringify([[...b.views], b.colors]);

/** What the viewports draw of the section planes, which both read from the one store: the planes that are on, their
 *  fill, and with the gizmo shown which of them has it. */
function drawnSection({planes, activeId, gizmoVisible, capsVisible, capUseGeometryColor, capColor}: SectionState): string {
    const on = planes.filter((p) => p.enabled);
    if (!on.length) return "";
    const fill = capsVisible && (capUseGeometryColor ? "geometry" : capColor);
    return JSON.stringify([on.map((p) => [p.normal, p.constant, gizmoVisible && p.id === activeId]), gizmoVisible, fill]);
}

/** Wait until the viewport of `kind` is up and has loaded the models again: `endedBefore` is how many reloads had
 *  ended when the viewport on screen came up. Null when nothing moves any more for a minute, or `givenUp` says to stop
 *  waiting. With `toTheEnd` a reload under way is waited for however long a model takes: it ends, as the journal gives
 *  up on a load that takes too long (RELOAD_LIMIT_MS). */
async function arrival(kind: ViewportKind, endedBefore: () => number, givenUp: () => boolean, toTheEnd = false): Promise<ViewportApi | null> {
    let last = performance.now(), seen = "";
    while (!givenUp()) {
        const viewport = activeViewport();
        const loading = modelReplayRunning();
        const nothingToLoad = toTheEnd && !loadedModelJournal().entries.length;
        if (viewport?.kind === kind && !loading && (nothingToLoad || modelReplaysEnded() > endedBefore())) return viewport;
        const now = `${viewport?.kind} ${loading} ${loadedNames().size} ${useNativeViewport.getState().state}`;
        if (now !== seen || (loading && toTheEnd)) [seen, last] = [now, performance.now()];
        if (performance.now() - last > LOAD_PATIENCE_MS) return null;
        await pause(50);
    }
    return null;
}

export interface MeasuredViews {
    result: BothViews | null;
    notice: string | null;
}

export async function measureBothViews(controller: AbortController, onProgress: (p: ViewCostProgress) => void): Promise<MeasuredViews> {
    const {signal} = controller;
    const stop = (why: Stop) => void (signal.aborted || controller.abort(why));
    const start = activeViewport();
    if (!start?.measurer) return {result: null, notice: "There is no 3D view to measure."};
    const first = start.kind;
    const second = other(first);
    const measured: ViewCost[] = [];
    let notMeasured: string | null = null;
    let notice: string | null = null;
    let stopped = false;
    let steps = 2;
    const part = (view: ViewportKind, name: string) => onProgress({view, step: view === first ? 1 : 2, steps, part: name});

    // A page that ends in the middle restores the scene as it is now.
    recordViewNow();
    const releaseRecord = holdSceneRecord();
    markViewCostRunning(true);
    drawForNow(BACKEND[first]);

    /** From leaving the first view until the second is up. */
    let switching = false;
    let modelsChanged = false;
    /** The WebGPU view failed during this measurement. (One that failed before says nothing about a change now.) */
    let viewLost = false;
    const onModels = () => {
        modelsChanged = true;
        stop("Stopped: the open models changed.");
    };
    let endedWhenUp = modelReplaysEnded();
    // Until everything is put back: the models may change on the way back too.
    const gone: Measurement[] = [];
    const withSource = measuredModels();
    const offsAtEnd = [
        onActiveViewportChange(() => void (endedWhenUp = modelReplaysEnded())),
        onModelsChangedOutsideReplay(onModels),
        onMeasurementsForgotten((forgotten) => void gone.push(...forgotten.map(withSource))),
    ];
    const section = drawnSection(useSectionStore.getState());
    const offs = [
        useSectionStore.subscribe((s) => void (drawnSection(s) !== section && stop(CHANGED))),
        useNativeViewport.subscribe((s, p) => void (viewLost ||= s.state === "failed" && p.state !== "failed")),
        useViewForNow.subscribe((s) => void (s.backend === null && stop("Stopped: you chose a renderer."))),
    ];
    const onHidden = () => void (document.hidden && stop("Stopped: the page was not visible. Your view is unchanged."));
    document.addEventListener("visibilitychange", onHidden);
    offs.push(() => document.removeEventListener("visibilitychange", onHidden));

    let measurer: ViewMeasurer | null = null;
    let shown: Shown | null = null;
    try {
        /** Measure the view on screen; a view that gives up while it is measured rejects with NotMeasured. */
        const measure = async (view: ViewportKind, m: ViewMeasurer): Promise<ViewCost> => {
            const own = new AbortController();
            const lost = () => own.abort(new NotMeasured(LOST));
            const passOn = () => own.abort(signal.reason);
            const off = m.onLost(lost);
            signal.addEventListener("abort", passOn);
            if (signal.aborted) passOn();
            if (viewLost) lost(); // before there was anyone to tell
            try {
                return await measureView(view, m, {signal: own.signal, onPart: (name) => part(view, name)});
            } catch (err) {
                own.signal.throwIfAborted();
                throw err instanceof NotMeasured ? err : new NotMeasured("its 3D view failed while measuring");
            } finally {
                off();
                signal.removeEventListener("abort", passOn);
            }
        };

        /** Wait until the view shown before `view` is drawn to its last frame. */
        const othersDrawn = async (view: ViewportKind) => {
            if (!workLeftBehind()) return;
            part(view, `Waiting for the last frames of ${VIEW_NAMES[other(view)]}`);
            const end = performance.now() + DRAWN_PATIENCE_MS;
            while (workLeftBehind() && !viewLost) {
                if (performance.now() > end) throw new NotMeasured(`the last frames of ${VIEW_NAMES[other(view)]} were still being drawn after a minute`);
                await pause(50);
                signal.throwIfAborted();
            }
        };

        await othersDrawn(first); // switched just before
        measurer = await start.measurer();
        shown = whatIsShown(start, measurer);
        const unavailable = await whyNotAvailable(second);
        const why = unavailable ?? (await whyNotHandedOver(start, measurer));
        if (why) {
            notMeasured = `Only ${VIEW_NAMES[first]} was measured. ${VIEW_NAMES[second]} was not: ${why}.`;
            steps = 1;
        }
        const cost = await measure(first, measurer);
        const now = whatIsShown(start, measurer);
        // The panels stay in use meanwhile: what was hidden or coloured half way is in some of the numbers only.
        if (!samePicture(now, shown) || (!why && (await lostBySwitch(start, measurer)))) stop(CHANGED);
        signal.throwIfAborted();
        measured.push(cost);
        measurer.dispose();
        measurer = null;

        if (!why) {
            // Its sharing may have ended while the first view was measured: then it stays on the screen.
            const lostCopy = await whyCopiesLost();
            signal.throwIfAborted();
            if (lostCopy) throw new NotMeasured(lostCopy);
            part(second, "Loading the model");
            switching = true;
            drawForNow(BACKEND[second]);
            const viewport = await arrival(second, () => endedWhenUp, () => signal.aborted || (second === "native" && nativeFailed()));
            signal.throwIfAborted();
            if (second === "native" && nativeFailed()) throw new NotMeasured("it could not start");
            if (!viewport) throw new NotMeasured(modelReplayRunning() ? "a model took longer than a minute to load there" : "it was not up within a minute");
            if (!viewport.measurer || !sameNames(loadedNames(), shown.names) || modelsNotReopened()) throw new NotMeasured("not every open model could be loaded there");
            switching = false;
            await othersDrawn(second);
            measurer = await viewport.measurer();
            await showAsBefore(viewport, measurer, shown, () => signal.aborted);
            signal.throwIfAborted();
            const triangles = measurer.modelTriangles();
            if (triangles !== measured[0].modelTriangles) throw new NotMeasured("it does not show the same triangles");
            if ((viewport.hiddenCount?.() ?? shown.hidden) !== shown.hidden) throw new NotMeasured("what is hidden could not be hidden there");
            // From the pose just set, not the one it came up with.
            measurer.dispose();
            measurer = await viewport.measurer();
            const before = whatIsShown(viewport, measurer);
            const cost = await measure(second, measurer);
            if (!samePicture(whatIsShown(viewport, measurer), before)) stop(CHANGED);
            signal.throwIfAborted();
            measured.push(cost);
        }
    } catch (err) {
        // A view lost while it is prepared or measured fails in many ways; one that never came up says so itself.
        const why = viewLost && !switching ? LOST : err instanceof NotMeasured ? err.message : null;
        if (signal.aborted) {
            stopped = true;
            notice = String(signal.reason);
        } else if (why) {
            notMeasured = `${VIEW_NAMES[measured.length ? second : first]} couldn't be measured: ${why}.`;
            if (!measured.length) notice = notMeasured;
        } else throw err;
    } finally {
        offs.forEach((off) => off());
        const changedBefore = modelsChanged;
        measurer?.dispose();
        drawForNow(null);
        part(wantedKind(), "Putting your view back");
        try {
            const complete = shown === null || (await putBack(start, () => endedWhenUp, shown, gone, () => modelsChanged));
            const changed = modelsChanged && !changedBefore && "The open models changed while your view was put back.";
            const missing = (modelsChanged ? shown !== null && modelsNotReopened() : !complete) && "Not every model could be opened again.";
            notice = [notice, changed, missing].filter(Boolean).join(" ") || null;
        } finally {
            offsAtEnd.forEach((off) => off());
            markViewCostRunning(false);
            releaseRecord();
        }
    }
    if (stopped || !measured.length) return {result: null, notice};
    return {
        result: {views: measured, notMeasured, at: localTime(), cores: navigator.hardwareConcurrency || null, platform: platform()},
        notice,
    };
}

/** Bring back what the user had on screen, in the view that is now to be shown; `start` is the viewport the
 *  measurement began in, `gone` the measurements the reloads took away, `changed` whether the user has opened or
 *  closed a model since. False when models are missing. */
async function putBack(start: ViewportApi, endedBefore: () => number, shown: Shown, gone: readonly Measurement[], changed: () => boolean): Promise<boolean> {
    for (;;) {
        // The switch back takes React a moment.
        await pause(0);
        await nextFrame();
        const kind = wantedKind();
        if (activeViewport() === start && start.kind === kind) return true; // it never left
        const viewport = await arrival(kind, endedBefore, () => wantedKind() !== kind, true);
        if (wantedKind() !== kind) continue; // the user chose another meanwhile
        if (!viewport?.measurer) return false;
        putMeasurementsBack(gone, shown.names);
        const measurer = await viewport.measurer();
        measurer.dispose();
        await showAsBefore(viewport, measurer, shown, changed);
        // Its steps name what the viewport that is gone drew.
        useViewerHistoryStore.getState().reset();
        return !modelsNotReopened() && [...shown.names].every((name) => loadedNames().has(name));
    }
}

function localTime(): string {
    const d = new Date();
    const two = (n: number) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}`;
}

function platform(): string | null {
    const nav = navigator as Navigator & {userAgentData?: {platform?: string}};
    return nav.userAgentData?.platform || nav.platform || null;
}
