// Core's own UI for the `fea` simulation domain, registered like a plugin's (`simulationProviders`):
//
//   * the start form (`FeaRunForm`) for every FEA provider whose schema takes a setup (steps,
//     supports, loads) -- a provider with any other schema keeps the generic schema form;
//   * "Open result": the run's `result` artefact in the FEA result view, through the same
//     streaming load (and bake) as any FEA file in the scope.
//
// Lowest priority (`order`): a plugin's entry for one provider or for the domain wins.

import React from "react";

import FeaRunForm from "@/components/simulations/fea/FeaRunForm";
import SchemaForm from "@/components/simulations/SchemaForm";
import { isFeaSetupSchema, resultArtefactKey } from "@/services/simulations/feaRunSetup";
import { registerPlugin } from "./registry";

export const CORE_FEA_PLUGIN_ID = "core-fea";

export function registerCoreFeaSimulation(): void {
  registerPlugin({
    id: CORE_FEA_PLUGIN_ID,
    simulationProviders: [
      {
        id: "fea",
        domain: "fea",
        order: 1000,
        renderParameters: (_ctx, args) =>
          isFeaSetupSchema(args.provider.parameters_schema) ? (
            <FeaRunForm args={args} onProblems={args.onProblemsChange} />
          ) : (
            <SchemaForm schema={args.provider.parameters_schema} value={args.value} onChange={args.onChange} />
          ),
        openResultLabel: "Open result",
        openResult: async (_ctx, { run }) => {
          const key = resultArtefactKey(run);
          if (!key) throw new Error("This run has no result file (it failed or is still running): see its log");
          const { load_fea_with_defaults } = await import("@/utils/scene/handlers/load_fea_streaming");
          await load_fea_with_defaults(key);
        },
      },
    ],
  });
}
