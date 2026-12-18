// "Open in FEA Studio": the real wiring of `partitionSelection.ts` -- the selection read from the
// scene's stores, the route, the job toast, and the finished run opened in FEM > Partition. Used by
// the Scene's right-click menu (on the rows it was opened for) and the command palette (on the
// viewport's selection).

import type { TreeNodeData } from "@/components/tree_view/CustomNode";
import { Mode } from "@/layout/modes";
import { setShellMode } from "@/layout/shellModes";
import { runtime } from "@/runtime/config";
import { conversionApi } from "@/services/api/conversion";
import { femPartitionApi } from "@/services/api/femPartition";
import { filesApi } from "@/services/api/files";
import { trackJob } from "@/services/jobTracking";
import { useAssetBrowserStore } from "@/state/assetBrowserStore";
import { useConversionStore, type ConvertStatus } from "@/state/conversionStore";
import { useObjectInfoStore } from "@/state/objectInfoStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { scopeUrlPart, useScopeStore } from "@/state/scopeStore";
import { useTreeViewStore } from "@/state/treeViewStore";
import { planSelectionExport, resolveSelectedRow, type SelectionExportPlan } from "@/utils/export/selectionExport";
import { captureRows, captureSelection } from "@/utils/groups/groupScene";
import { buildTreeIndices } from "@/utils/tree_view/treeGraph";
import { activeViewport } from "@/viewport/api/viewportApi";

import {
  describePartitionError,
  partitionRunOpenInput,
  planPartitionSelection,
  runPartitionSelection,
  type PartitionSelectionPlan,
} from "./partitionSelection";

export const OPEN_IN_FEA_STUDIO_LABEL = "Open in FEA Studio";

/** The plan for `rows` (the Scene menu's rows), or -- without -- for the viewport's selection. */
export function planOpenInFeaStudio(rows?: readonly TreeNodeData[]): PartitionSelectionPlan {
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
  return planPartitionSelection({
    restMode,
    single,
    members: captured.members,
    captureReason: captured.reason,
    loadedAssets,
    label: rows && rows.length === 1 ? rows[0].name : undefined,
  });
}

/** Why "Open in FEA Studio" is unavailable for `rows` (or the selection), or null. */
export function openInFeaStudioBlocker(rows?: readonly TreeNodeData[]): string | null {
  const plan = planOpenInFeaStudio(rows);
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

const inFlight = new Map<string, Promise<void>>();

/** Partition the selection's solid bodies on the server and open the run in FEM > Partition. */
export async function openSelectionInFeaStudio(rows?: readonly TreeNodeData[]): Promise<void> {
  const plan = planOpenInFeaStudio(rows);
  if (!plan.ok) {
    reportFailure("selection", plan.reason);
    return;
  }
  const scope = scopeUrlPart(useScopeStore.getState().current);
  const body = { ...plan.body, tag: "selection" };
  const dedupe = `${scope}:${JSON.stringify(body)}`;
  const running = inFlight.get(dedupe);
  if (running) return running;
  const run = (async () => {
    // Once a job is tracked its own toast row says how it failed; before that, this does.
    let tracked = false;
    try {
      const out = await runPartitionSelection(
        {
          api: {
            partitionFromSelection: (s, b) => femPartitionApi.partitionFromSelection(s, b),
            async jobStatus(jobId) {
              const status = await conversionApi.convertStatus(jobId);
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
        plan.label,
      );
      tracked = false; // the job is done: a failure to open its files is this flow's to say
      const input = await partitionRunOpenInput(out.runPrefix, (key) => filesApi.getBlob(scope, key));
      usePartitionStore.getState().open(input);
      setShellMode(Mode.FemPartition);
    } catch (e) {
      console.error(`${OPEN_IN_FEA_STUDIO_LABEL} failed:`, e);
      if (!tracked) reportFailure(plan.label, describePartitionError(e));
    }
  })();
  inFlight.set(dedupe, run);
  try {
    await run;
  } finally {
    inFlight.delete(dedupe);
  }
}
