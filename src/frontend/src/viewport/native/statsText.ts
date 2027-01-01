// What the stats panel of the three.js-free viewport says in text: its numbers, and what Copy stats puts on the
// clipboard.
import {nativeMsaaChoice, usePerfStore} from "@/state/perfStore";
import type {PanelCounters} from "./cullCounts";
import type {FrameSummary} from "./frameStats";

/** null: not known. */
export const count = (n: number | null) => (n === null ? "–" : n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : `${n}`);
export const ms = (v: number | null) => (v === null ? "–" : v.toFixed(v < 10 ? 2 : 1));
export const samplesText = (n: number) => `${n} sample${n === 1 ? "" : "s"}`;

/** Per second: animation-frame callbacks the browser ran, frames drawn, pointer moves. */
export interface FrameRates {
    callbacks: number;
    drawn: number;
    moves: number;
}

export interface PanelStats {
    summary: FrameSummary | null;
    rates: FrameRates | null;
    counters: PanelCounters | null;
    heap: number | null;
    /** Samples a pixel of the frame drawn last. */
    samples: number;
    environment: Record<string, string | number | boolean | null>;
}

export function statsText({summary: s, rates, counters, heap, samples, environment}: PanelStats): string {
    const lines = [
        `ada viewer stats, ${new Date().toISOString()}`,
        `${s?.idle ? "idle" : s?.fps ? `${s.fps.toFixed(1)} fps` : "–"} · frame p50 ${ms(s?.p50 ?? null)} · p95 ${ms(s?.p95 ?? null)} · max ${ms(s?.max ?? null)} ms`,
        `cpu ${ms(s?.cpuMs ?? null)} ms · gpu ${ms(s?.gpuMs ?? null)} ms`,
    ];
    if (rates) lines.push(`raf ${rates.callbacks.toFixed(0)} · drawn ${rates.drawn.toFixed(0)} · moves ${rates.moves.toFixed(0)} /s`);
    if (counters) {
        lines.push(`tris ${counters.trianglesDrawn ?? "–"} / ${counters.trianglesTotal} · clusters ${counters.clustersDrawn ?? "–"} / ${counters.clustersTotal} (occluded ${counters.clustersOccluded ?? "–"})`);
        lines.push(`draws ${counters.drawCalls} · cull ${counters.cullMs.toFixed(2)} ms · gpu-culled ${counters.gpuCulled} · instances ${counters.instances} · geometries ${counters.geometries}`);
    }
    lines.push(`edge smoothing (MSAA) ${nativeMsaaChoice(usePerfStore.getState().nativeMsaa).label} · last frame ${samplesText(samples)}`);
    if (heap !== null) lines.push(`js heap ${(heap / 1048576).toFixed(0)} MB`);
    lines.push(`env: ${Object.entries(environment).map(([k, v]) => `${k}=${v}`).join(", ")}`);
    return lines.join("\n");
}
