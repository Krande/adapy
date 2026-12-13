// Ready-to-run FEA input exporters:
//   1. `exportFeaSetupToInp`: Abaqus / CalculiX `.inp` file with nodes, elements (reordered from
//      gmsh to Abaqus/VTK mid-side node convention), material + solid section, named `*NSET` /
//      `*ELSET` / `*SURFACE` blocks resolved from mesh OR geometry targets, couplings/MPCs,
//      `*BOUNDARY`, and one `*STEP` per load case (`*CLOAD`, `*DSLOAD`, `*DLOAD`).
//   2. `exportFeaSetupToAdaJson`: `ada.fem/model-setup@1` JSON with every target resolved onto
//      1-based node IDs, element IDs, and `(element, S1..S6)` surfaces for direct Python `adapy`
//      ingestion.
//
// Pure TypeScript: no DOM, no three.js.

import { CORNERS, MID_EDGES, NODES_PER_ELEMENT, type ElementType } from "@/utils/partition/meshVol";
import { resolveCouplingMaster, resolveFeaTarget, type ResolveContext, type ResolvedTarget } from "./resolveTargets";
import type { FeaSetupDoc } from "./types";

const ABAQUS_ELEM_TYPE: Readonly<Record<ElementType, string>> = {
  hex20: "C3D20R",
  wedge15: "C3D15",
  pyramid13: "C3D13",
  tet10: "C3D10",
  hex8: "C3D8R",
  wedge6: "C3D6",
  pyramid5: "C3D5",
  tet4: "C3D4",
};

function sanitiseSetName(raw: string, prefix: string): string {
  const clean = raw
    .replace(/[^A-Za-z0-9_]/g, "_")
    .replace(/_+/g, "_")
    .replace(/^_|_$/g, "")
    .toUpperCase();
  return `${prefix}${clean || "SET"}`.slice(0, 80);
}

function sameEdge(a: readonly [number, number], b: readonly [number, number]): boolean {
  return (a[0] === b[0] && a[1] === b[1]) || (a[0] === b[1] && a[1] === b[0]);
}

/** Permutation mapping each Abaqus/VTK mid-side slot `k` to its gmsh mid-side slot. */
function gmshToVtkMap(type: ElementType): number[] | null {
  const g = MID_EDGES.gmsh[type];
  const v = MID_EDGES.vtk[type];
  return g && v ? v.map((e) => g.findIndex((x) => sameEdge(x, e))) : null;
}

function wrapCsv(ids: readonly number[], perLine = 16): string[] {
  const out: string[] = [];
  for (let i = 0; i < ids.length; i += perLine) {
    out.push(ids.slice(i, i + perLine).join(", "));
  }
  return out;
}

export interface InpExportResult {
  readonly text: string;
  readonly warnings: readonly string[];
  readonly stats: {
    readonly nodes: number;
    readonly elements: number;
    readonly bcs: number;
    readonly loads: number;
    readonly couplings: number;
    readonly steps: number;
  };
}

/** Export `doc` + loaded volume mesh as a ready-to-run Abaqus / CalculiX `.inp` string. */
export function exportFeaSetupToInp(doc: FeaSetupDoc, ctx: ResolveContext): InpExportResult {
  const warnings: string[] = [];
  if (!ctx.mesh) {
    throw new Error("Cannot export .inp without a loaded volume mesh (mesh.vol.bin)");
  }
  const mesh = ctx.mesh;
  const vol = mesh.vol;
  const lines: string[] = [];

  lines.push("*HEADING");
  lines.push(`ADA FEA Setup: ${doc.name}${doc.runId ? ` (${doc.runId})` : ""}`);

  // Resolve couplings first so any synthetic reference nodes get appended cleanly to *NODE.
  interface ResolvedCoupling {
    readonly id: string;
    readonly name: string;
    readonly type: string;
    readonly masterNode1Based: number;
    readonly syntheticMaster: readonly [number, number, number] | null;
    readonly slave: ResolvedTarget;
    readonly dofs: readonly [boolean, boolean, boolean, boolean, boolean, boolean];
  }
  let nextNodeId = mesh.nodeCount + 1;
  const resolvedCouplings: ResolvedCoupling[] = [];
  for (const cpl of doc.couplings) {
    if (!cpl.enabled) continue;
    const m = resolveCouplingMaster(cpl.master, ctx);
    const slave = resolveFeaTarget(cpl.slave, ctx);
    if (!slave.nodeIds.length && !slave.faces.length) {
      warnings.push(`Coupling "${cpl.name}" resolved to 0 slave entities — skipped`);
      continue;
    }
    let masterNode1Based: number;
    let syntheticMaster: readonly [number, number, number] | null = null;
    if (m.nodeId !== null) {
      masterNode1Based = m.nodeId + 1;
    } else {
      masterNode1Based = nextNodeId++;
      syntheticMaster = m.position;
    }
    resolvedCouplings.push({
      id: cpl.id,
      name: cpl.name,
      type: cpl.couplingType,
      masterNode1Based,
      syntheticMaster,
      slave,
      dofs: cpl.dofs,
    });
  }

  // --- *NODE --------------------------------------------------------------------------------------
  lines.push("*NODE, NSET=NALL");
  const nodes = vol.nodes;
  for (let i = 0; i < mesh.nodeCount; i++) {
    const o = i * 3;
    lines.push(`${i + 1}, ${nodes[o].toPrecision(10)}, ${nodes[o + 1].toPrecision(10)}, ${nodes[o + 2].toPrecision(10)}`);
  }
  for (const rc of resolvedCouplings) {
    if (rc.syntheticMaster) {
      const [x, y, z] = rc.syntheticMaster;
      lines.push(`${rc.masterNode1Based}, ${x.toPrecision(10)}, ${y.toPrecision(10)}, ${z.toPrecision(10)}`);
    }
  }

  // --- *ELEMENT (grouped by element type; convert gmsh mid-side order -> Abaqus/VTK order) --------
  const byType = new Map<ElementType, { eid: number; conn1: number[]; cell: number }[]>();
  const byCell = new Map<number, number[]>();
  const elemIdOf = (globalIdx: number): number => {
    for (const b of vol.blocks) {
      if (globalIdx >= b.first && globalIdx < b.first + b.count) {
        return b.ids ? b.ids[globalIdx - b.first] : globalIdx + 1;
      }
    }
    return globalIdx + 1;
  };

  for (const b of vol.blocks) {
    if (!b.count) continue;
    const npe = NODES_PER_ELEMENT[b.type];
    const c = CORNERS[b.type];
    const perm = gmshToVtkMap(b.type);
    let bucket = byType.get(b.type);
    if (!bucket) {
      bucket = [];
      byType.set(b.type, bucket);
    }
    let cellList = byCell.get(b.cell);
    if (!cellList) {
      cellList = [];
      byCell.set(b.cell, cellList);
    }
    for (let i = 0; i < b.count; i++) {
      const eid = b.ids ? b.ids[i] : b.first + i + 1;
      const base = i * npe;
      const conn1: number[] = new Array(npe);
      for (let k = 0; k < c; k++) conn1[k] = b.conn[base + k] + 1;
      if (perm) {
        for (let k = 0; k < perm.length; k++) conn1[c + k] = b.conn[base + c + perm[k]] + 1;
      } else {
        for (let k = c; k < npe; k++) conn1[k] = b.conn[base + k] + 1;
      }
      bucket.push({ eid, conn1, cell: b.cell });
      cellList.push(eid);
    }
  }

  const allElsets: string[] = [];
  for (const [type, rows] of byType) {
    const abq = ABAQUS_ELEM_TYPE[type];
    const elset = `E_${type.toUpperCase()}`;
    allElsets.push(elset);
    lines.push(`*ELEMENT, TYPE=${abq}, ELSET=${elset}`);
    for (const r of rows) {
      const vals = [r.eid, ...r.conn1];
      if (vals.length <= 16) lines.push(vals.join(", "));
      else lines.push(`${vals.slice(0, 16).join(", ")},\n${vals.slice(16).join(", ")}`);
    }
  }

  lines.push("*ELSET, ELSET=ALL_SOLID");
  lines.push(allElsets.join(", "));
  for (const [cid, eids] of byCell) {
    lines.push(`*ELSET, ELSET=CELL_${cid}`);
    lines.push(...wrapCsv(eids));
  }

  // --- Material & Section -------------------------------------------------------------------------
  const matName = sanitiseSetName(doc.material.name, "");
  lines.push(`*MATERIAL, NAME=${matName}`);
  lines.push("*ELASTIC");
  lines.push(`${doc.material.E}, ${doc.material.nu}`);
  lines.push("*DENSITY");
  lines.push(`${doc.material.rho}`);
  lines.push(`*SOLID SECTION, ELSET=ALL_SOLID, MATERIAL=${matName}`);

  // --- Named Sets (*NSET / *SURFACE) & Couplings --------------------------------------------------
  const emittedNsets = new Set<string>();
  const emitNset = (name: string, nodeIds0: readonly number[]) => {
    if (emittedNsets.has(name) || !nodeIds0.length) return;
    emittedNsets.add(name);
    lines.push(`*NSET, NSET=${name}`);
    lines.push(...wrapCsv(nodeIds0.map((n) => n + 1)));
  };

  const emittedSurfs = new Set<string>();
  const emitSurface = (name: string, faces: readonly { element: number; localFace: number }[]) => {
    if (emittedSurfs.has(name) || !faces.length) return;
    emittedSurfs.add(name);
    lines.push(`*SURFACE, TYPE=ELEMENT, NAME=${name}`);
    for (const f of faces) lines.push(`${elemIdOf(f.element)}, S${f.localFace + 1}`);
  };

  // Couplings
  for (const rc of resolvedCouplings) {
    const refSet = sanitiseSetName(rc.id, "RP_");
    lines.push(`*NSET, NSET=${refSet}`);
    lines.push(`${rc.masterNode1Based}`);
    if (rc.type === "rigid") {
      const slaveSet = sanitiseSetName(rc.id, "CPL_N_");
      emitNset(slaveSet, rc.slave.nodeIds);
      lines.push(`*RIGID BODY, NSET=${slaveSet}, REF NODE=${rc.masterNode1Based}`);
    } else if (rc.type === "kinematic") {
      const slaveSet = sanitiseSetName(rc.id, "CPL_N_");
      emitNset(slaveSet, rc.slave.nodeIds);
      lines.push(`*COUPLING, CONSTRAINT NAME=${sanitiseSetName(rc.name, "CPL_")}, REF NODE=${rc.masterNode1Based}, SURFACE=${slaveSet}`);
      lines.push("*KINEMATIC");
      const activeDofs = rc.dofs.map((on, i) => (on ? i + 1 : 0)).filter(Boolean);
      if (activeDofs.length) lines.push(`${activeDofs[0]}, ${activeDofs[activeDofs.length - 1]}`);
    } else if (rc.type === "distributing") {
      const surf = sanitiseSetName(rc.id, "CPL_S_");
      if (rc.slave.faces.length) {
        emitSurface(surf, rc.slave.faces);
        lines.push(`*COUPLING, CONSTRAINT NAME=${sanitiseSetName(rc.name, "CPL_")}, REF NODE=${rc.masterNode1Based}, SURFACE=${surf}`);
        lines.push("*DISTRIBUTING");
        const activeDofs = rc.dofs.map((on, i) => (on ? i + 1 : 0)).filter(Boolean);
        if (activeDofs.length) lines.push(`${activeDofs[0]}, ${activeDofs[activeDofs.length - 1]}`);
      } else {
        const slaveSet = sanitiseSetName(rc.id, "CPL_N_");
        emitNset(slaveSet, rc.slave.nodeIds);
        lines.push(`*DISTRIBUTING COUPLING, ELSET=${slaveSet}`);
        lines.push(`${rc.masterNode1Based}, 1.0`);
      }
    } else {
      // tie
      const surf = sanitiseSetName(rc.id, "TIE_S_");
      emitSurface(surf, rc.slave.faces);
      lines.push(`*TIE, NAME=${sanitiseSetName(rc.name, "TIE_")}`);
      lines.push(`${surf}, ${refSet}`);
    }
  }

  // Boundary condition sets
  const resolvedBcs: { name: string; nset: string; dofs: readonly boolean[]; values: readonly number[] }[] = [];
  for (const bc of doc.bcs) {
    if (!bc.enabled) continue;
    const res = resolveFeaTarget(bc.target, ctx);
    if (!res.nodeIds.length) {
      warnings.push(`BC "${bc.name}" resolved to 0 mesh nodes — skipped`);
      continue;
    }
    const nset = sanitiseSetName(bc.id, "BC_");
    emitNset(nset, res.nodeIds);
    resolvedBcs.push({ name: bc.name, nset, dofs: bc.dofs, values: bc.values });
  }

  // Pre-emit sets & surfaces for all enabled loads.
  const loadMeta = new Map<string, { nset?: string; surf?: string; elset?: string; res: ResolvedTarget }>();
  for (const load of doc.loads) {
    if (!load.enabled) continue;
    if (load.kind === "gravity") {
      if (load.target) {
        const res = resolveFeaTarget(load.target, ctx);
        if (res.elementIds.length) {
          const elset = sanitiseSetName(load.id, "GRAV_");
          lines.push(`*ELSET, ELSET=${elset}`);
          lines.push(...wrapCsv(res.elementIds.map(elemIdOf)));
          loadMeta.set(load.id, { elset, res });
        }
      }
      continue;
    }
    const res = resolveFeaTarget(load.target, ctx);
    if (load.kind === "nodal-force") {
      if (!res.nodeIds.length) {
        warnings.push(`Load "${load.name}" resolved to 0 mesh nodes — skipped`);
        continue;
      }
      const nset = sanitiseSetName(load.id, "LD_N_");
      emitNset(nset, res.nodeIds);
      loadMeta.set(load.id, { nset, res });
    } else {
      if (!res.faces.length) {
        warnings.push(`Surface load "${load.name}" resolved to 0 mesh faces — skipped`);
        continue;
      }
      const surf = sanitiseSetName(load.id, "LD_S_");
      emitSurface(surf, res.faces);
      loadMeta.set(load.id, { surf, res });
    }
  }

  // --- *STEP per Load Case ------------------------------------------------------------------------
  let activeLoadCount = 0;
  for (const lc of doc.loadCases) {
    const stepName = sanitiseSetName(lc.name, "STEP_");
    lines.push(`*STEP, NAME=${stepName}`);
    lines.push("*STATIC");

    if (resolvedBcs.length) {
      lines.push("*BOUNDARY");
      for (const bc of resolvedBcs) {
        for (let d = 0; d < 6; d++) {
          if (!bc.dofs[d]) continue;
          const val = bc.values[d] ?? 0;
          lines.push(Math.abs(val) > 1e-12 ? `${bc.nset}, ${d + 1}, ${d + 1}, ${val}` : `${bc.nset}, ${d + 1}, ${d + 1}`);
        }
      }
    }

    const caseLoads = doc.loads.filter((l) => l.enabled && l.loadCaseId === lc.id);
    for (const load of caseLoads) {
      if (load.kind === "gravity") {
        const mag = Math.hypot(load.accel[0], load.accel[1], load.accel[2]);
        if (mag < 1e-12) continue;
        const elset = loadMeta.get(load.id)?.elset ?? "ALL_SOLID";
        lines.push("*DLOAD");
        lines.push(`${elset}, GRAV, ${mag}, ${load.accel[0] / mag}, ${load.accel[1] / mag}, ${load.accel[2] / mag}`);
        activeLoadCount++;
        continue;
      }
      const meta = loadMeta.get(load.id);
      if (!meta) continue;
      if (load.kind === "nodal-force" && meta.nset) {
        const div = load.mode === "total" ? Math.max(meta.res.nodeIds.length, 1) : 1;
        const comps = [
          load.force[0] / div,
          load.force[1] / div,
          load.force[2] / div,
          load.moment[0] / div,
          load.moment[1] / div,
          load.moment[2] / div,
        ];
        const any = comps.some((v) => Math.abs(v) > 1e-12);
        if (any) {
          lines.push("*CLOAD");
          for (let d = 0; d < 6; d++) {
            if (Math.abs(comps[d]) > 1e-12) lines.push(`${meta.nset}, ${d + 1}, ${comps[d]}`);
          }
          activeLoadCount++;
        }
      } else if (load.kind === "surface-pressure" && meta.surf) {
        lines.push("*DSLOAD");
        lines.push(`${meta.surf}, P, ${load.pressure}`);
        activeLoadCount++;
      } else if (load.kind === "surface-traction" && meta.surf) {
        const mag = Math.hypot(load.traction[0], load.traction[1], load.traction[2]);
        if (mag > 1e-12) {
          const area = Math.max(meta.res.area, 1e-12);
          const pMag = load.mode === "total-force" ? mag / area : mag;
          lines.push("*DSLOAD");
          lines.push(`${meta.surf}, TRVEC, ${pMag}, ${load.traction[0] / mag}, ${load.traction[1] / mag}, ${load.traction[2] / mag}`);
          activeLoadCount++;
        }
      }
    }

    lines.push("*NODE FILE");
    lines.push("U, RF");
    lines.push("*EL FILE");
    lines.push("S, E");
    lines.push("*END STEP");
  }

  return {
    text: `${lines.join("\n")}\n`,
    warnings,
    stats: {
      nodes: nextNodeId - 1,
      elements: vol.elementCount,
      bcs: resolvedBcs.length,
      loads: activeLoadCount,
      couplings: resolvedCouplings.length,
      steps: doc.loadCases.length,
    },
  };
}

/** Export `doc` with every target resolved onto 1-based mesh IDs for direct `adapy` Python consumption. */
export function exportFeaSetupToAdaJson(doc: FeaSetupDoc, ctx: ResolveContext): string {
  const resolveSummary = (res: ResolvedTarget) => ({
    node_ids: res.nodeIds.map((n) => n + 1),
    element_ids: res.elementIds.map((e) => e + 1),
    surface_faces: res.faces.map((f) => ({ element: f.element + 1, face: `S${f.localFace + 1}` })),
    area: res.area,
    centroid: res.centroid,
    normal: res.normal,
    ...(res.warning ? { warning: res.warning } : {}),
  });

  const payload = {
    schema: "ada.fem/model-setup@1",
    name: doc.name,
    run_id: doc.runId ?? null,
    build: doc.build ?? null,
    units: ctx.mesh?.vol.units ?? "m",
    material: doc.material,
    load_cases: doc.loadCases,
    boundary_conditions: doc.bcs.map((bc) => ({
      ...bc,
      resolved: resolveSummary(resolveFeaTarget(bc.target, ctx)),
    })),
    loads: doc.loads.map((load) => ({
      ...load,
      ...(load.kind === "gravity"
        ? { resolved: load.target ? resolveSummary(resolveFeaTarget(load.target, ctx)) : { whole_model: true } }
        : { resolved: resolveSummary(resolveFeaTarget(load.target, ctx)) }),
    })),
    couplings: doc.couplings.map((cpl) => {
      const m = resolveCouplingMaster(cpl.master, ctx);
      return {
        ...cpl,
        resolved_master: { position: m.position, node_id: m.nodeId !== null ? m.nodeId + 1 : null },
        resolved_slave: resolveSummary(resolveFeaTarget(cpl.slave, ctx)),
      };
    }),
  };
  return JSON.stringify(payload, null, 2);
}
