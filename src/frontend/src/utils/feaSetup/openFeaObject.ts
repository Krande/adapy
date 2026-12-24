// Shared helpers to open a self-contained ADA FEA Object (`.adafea`) into Studio:
//   - `openFeaObjectLatest`: plain left-click in Storage Explorer — loads the object and always
//     opens its latest FEA solver result (.odb / .rmed / .sin) in FEM > Results (falling back to
//     FEM > FEA Setup when no solver run exists yet).
//   - `openFeaObjectInStudio`: opens the full raw/adjusted/partitioned geometry, volume mesh, and
//     FEA setup into FEM > Partition or FEM > FEA Setup.

import { Mode } from "@/layout/modes";
import { setShellMode } from "@/layout/shellModes";
import type { ScopeUrl } from "@/services/api/client";
import { filesApi } from "@/services/api/files";
import { feaObjectRuns, getFeaObject, resultArtefacts, type FeaObject } from "@/services/simulations/feaObject";
import { useFeaSetupStore } from "@/state/feaSetup/feaSetupStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { enterPartitionMode } from "@/utils/feaSetup/partitionMode";
import { parseFeaSetupDoc } from "@/utils/feaSetup/types";

/** Pick the storage key of the newest completed solver result attached to `obj`, if any. */
export function latestEmbeddedResultKey(obj: FeaObject): string | null {
  const candidates = (obj.runs ?? []).filter((r) => r.status === "done" && !!r.result_key);
  if (!candidates.length) return null;
  const sorted = [...candidates].sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));
  return sorted[0].result_key ?? null;
}

const inFlightStudioOpens = new Map<string, Promise<FeaObject>>();

export async function openFeaObjectInStudio(
  scope: ScopeUrl,
  key: string,
  targetMode?: Parameters<typeof setShellMode>[0],
  preloadedObject?: FeaObject,
): Promise<FeaObject> {
  const dedupeKey = `${scope}/${key}`;
  const existing = inFlightStudioOpens.get(dedupeKey);
  if (existing) {
    const obj = await existing;
    if (targetMode) setShellMode(targetMode);
    return obj;
  }

  const run = (async (): Promise<FeaObject> => {
    const object = preloadedObject ?? (await getFeaObject(scope, key)).object;
    const getOpt = (k?: string) => (k ? filesApi.getBlob(scope, k).catch(() => null) : Promise.resolve(null));
    const topoKey = object.partition?.topo_key ?? object.source_cad?.partition_key;

    const [meshBuf, meshGlbBuf, glbBuf, partDocBuf, inGlbBuf, inTopoBuf, adjGlbBuf, adjTopoBuf] = await Promise.all([
      filesApi.getBlob(scope, object.mesh.key),
      getOpt(object.mesh.glb_key),
      getOpt(topoKey),
      getOpt(object.partition?.partition_doc_key),
      getOpt(object.source_cad?.input_glb_key),
      getOpt(object.source_cad?.input_topo_key),
      getOpt(object.source_cad?.adjusted_glb_key),
      getOpt(object.source_cad?.adjusted_key),
    ]);

    const partJsonText = partDocBuf ? new TextDecoder().decode(partDocBuf) : null;
    if (glbBuf) {
      usePartitionStore.getState().open({
        key,
        partitionJson: partJsonText,
        glb: glbBuf,
        meshGlb: meshGlbBuf,
        meshVol: meshBuf,
        inputGlb: inGlbBuf,
        adjustedGlb: adjGlbBuf,
        inputTopoGlb: inTopoBuf,
        adjustedTopoGlb: adjTopoBuf,
      });
    } else {
      usePartitionStore.getState().openMeshOnly({ key, name: object.name, meshVol: meshBuf });
    }

    const fea = useFeaSetupStore.getState();
    if (object.fea_setup) {
      fea.loadDoc(parseFeaSetupDoc(object.fea_setup), {
        sourceKey: key,
        dirty: false,
        note: `Opened ${object.name} (rev ${object.revision})`,
      });
    } else {
      fea.syncSource(key, { name: object.name });
    }
    fea.setActiveFeaObject(key, object);

    if (targetMode) {
      setShellMode(targetMode);
    }
    return object;
  })();

  inFlightStudioOpens.set(dedupeKey, run);
  try {
    return await run;
  } finally {
    if (inFlightStudioOpens.get(dedupeKey) === run) {
      inFlightStudioOpens.delete(dedupeKey);
    }
  }
}

/** Open an `.adafea` object in FEM > Partition, from whichever UI is up. */
export async function openFeaObjectInPartition(scope: ScopeUrl, key: string): Promise<FeaObject> {
  await enterPartitionMode();
  return openFeaObjectInStudio(scope, key);
}

/** Open an `.adafea` object from Storage Explorer, always showing its latest FEA results when
 *  available (and warming up its partition/FEA setup state so mode switching works seamlessly). */
export async function openFeaObjectLatest(scope: ScopeUrl, key: string): Promise<FeaObject> {
  const { object } = await getFeaObject(scope, key);
  const fea = useFeaSetupStore.getState();
  fea.setActiveFeaObject(key, object);
  if (object.fea_setup) {
    fea.loadDoc(parseFeaSetupDoc(object.fea_setup), {
      sourceKey: key,
      dirty: false,
      note: `Opened ${object.name} (rev ${object.revision})`,
    });
  }

  let latestKey = latestEmbeddedResultKey(object);
  if (!latestKey) {
    // Also check simulation-batch runs filed under `fea-<object.id>`
    try {
      const batchRuns = await feaObjectRuns(scope, object);
      const done = [...batchRuns]
        .filter((r) => r.status === "done")
        .sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));
      for (const run of done) {
        const arts = resultArtefacts(run);
        if (arts.length) {
          latestKey = arts[0].key;
          break;
        }
      }
    } catch {
      // ignore if simulations endpoint unavailable
    }
  }

  if (latestKey) {
    setShellMode(Mode.FemResults);
    const { load_fea_with_defaults } = await import("@/utils/scene/handlers/load_fea_streaming");
    await load_fea_with_defaults(latestKey);
    // Warm up the partition & FEA setup stores in the background, reusing the fetched `object`
    void openFeaObjectInStudio(scope, key, undefined, object).catch(() => undefined);
    return object;
  }

  // No solver runs yet — open directly in FEA Setup so the user can assign BCs/loads and solve
  return openFeaObjectInStudio(scope, key, Mode.FemSetup, object);
}
