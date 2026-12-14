// Partition mode "Verify" store: runs the volume-diff and geometric deviation check off the main
// thread (`verifyDiff.worker.ts`), holds the computed diff data + visualization options, opens the
// final "verify" viewport pane, and resets/re-runs when the open partition changes.

import { create } from "zustand";

import {
  computeVerifyDiff,
  extractMeshExteriorSoup,
  type VerifyDiffData,
  type VerifyDiffInput,
  type VerifyViewOptions,
  type VerifyVisMode,
} from "@/utils/partition/verifyDiff";
import { isIgnored } from "@/utils/partition/excludes";
import { inputBodies, meshBodies } from "@/utils/partition/studioPanes";

import { usePartitionPanelStore } from "./partitionPanelStore";
import { usePartitionStore } from "./partitionStore";

export type VerifyStatus = "idle" | "running" | "ready" | "error";

export interface VerifyState extends VerifyViewOptions {
  status: VerifyStatus;
  error: string | null;
  runKey: string | null;
  data: VerifyDiffData | null;
  /** Whether ignored/excluded input bodies are included in the original-model comparison (default false). */
  includeExcluded: boolean;

  runVerify: (opts?: { openPane?: boolean }) => Promise<void>;
  reset: () => void;
  setMode: (mode: VerifyVisMode) => void;
  setTolMm: (tolMm: number) => void;
  setMaxScaleMm: (maxScaleMm: number | null) => void;
  setShowFilled: (show: boolean) => void;
  setShowMissing: (show: boolean) => void;
  setShowGhost: (show: boolean) => void;
  setIncludeExcluded: (include: boolean) => void;
}

interface WorkerClient {
  compute: (input: VerifyDiffInput) => Promise<VerifyDiffData>;
}

async function createWorkerClient(): Promise<WorkerClient> {
  try {
    const Comlink = await import("comlink");
    const { default: W } = await import("@/utils/partition/verifyDiff.worker.ts?worker&inline");
    const proxy = Comlink.wrap<import("@/utils/partition/verifyDiff.worker").VerifyDiffWorkerAPI>(new W());
    return {
      compute: (input: VerifyDiffInput) => {
        // Clone typed arrays so transferable buffers never detach store/cache data on the main thread.
        const origBodies = input.origBodies.map((b) => ({ name: b.name, positions: new Float32Array(b.positions) }));
        const meshPositions = new Float32Array(input.meshPositions);
        const transferables: Transferable[] = [meshPositions.buffer, ...origBodies.map((b) => b.positions.buffer)];
        const payload: VerifyDiffInput = { ...input, origBodies, meshPositions };
        return proxy.compute(Comlink.transfer(payload, transferables));
      },
    };
  } catch {
    return { compute: async (input) => computeVerifyDiff(input) };
  }
}

let workerClient: Promise<WorkerClient> | null = null;
let inFlight: { key: string; promise: Promise<void> } | null = null;

function concatFloat32Arrays(parts: readonly Float32Array[]): Float32Array {
  let total = 0;
  for (const p of parts) total += p.length;
  const out = new Float32Array(total);
  let at = 0;
  for (const p of parts) {
    out.set(p, at);
    at += p.length;
  }
  return out;
}

const DEFAULT_VIEW: VerifyViewOptions = {
  mode: "filled-missing",
  tolMm: 1.0,
  maxScaleMm: null,
  showFilled: true,
  showMissing: true,
  showGhost: true,
};

export const useVerifyStore = create<VerifyState>((set, get) => ({
  status: "idle",
  error: null,
  runKey: null,
  data: null,
  includeExcluded: false,
  ...DEFAULT_VIEW,

  runVerify: async (opts) => {
    const ps = usePartitionStore.getState();
    const { key, index, result, feed, inputGlb, meshVol, meshGlb, excludes } = ps;
    const includeExcluded = get().includeExcluded;
    if (!key || !index) {
      if (opts?.openPane !== false) usePartitionPanelStore.getState().setPane("verify", true);
      set({ status: "error", error: "No partition model is open.", data: null, runKey: null });
      return;
    }
    if (!meshVol && !meshGlb) {
      if (opts?.openPane !== false) usePartitionPanelStore.getState().setPane("verify", true);
      set({ status: "error", error: "No meshed model (mesh.vol.bin or mesh.glb) is available to verify.", data: null, runKey: null });
      return;
    }

    const meshSig = meshVol ? `vol:${meshVol.elementCount}:${meshVol.nodes.length}` : `glb:${meshGlb!.byteLength}`;
    const exSig = excludes ? excludes.map((e) => `${e.match}:${String(e.value)}`).join(",") : "";
    const nextKey = `${key}|${meshSig}|ex:${includeExcluded ? 1 : 0}:${exSig}`;
    if (get().status === "running" && get().runKey === nextKey && inFlight?.key === nextKey) {
      if (opts?.openPane !== false) usePartitionPanelStore.getState().setPane("verify", true);
      return inFlight.promise;
    }

    // Mark running BEFORE opening the verify pane so the pane-open subscriber never spawns a duplicate run.
    set({ status: "running", error: null, runKey: nextKey });
    if (opts?.openPane !== false) {
      usePartitionPanelStore.getState().setPane("verify", true);
    }

    const task = (async () => {
      try {
        const allBodies = inputBodies(inputGlb, index, result, feed?.report?.bodies);
        const reportExcluded = new Set<string>();
        for (const rb of feed?.report?.bodies ?? []) {
          if (rb.status === "excluded" || rb.status === "ignored") reportExcluded.add(rb.name);
        }
        const reportExRules = (feed?.report as { excludes?: readonly { resolved?: readonly unknown[] }[] } | null | undefined)?.excludes;
        if (Array.isArray(reportExRules)) {
          for (const rule of reportExRules) {
            if (Array.isArray(rule?.resolved)) {
              for (const n of rule.resolved) reportExcluded.add(String(n));
            }
          }
        }
        const bodies = includeExcluded
          ? allBodies
          : allBodies.filter(
              (b) =>
                b.metadata?.run_status !== "excluded" &&
                b.metadata?.run_status !== "ignored" &&
                !reportExcluded.has(b.name) &&
                !(excludes && isIgnored(excludes, b.name)),
            );
        const origBodies = (bodies.length ? bodies : allBodies).map((b) => ({ name: b.name, positions: b.positions }));
        const meshPositions = meshVol
          ? extractMeshExteriorSoup(meshVol)
          : concatFloat32Arrays(meshBodies(meshGlb!).map((b) => b.positions));

        if (!origBodies.length || !meshPositions.length) {
          if (get().runKey === nextKey) {
            set({ status: "error", error: "Input solids or mesh exterior contains no triangles.", data: null });
          }
          return;
        }

        const client = await (workerClient ??= createWorkerClient());
        const data = await client.compute({ origBodies, meshPositions });
        if (get().runKey !== nextKey) return;
        set({ status: "ready", data, error: null });
      } catch (e) {
        if (get().runKey !== nextKey) return;
        set({ status: "error", error: e instanceof Error ? e.message : String(e), data: null });
      } finally {
        if (inFlight?.key === nextKey) inFlight = null;
      }
    })();

    inFlight = { key: nextKey, promise: task };
    return task;
  },

  reset: () => {
    inFlight = null;
    set({ status: "idle", error: null, runKey: null, data: null });
  },
  setMode: (mode) => set({ mode }),
  setTolMm: (tolMm) => set({ tolMm: Number.isFinite(tolMm) && tolMm >= 0 ? tolMm : get().tolMm }),
  setMaxScaleMm: (maxScaleMm) =>
    set({ maxScaleMm: maxScaleMm === null || (Number.isFinite(maxScaleMm) && maxScaleMm > 0) ? maxScaleMm : get().maxScaleMm }),
  setShowFilled: (showFilled) => set({ showFilled }),
  setShowMissing: (showMissing) => set({ showMissing }),
  setShowGhost: (showGhost) => set({ showGhost }),
  setIncludeExcluded: (includeExcluded) => {
    if (get().includeExcluded === includeExcluded) return;
    set({ includeExcluded });
    if (get().status === "ready" || usePartitionPanelStore.getState().panes.verify) {
      void get().runVerify({ openPane: false });
    }
  },
}));

// Keep verify results synchronized with the open partition document and mesh: reset when switching
// partitions, and auto-run if the verify viewport pane is currently open.
usePartitionStore.subscribe((s, prev) => {
  if (
    s.key !== prev.key ||
    s.meshVol !== prev.meshVol ||
    s.meshGlb !== prev.meshGlb ||
    s.inputGlb !== prev.inputGlb ||
    s.excludes !== prev.excludes ||
    s.feed?.report !== prev.feed?.report
  ) {
    useVerifyStore.getState().reset();
    if (s.key && s.index && (s.meshVol || s.meshGlb) && usePartitionPanelStore.getState().panes.verify) {
      void useVerifyStore.getState().runVerify({ openPane: false });
    }
  }
});

// Opening the Verify pane from the toolbar or Window menu kicks off verification when idle.
usePartitionPanelStore.subscribe((s, prev) => {
  if (s.panes.verify && !prev.panes.verify) {
    const vs = useVerifyStore.getState();
    const ps = usePartitionStore.getState();
    if (vs.status === "idle" && ps.key && ps.index && (ps.meshVol || ps.meshGlb)) {
      void vs.runVerify({ openPane: false });
    }
  }
});
