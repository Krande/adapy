// The open run's trace mode, rows and drawing (`utils/partition/traceView.ts`), from the partition
// and trace stores -- memoised on what they are made of, shared by the side panel, the colouring and
// the 3D overlay. `ensureTraceRun` starts the contact / crevice check when the mode needs it.
import { usePartitionStore, type PartitionState } from "@/state/partition/partitionStore";
import { useTraceStore, type TraceState } from "@/state/partition/traceStore";
import { cellResolver, traceChanges, type TraceChange } from "@/utils/partition/algorithmTrace";
import { mmPerUnit } from "@/utils/partition/contactCheck";
import { cellIdMapper } from "@/utils/partition/microFeatures";
import { isIgnored } from "@/utils/partition/excludes";
import { cellsOfPlates, inputBodies } from "@/utils/partition/studioPanes";
import { reportJoints, traceHighlight, traceModeOf, traceOverlay, traceRows, type TraceMode, type TraceOverlay, type TraceRow } from "@/utils/partition/traceView";

export interface TraceContext {
  readonly mode: TraceMode;
  readonly rows: readonly TraceRow[];
  readonly u: number;
  readonly highlight: { cells: Set<number>; picked: Set<number> };
  readonly overlay: TraceOverlay;
}

type Report = Record<string, unknown> | null | undefined;
const reportOf = (s: PartitionState): Report => s.feed?.report as Report;
export const unitsOf = (s: PartitionState) => mmPerUnit((reportOf(s)?.frame as { units?: unknown } | undefined)?.units);

let changesMemo: { report: Report; journal: unknown; out: TraceChange[] } | null = null;

/** Every modelling change of the open run and journal. */
export function openChanges(s: PartitionState = usePartitionStore.getState()): TraceChange[] {
  const report = reportOf(s);
  const journal = s.doc?.journal ?? [];
  if (changesMemo && changesMemo.report === report && changesMemo.journal === journal) return changesMemo.out;
  changesMemo = { report, journal, out: traceChanges(report, journal) };
  return changesMemo.out;
}

let memo: { key: unknown[]; out: TraceContext | null } | null = null;

/** The trace context of the current display mode, or null when it is not a trace mode. */
export function traceContext(s: PartitionState = usePartitionStore.getState(), t: TraceState = useTraceStore.getState()): TraceContext | null {
  const mode = traceModeOf(s.colourBy);
  if (!mode || !s.index) return null;
  const key = [s.colourBy, s.index, reportOf(s), s.doc?.journal, t.contacts, t.crevices, t.selected];
  if (memo && memo.key.length === key.length && memo.key.every((k, i) => k === key[i])) return memo.out;
  const index = s.index;
  const u = unitsOf(s);
  const resolve = cellResolver(index, cellIdMapper(index, s.feed?.report), (b) => cellsOfPlates(index, [b]), index.tol * 10 + 1 / u);
  const rows = traceRows(mode, { contacts: t.contacts, crevices: t.crevices, changes: mode.kind === "algo" ? openChanges(s) : [] }, (x) => resolve({ id: "", algorithm: "", origin: "algorithm", kind: "", source: "adjustments", status: "", params: {}, ...x }), u);
  const out: TraceContext = { mode, rows, u, highlight: traceHighlight(rows, t.selected), overlay: traceOverlay(mode, { contacts: t.contacts, crevices: t.crevices, changes: [] }, rows, t.selected) };
  memo = { key, out };
  return out;
}

/** The run key of the contact / crevice check for the open run and limits. */
export function traceRunKey(s: PartitionState, t: TraceState): string {
  return `${s.key ?? ""}|${s.feed?.runId ?? ""}|${t.maxGapMm}|${t.maxAngleDeg}|${(s.excludes ?? []).length}`;
}

/** Run the contact / crevice check when the mode is contacts or crevices and it has not run on this
 *  run with these limits (`force`: again anyway). The input bodies, ignored ones left out. */
export function ensureTraceRun(force = false): void {
  const s = usePartitionStore.getState();
  const t = useTraceStore.getState();
  const mode = traceModeOf(s.colourBy);
  if (!s.index || !mode || mode.kind === "algo") return;
  const key = traceRunKey(s, t);
  if (!force && t.key === key && t.status !== "idle") return;
  const ignored = s.excludes ?? [];
  const bodies = inputBodies(s.inputGlb, s.index, s.result)
    .filter((b) => !(ignored.length && isIgnored(ignored, b.name)))
    .map((b) => ({ name: b.name, positions: b.positions }));
  void t.run({ key, bodies, mmPerUnit: unitsOf(s), joints: reportJoints(reportOf(s)) });
}
