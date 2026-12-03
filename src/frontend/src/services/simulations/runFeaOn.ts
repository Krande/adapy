// "Run FEA on this…": offer a mesh in the open scope as a `fem-model` subject and open the
// Simulations panel, where the FEA providers that accept the kind are listed first and a run is
// started ON it. The panel and the providers do the rest; this only offers.

import { CORE_PANEL_IDS, isPanelOpen, reveal } from "@/layout/panelActions";
import type { ScopeUrl } from "@/services/api/client";
import { useSimulationSubjectStore } from "@/state/simulationSubjects";

import { FEM_MODEL_KIND } from "./feaRunSetup";

export function runFeaOn(scope: ScopeUrl, key: string): void {
  const label = key.split("/").pop() || key;
  useSimulationSubjectStore.getState().offer({ kind: FEM_MODEL_KIND, key, scope, label, source: "Storage" });
  if (!isPanelOpen(CORE_PANEL_IDS.simulations)) reveal(CORE_PANEL_IDS.simulations);
}
