// Measuring what the frames of the view on screen cost, the same way whichever viewport it is
// (viewport/api/viewMeasurer.ts): batches of frames drawn one after the other while the camera turns, each batch
// ended by waiting for the graphics card, with everything drawn and with parts left out; then how often a frame
// comes on screen while the viewport draws by itself.
import {viewFacts} from "@/utils/issueReport/viewFacts";
import {useWebGpuAdapter} from "@/viewport/adacpp/rendererModule";
import type {ViewportKind} from "@/viewport/api/viewportApi";
import type {ViewMeasurer} from "@/viewport/api/viewMeasurer";
import {isSoftwareCard} from "./cards";
import {PART_NAMES, type CostPart, type OnScreen, type PartCost, type PowerFacts, type ViewCost} from "./types";

const BATCHES = 5;
/** A batch is as many frames as take about this long, within limits. */
const BATCH_MS = 120;
const BATCH_MAX_FRAMES = 40;
const ON_SCREEN_MS = 2500;

export interface MeasureOptions {
    signal: AbortSignal;
    /** What is being measured now, in words. */
    onPart(name: string): void;
}

/** Fewer batches of each part, for a test on a slow machine: `window.__adaViewCostBatches`. */
function batches(): number {
    const wanted = (globalThis as {__adaViewCostBatches?: unknown}).__adaViewCostBatches;
    return typeof wanted === "number" && wanted >= 1 ? Math.min(BATCHES, Math.round(wanted)) : BATCHES;
}

export const pause = (ms: number): Promise<void> => new Promise((done) => setTimeout(done, ms));
/** The next frame of the browser; a hidden page has none, and is not waited for. */
export const nextFrame = (): Promise<number> =>
    new Promise((done) => {
        const timer = setTimeout(() => done(performance.now()), 1000);
        requestAnimationFrame((t) => {
            clearTimeout(timer);
            done(t);
        });
    });

const sorted = (values: readonly number[]) => [...values].sort((a, b) => a - b);
const median = (values: readonly number[]) => sorted(values)[values.length >> 1];

async function power(): Promise<PowerFacts | null> {
    try {
        const battery = await (navigator as {getBattery?: () => Promise<{charging: boolean; level: number}>}).getBattery?.();
        return battery ? {charging: battery.charging, percent: Math.round(battery.level * 100)} : null;
    } catch {
        return null; // not allowed on this page
    }
}

/** A sheet over the view while it is measured: a drag or a click would change what is measured, and a view that
 *  turns by itself says why. */
function coverView(container: HTMLElement): () => void {
    const sheet = document.createElement("div");
    sheet.dataset.testid = "view-cost-cover";
    Object.assign(sheet.style, {position: "absolute", inset: "0", zIndex: "14", cursor: "progress", touchAction: "none", userSelect: "none"});
    const note = document.createElement("div");
    note.textContent = "Measuring this view. To stop: Options > Performance.";
    Object.assign(note.style, {
        position: "absolute", top: "8px", left: "50%", transform: "translateX(-50%)", maxWidth: "calc(100% - 16px)", padding: "4px 10px",
        borderRadius: "4px", background: "#111827", color: "#f3f4f6", font: "12px/1.4 sans-serif", textAlign: "center", pointerEvents: "none",
    });
    sheet.appendChild(note);
    const swallow = (e: Event) => {
        e.stopPropagation();
        if (e.cancelable) e.preventDefault();
    };
    for (const kind of ["pointerdown", "pointermove", "pointerup", "click", "dblclick", "contextmenu", "wheel", "touchstart", "touchmove"]) {
        sheet.addEventListener(kind, swallow, {passive: false});
    }
    container.appendChild(sheet);
    return () => sheet.remove();
}

/** Measure `view` from where its camera is. Rejects when `signal` aborts; the view is as before either way. */
export async function measureView(view: ViewportKind, m: ViewMeasurer, {signal, onPart}: MeasureOptions): Promise<ViewCost> {
    const uncover = coverView(m.container);
    try {
        /** `count` frames and the wait for the card, in ms a frame: all of it, and the processor's share. */
        const batch = async (count: number): Promise<[number, number]> => {
            signal.throwIfAborted();
            const start = performance.now();
            for (let i = 0; i < count; i++) m.frame();
            const submitted = performance.now();
            await m.cardDone();
            const done = performance.now();
            await pause(0); // for a press on Cancel
            signal.throwIfAborted();
            return [(done - start) / count, (submitted - start) / count];
        };
        const cost = async (part: CostPart): Promise<PartCost> => {
            onPart(PART_NAMES[part]);
            await pause(0);
            const undo = part === "as-is" || part === "as-is-again" ? null : m.apply(part);
            try {
                await batch(1); // the first frame after a change makes what the others reuse
                const [once] = await batch(2);
                const frames = Math.max(1, Math.min(BATCH_MAX_FRAMES, Math.round(BATCH_MS / once)));
                const all: number[] = [], processor: number[] = [];
                for (let i = batches(); i > 0; i--) {
                    const [a, p] = await batch(frames);
                    all.push(a);
                    processor.push(p);
                }
                return {median: median(all), low: Math.min(...all), high: Math.max(...all), processor: median(processor)};
            } finally {
                undo?.();
                m.back();
            }
        };
        const onScreen = async (name: string, move: (step: number) => void): Promise<OnScreen | null> => {
            onPart(name);
            const gaps: number[] = [];
            let last = 0;
            const end = performance.now() + ON_SCREEN_MS;
            for (let step = 0; performance.now() < end; step++) {
                const before = m.drawn();
                move(step);
                const at = await nextFrame();
                signal.throwIfAborted();
                if (m.drawn() === before) continue;
                if (last) gaps.push(at - last);
                last = at;
            }
            m.back();
            if (!gaps.length) return null;
            return {average: gaps.reduce((a, b) => a + b, 0) / gaps.length, worst: sorted(gaps)[Math.floor(gaps.length * 0.95)]};
        };

        m.hold();
        const parts: ViewCost["parts"] = {"as-is": await cost("as-is")};
        const counts = m.counts();
        const pixels = m.size();
        for (const variant of m.variants) parts[variant] = await cost(variant);
        parts["as-is-again"] = await cost("as-is-again");
        m.release();
        await pause(300);
        const turning = await onScreen("Turning on screen", () => m.turn());
        const zooming = await onScreen("Zooming on screen", (step) => m.zoom(step % 60 < 30 ? 0.96 : 1 / 0.96));
        const told = viewFacts().gpu;
        // "WebGPU" is what stands in for an adapter the browser says nothing about.
        const name = told && told !== "WebGPU" ? told : null;
        return {
            view,
            card: {name, software: isSoftwareCard(name) || (view === "native" && useWebGpuAdapter.getState().fallback)},
            power: await power(),
            pixelRatio: globalThis.devicePixelRatio || 1,
            window: [globalThis.innerWidth, globalThis.innerHeight],
            pixels,
            samples: m.samples(),
            counts,
            modelTriangles: m.modelTriangles(),
            parts,
            turning,
            zooming,
        };
    } finally {
        uncover();
    }
}
