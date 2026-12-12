// The shell modes core's tool-rail commands apply to (`CommandSpec.modes` / `exceptModes`): a
// command not offered in the active mode is left off the rail, and its keys do nothing there.
// A command listed nowhere here applies in every mode (as before).
//
// Audit (what each mode hides from DESKTOP_RAIL_TOOLS):
//   fem-partition / fem-setup
//                   open file, storage, select all, select parent / child / previous / next
//                   sibling (the scene tree's), edges and colour legend (these modes have their
//                   own display/layer controls), the data dock, FEA "clear isolation"
//   fem-results     select all, select parent / child / previous / next sibling (CAD tree nav)
//   every mode but fem-model / fem-results   FEA "clear isolation"
// Every other mode keeps the rail as it was.
//
// Dependency-free but for the id tables.

import { CORE_COMMAND_IDS } from "./coreCommandIds";
import { CORE_PANEL_IDS } from "./corePanelIds";
import { Mode } from "./modes";

export interface CommandModes {
  /** Offered only in these modes (none given: every mode). */
  readonly modes?: readonly string[];
  /** Not offered in these modes. */
  readonly exceptModes?: readonly string[];
}

const notInPartition: CommandModes = { exceptModes: [Mode.FemPartition, Mode.FemSetup] };
const notInFeaSubtabs: CommandModes = { exceptModes: [Mode.FemPartition, Mode.FemSetup, Mode.FemResults] };

export const CORE_COMMAND_MODES: Readonly<Record<string, CommandModes>> = {
  [CORE_COMMAND_IDS.openFile]: notInPartition,
  [`panel:${CORE_PANEL_IDS.storage}`]: notInPartition,
  [CORE_COMMAND_IDS.selectAll]: notInFeaSubtabs,
  [CORE_COMMAND_IDS.selectParent]: notInFeaSubtabs,
  [CORE_COMMAND_IDS.selectChild]: notInFeaSubtabs,
  [CORE_COMMAND_IDS.selectPrevSibling]: notInFeaSubtabs,
  [CORE_COMMAND_IDS.selectNextSibling]: notInFeaSubtabs,
  [CORE_COMMAND_IDS.edges]: notInPartition,
  [CORE_COMMAND_IDS.colorLegend]: notInPartition,
  [CORE_COMMAND_IDS.dataDock]: notInPartition,
  [CORE_COMMAND_IDS.feaClearIsolation]: { modes: [Mode.FemModel, Mode.FemResults] },
};

/** Whether a command (its own `modes` / `exceptModes`, else core's table by id) applies in `mode`
 *  (null: the shell has no modes, so everything does). */
export function commandInMode(c: { readonly id: string } & CommandModes, mode: string | null): boolean {
  if (mode === null) return true;
  const m: CommandModes = c.modes || c.exceptModes ? c : (CORE_COMMAND_MODES[c.id] ?? {});
  if (m.exceptModes?.includes(mode)) return false;
  return !m.modes?.length || m.modes.includes(mode);
}
