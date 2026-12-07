// The seam where the mesh-quality inspector (the agreed native-wasm inspector: scaled Jacobian,
// aspect ratio, gmsh minSJ / minSICN, threshold filter, worst-N table, element pick) plugs into the
// partition mode's Quality tab: MeshQualityInspector.tsx registers itself here (the panel imports
// it). The tab also lists the cells that will not mesh and why. It runs under the `fem_quality`
// execution-policy family, which only the browser's native module (adacpp_meshq) serves.

import type React from "react";

export interface MeshQualityInspectorProps {
  /** The partition document key (the owner of the topology refs). */
  readonly owner: string;
  /** The element mesh's storage key, when there is one. */
  readonly meshKey?: string;
  /** Select and frame a cell (a worst element's cell) in the panes. */
  readonly onPickCell: (cellId: number) => void;
}

let inspector: React.ComponentType<MeshQualityInspectorProps> | null = null;

export function registerMeshQualityInspector(c: React.ComponentType<MeshQualityInspectorProps> | null): void {
  inspector = c;
}

export function meshQualityInspector(): React.ComponentType<MeshQualityInspectorProps> | null {
  return inspector;
}
