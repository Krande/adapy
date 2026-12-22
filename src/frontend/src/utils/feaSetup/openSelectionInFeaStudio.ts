// "Open in FEA Studio": the real wiring of `partitionSelection.ts` -- the selection read from the
// scene's stores, the route, the job toast, and FEM > Partition, switched to at once and showing the
// selection being opened (`selectionOpenStore`) until the finished run is opened in it. Used by
// the Scene's right-click menu (on the rows it was opened for) and the command palette (on the
// viewport's selection).

import type { TreeNodeData } from "@/components/tree_view/CustomNode";
import { runtime } from "@/runtime/config";
import { confirmDialog } from "@/plugins/dialogs";
import { clashCheckApi, type WireGeometryProvider } from "@/services/api/clashCheck";
import { conversionApi } from "@/services/api/conversion";
import { femPartitionApi } from "@/services/api/femPartition";
import { filesApi } from "@/services/api/files";
import { trackJob } from "@/services/jobTracking";
import { useAssetBrowserStore } from "@/state/assetBrowserStore";
import { useConversionStore, type ConvertStatus } from "@/state/conversionStore";
import { useObjectInfoStore } from "@/state/objectInfoStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { beginSelectionOpen, endSelectionOpen, isSelectionOpening, updateSelectionOpen } from "@/state/partition/selectionOpenStore";
import { rememberSelectionRun } from "@/state/partition/selectionRunStore";
import { providerName } from "@/state/providerNamesStore";
import { scopeUrlPart, useScopeStore } from "@/state/scopeStore";
import { useTreeViewStore } from "@/state/treeViewStore";
import { planSelectionExport, resolveSelectedRow, type SelectionExportPlan } from "@/utils/export/selectionExport";
import { captureRows, captureSelection } from "@/utils/groups/groupScene";
import { buildTreeIndices } from "@/utils/tree_view/treeGraph";
import { activeViewport } from "@/viewport/api/viewportApi";

import { enterPartitionMode } from "./partitionMode";
import {
  confirmGeometryCoverage,
  describePartitionError,
  partitionRunOpenInput,
  planPartitionSelection,
  runPartitionSelection,
  type PartitionSelectionPlan,
} from "./partitionSelection";

export const OPEN_IN_FEA_STUDIO_LABEL = "Open in FEA Studio";

type PartitionSelectionArgs = Parameters<typeof planPartitionSelection>[0];

/** The providers the server can read into objects; null when it cannot say (an older server). */
export async function readableProviders(): Promise<readonly WireGeometryProvider[] | null> {
  if (!runtime.isRestMode()) return null;
  try {
    return await clashCheckApi.listGeometryProviders(scopeUrlPart(useScopeStore.getState().current));
  } catch {
    return null;
  }
}

/** `rows` (the Scene menu's rows), or -- without -- the viewport's selection, as it is now. */
function readSelection(rows?: readonly TreeNodeData[]): PartitionSelectionArgs {
  const treeData = useTreeViewStore.getState().treeData;
  const indices = treeData ? buildTreeIndices(treeData) : null;
  const loadedAssets = useAssetBrowserStore.getState().loaded;
  const restMode = runtime.isRestMode();
  let row: TreeNodeData | null;
  let captured: ReturnType<typeof captureSelection>;
  if (rows && rows.length) {
    row = rows.length === 1 ? rows[0] : null;
    captured = captureRows(rows);
  } else {
    const info = useObjectInfoStore.getState();
    const tv = useTreeViewStore.getState();
    const ranges: [string, string][] = (activeViewport()?.selection() ?? []).map((ref) => [ref.model, ref.id]);
    row = resolveSelectedRow({ indices, selectedNodeId: info.selectedNodeId, name: info.name, ranges, findByRange: tv.findNodeByRangeId });
    captured = captureSelection();
  }
  const single: SelectionExportPlan | null = row ? planSelectionExport({ restMode, row, indices, loadedAssets }) : null;
  return {
    restMode,
    single,
    members: captured.members,
    captureReason: captured.reason,
    loadedAssets,
    label: rows && rows.length === 1 ? rows[0].name : undefined,
  };
}

/** Why "Open in FEA Studio" is unavailable for `rows`, or null. `providers`: `readableProviders`,
 *  null until it has answered. */
export function openInFeaStudioBlocker(
  rows: readonly TreeNodeData[],
  providers: readonly WireGeometryProvider[] | null,
): string | null {
  const plan: PartitionSelectionPlan = planPartitionSelection({ ...readSelection(rows), providers });
  return plan.ok ? null : plan.reason;
}

/** A failure before any job existed (the route refused): shown in the job toast all the same. */
function reportFailure(label: string, message: string): void {
  useConversionStore.getState().setJob(`fea-studio:${Date.now()}`, {
    sourceKey: `Partition: ${label}`,
    jobId: "",
    derivedKey: "",
    status: "error" as ConvertStatus,
    progress: 0,
    stage: "request",
    error: message,
    startedAt: Date.now(),
  });
}

/** The requests under way by selection; `opening` once the partition mode shows it. */
const inFlight = new Map<string, { run: Promise<void>; opening: number | null }>();

/** Switch to FEM > Partition and open the selection in it: its solid bodies partitioned on the server. */
export async function openSelectionInFeaStudio(rows?: readonly TreeNodeData[]): Promise<void> {
  // Read before anything is waited for: the selection may change meanwhile.
  const selection = readSelection(rows);
  const scope = scopeUrlPart(useScopeStore.getState().current);
  const dedupe = `${scope}:${JSON.stringify([selection.members, selection.single, selection.label])}`;
  const running = inFlight.get(dedupe);
  // One given up, or replaced by another selection since, no longer opens: it is asked for anew.
  if (running && (running.opening === null || isSelectionOpening(running.opening))) {
    if (running.opening !== null) await enterPartitionMode();
    return running.run;
  }
  const entry: { run: Promise<void>; opening: number | null } = { run: Promise.resolve(), opening: null };
  const run = (async () => {
    // Once a job is tracked its own toast row says how it failed; before that, this does.
    let tracked = false;
    let label = selection.label || "selection";
    try {
      const plan = planPartitionSelection({ ...selection, providers: await readableProviders() });
      if (!plan.ok) {
        reportFailure(label, plan.reason);
        return;
      }
      label = plan.label;
      const token = (entry.opening = beginSelectionOpen(label, plan.count));
      // On screen before anything is asked of the server.
      const back = await enterPartitionMode();
      if (plan.geometryProvider) {
        const go = await confirmGeometryCoverage(
          {
            geometryPlan: (members, geometryProvider) =>
              clashCheckApi.geometryPlan(scope, { target: { kind: "group", name: plan.label, members }, geometryProvider }),
            confirm: ({ title, body }) => confirmDialog({ title, body, confirmLabel: "Open without them" }),
            providerName,
          },
          selection.members,
          plan.geometryProvider,
        );
        if (!go) {
          endSelectionOpen(token);
          back();
          return;
        }
        label = `${plan.label} · from ${providerName(plan.geometryProvider)}`;
        updateSelectionOpen(token, { label });
      }
      updateSelectionOpen(token, { stage: "Asking the server for the partition" });
      const body = { ...plan.body, tag: "selection" };
      const out = await runPartitionSelection(
        {
          api: {
            partitionFromSelection: (s, b) => femPartitionApi.partitionFromSelection(s, b),
            async jobStatus(jobId) {
              const status = await conversionApi.convertStatus(jobId);
              updateSelectionOpen(token, { stage: status.stage || status.status, progress: status.progress });
              return { status: status.status, error: status.error };
            },
          },
          trackJob: (opts) => {
            tracked = true;
            trackJob({ ...opts, scopeUrl: scope });
          },
        },
        scope,
        body,
        label,
      );
      tracked = false; // the job is done: a failure to open its files is this flow's to say
      // Dismissed, or a newer selection asked for: its run is not opened over what is there now.
      if (!isSelectionOpening(token)) return;
      updateSelectionOpen(token, { stage: "Loading the partition", progress: 1 });
      const input = await partitionRunOpenInput(out.runPrefix, (key) => filesApi.getBlob(scope, key));
      if (!isSelectionOpening(token)) return;
      usePartitionStore.getState().open(input);
      const { key, error } = usePartitionStore.getState();
      if (key !== input.key) throw new Error(error ?? "the partition could not be read");
      rememberSelectionRun(input.key, { scope, body, label });
      endSelectionOpen(token);
    } catch (e) {
      console.error(`${OPEN_IN_FEA_STUDIO_LABEL} failed:`, e);
      const message = describePartitionError(e);
      if (entry.opening !== null) updateSelectionOpen(entry.opening, { error: message });
      if (!tracked) reportFailure(label, message);
    }
  })();
  entry.run = run;
  inFlight.set(dedupe, entry);
  try {
    await run;
  } finally {
    if (inFlight.get(dedupe) === entry) inFlight.delete(dedupe);
  }
}
