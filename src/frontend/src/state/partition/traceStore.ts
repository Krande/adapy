// The partition view's trace modes (`utils/partition/traceView.ts`): the contact / crevice check of
// the open run's input bodies, its limits (shown and set in the side panel, in mm and degrees) and
// the row picked in the list (a contact, a crevice or a change id).
//
// The check runs the convex-contact wasm module (`utils/clashContacts`) with a security margin of the
// crevice gap: its touching / overlapping pairs are the contacts, its near pairs the crevice
// candidates checked face by face (`contactCheck.ts`). A viewer without the module falls back to the
// same face check on every pair whose boxes are near.
import { create } from "zustand";

import {
  CREVICE_DEFAULT_MAX_ANGLE_DEG,
  CREVICE_DEFAULT_MAX_GAP_MM,
  creviceOptions,
  findCrevices,
  findFaceContacts,
  soupOf,
  splitConvexColumns,
  type BodySoup,
  type ContactItem,
  type CreviceItem,
  type CreviceOptions,
  type Joint,
} from "@/utils/partition/contactCheck";

export type CheckEngine = "wasm" | "js";

export interface TraceState {
  maxGapMm: number;
  maxAngleDeg: number;
  status: "idle" | "running" | "done" | "error";
  note: string | null;
  engine: CheckEngine | null;
  ms: number | null;
  /** What the results are of (run, limits, bodies): a different key runs the check again. */
  key: string | null;
  contacts: readonly ContactItem[];
  crevices: readonly CreviceItem[];
  /** The row picked in the list. */
  selected: string | null;
  select: (id: string | null) => void;
  setLimits: (p: { maxGapMm?: number; maxAngleDeg?: number }) => void;
  run: (input: { key: string; bodies: readonly BodySoup[]; mmPerUnit: number; joints: readonly Joint[] }) => Promise<void>;
  reset: () => void;
}

/** The face check in its worker (`contactCheck.worker.ts`), or on this thread where none starts. */
async function faceCheck() {
  try {
    const Comlink = await import("comlink");
    const { default: W } = await import("@/utils/partition/contactCheck.worker.ts?worker&inline");
    return Comlink.wrap<import("@/utils/partition/contactCheck.worker").ContactCheckAPI>(new W());
  } catch {
    return { crevices: (b: BodySoup[], o: CreviceOptions, p: [number, number][] | null, j: Joint[]) => findCrevices(b, o, p ?? undefined, j), faceContacts: findFaceContacts };
  }
}

let checker: ReturnType<typeof faceCheck> | null = null;

const EMPTY = { status: "idle" as const, note: null, engine: null, ms: null, key: null, contacts: [], crevices: [], selected: null };

/** The wasm module's contacts and near pairs, or null when this viewer has no module. */
async function wasmContacts(bodies: readonly BodySoup[], margin: number, mmPerUnit: number, touchTol: number) {
  try {
    const m = await import("@/utils/clashContacts/clashContacts");
    if (!(await m.clashContactsAvailable())) return null;
    const raw = await m.findConvexContacts(soupOf(bodies), { securityMargin: margin, minContactArea: 0, lineContactThickness: 1 / mmPerUnit });
    return splitConvexColumns(raw, bodies.map((b) => b.name), touchTol);
  } catch {
    return null;
  }
}

export const useTraceStore = create<TraceState>((set, get) => ({
  maxGapMm: CREVICE_DEFAULT_MAX_GAP_MM,
  maxAngleDeg: CREVICE_DEFAULT_MAX_ANGLE_DEG,
  ...EMPTY,
  select: (selected) => set({ selected }),
  setLimits: (p) => {
    const maxGapMm = p.maxGapMm !== undefined && Number.isFinite(p.maxGapMm) && p.maxGapMm > 0 ? p.maxGapMm : get().maxGapMm;
    const maxAngleDeg = p.maxAngleDeg !== undefined && Number.isFinite(p.maxAngleDeg) && p.maxAngleDeg > 0 && p.maxAngleDeg < 180 ? p.maxAngleDeg : get().maxAngleDeg;
    set({ maxGapMm, maxAngleDeg });
  },
  run: async ({ key, bodies, mmPerUnit, joints }) => {
    if (get().status === "running" && get().key === key) return;
    set({ status: "running", key, note: null, selected: null, ...(get().key !== key ? { contacts: [], crevices: [] } : {}) });
    const t0 = performance.now();
    try {
      const opts = creviceOptions(mmPerUnit, { maxGapMm: get().maxGapMm, maxAngleDeg: get().maxAngleDeg });
      const w = await wasmContacts(bodies, opts.maxGap, mmPerUnit, opts.touchTol);
      const check = await (checker ??= faceCheck());
      const plain = bodies.map((b) => ({ name: b.name, positions: Float32Array.from(b.positions) }));
      const contacts = w ? w.contacts : await check.faceContacts(plain, opts);
      const crevices = await check.crevices(plain, opts, w?.nearPairs ?? null, [...joints]);
      if (get().key !== key) return;
      set({ status: "done", engine: w ? "wasm" : "js", contacts, crevices, ms: performance.now() - t0 });
    } catch (e) {
      if (get().key === key) set({ status: "error", note: e instanceof Error ? e.message : String(e), contacts: [], crevices: [] });
    }
  },
  reset: () => set(EMPTY),
}));
