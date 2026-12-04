// "Run FEA on this…": offer a mesh -- or an ADA Studio FEA object (`.adafea`) -- in the open scope as a
// `fem-model` subject and open the Simulations panel, where the FEA providers that accept the kind are
// listed first and a run is started ON it. The panel and the providers do the rest; this only offers.
// An FEA object is offered with its run batch (`fea-<id>`), so every run started on it is filed there.

import { CORE_PANEL_IDS, isPanelOpen, reveal } from "@/layout/panelActions";
import type { ScopeUrl } from "@/services/api/client";
import { useSimulationSubjectStore } from "@/state/simulationSubjects";

import { feaObjectBatch, isFeaObjectKey, readFeaObject } from "./feaObject";
import { FEM_MODEL_KIND } from "./feaRunSetup";

export async function runFeaOn(scope: ScopeUrl, key: string): Promise<void> {
  const label = key.split("/").pop() || key;
  let batch: ReturnType<typeof feaObjectBatch> | undefined;
  if (isFeaObjectKey(key)) batch = feaObjectBatch(await readFeaObject(scope, key), key);
  useSimulationSubjectStore
    .getState()
    .offer({ kind: FEM_MODEL_KIND, key, scope, label, source: batch ? "FEA object" : "Storage", ...(batch ? { batch } : {}) });
  if (!isPanelOpen(CORE_PANEL_IDS.simulations)) reveal(CORE_PANEL_IDS.simulations);
}
