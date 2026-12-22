// "Create mesh" (the Hex mesh pane): the bodies of a run opened from a selection, partitioned and
// meshed on the server. The answer is a run of its own, whose cells need not be the open run's, so
// it is opened as a whole in the open run's place.

import { conversionApi } from "@/services/api/conversion";
import { femPartitionApi } from "@/services/api/femPartition";
import { filesApi } from "@/services/api/files";
import { trackJob } from "@/services/jobTracking";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { rememberSelectionRun, setMeshRequest, useSelectionRunStore, type MeshRequest } from "@/state/partition/selectionRunStore";

import { describePartitionError, partitionRunOpenInput, runPartitionSelection } from "./partitionSelection";

const STARTING: MeshRequest = { stage: "Asking the server for the mesh", progress: null, error: null, ready: null };

/** Whether opening another run would lose something made on the open one. */
function hasOwnWork(): boolean {
  const s = usePartitionStore.getState();
  return s.dirty || s.notes.size > 0;
}

/** Mesh the selection of the run open under `key`, and open the meshed run if that run is still the
 *  one on screen, with nothing edited or noted on it; otherwise it waits for `openMeshedRun`. */
export async function createMesh(key: string): Promise<void> {
  const { runs, meshes } = useSelectionRunStore.getState();
  const run = runs[key];
  if (!run || (meshes[key] && !meshes[key].error)) return;
  setMeshRequest(key, STARTING);
  try {
    const out = await runPartitionSelection(
      {
        api: {
          partitionFromSelection: (scope, body) => femPartitionApi.partitionFromSelection(scope, body),
          async jobStatus(jobId) {
            const status = await conversionApi.convertStatus(jobId);
            setMeshRequest(key, { ...STARTING, stage: status.stage || status.status, progress: status.progress });
            return { status: status.status, error: status.error };
          },
        },
        trackJob: (opts) => trackJob({ ...opts, label: `Mesh: ${run.label}`, scopeUrl: run.scope }),
      },
      run.scope,
      { ...run.body, mesh: true },
      run.label,
    );
    setMeshRequest(key, { stage: "Done", progress: 1, error: null, ready: out.runPrefix });
  } catch (e) {
    console.error("Create mesh failed:", e);
    setMeshRequest(key, { ...STARTING, error: describePartitionError(e) });
    return;
  }
  if (usePartitionStore.getState().key === key && !hasOwnWork()) await openMeshedRun(key, true);
}

/** Open the finished mesh of the run open under `key`. `unlessEdited`: not over work begun while its
 *  files were read. */
export async function openMeshedRun(key: string, unlessEdited = false): Promise<void> {
  const { runs, meshes } = useSelectionRunStore.getState();
  const run = runs[key];
  const prefix = meshes[key]?.ready;
  if (!run || !prefix) return;
  try {
    const input = await partitionRunOpenInput(prefix, (k) => filesApi.getBlob(run.scope, k));
    if (!input.meshVol && !input.meshGlb) throw new Error("the server finished without a mesh");
    // Another run was opened meanwhile: this one stays ready.
    if (usePartitionStore.getState().key !== key || (unlessEdited && hasOwnWork())) return;
    usePartitionStore.getState().open(input);
    const { key: opened, error } = usePartitionStore.getState();
    if (opened !== input.key) throw new Error(error ?? "the meshed run could not be read");
    rememberSelectionRun(input.key, run);
    setMeshRequest(key, null);
  } catch (e) {
    console.error("Opening the mesh failed:", e);
    setMeshRequest(key, { ...STARTING, error: describePartitionError(e) });
  }
}
