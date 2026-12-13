// Same-scene multi-run FEA & geometry overlay loader + cross-viewport cell/part -> FEA element
// selection bridge.
//
// Draws additional FEA solver runs OR geometry layers (`input | adjusted | partition | mesh`)
// directly inside the active Studio viewport via `ViewportApi.results.createResultMesh(..., { replaceModel: false })`,
// and maps picked cells/parts from a neighboring viewport onto the associated FEA elements.

import { capabilities } from "@/services/capabilities";
import { fetchFieldStep } from "@/services/feaFieldBlob";
import { fetchMeshEdges } from "@/services/feaMeshEdges";
import type { FeaManifest, FeaManifestField, ScopeUrl } from "@/services/viewerApi";
import { useFeaAnimationStore } from "@/state/feaAnimationStore";
import { useFeaCompareStore, type CompareItemKind, type FeaOverlayRunEntry } from "@/state/feaCompareStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { parseGlb, primitiveSoup, walkNodes } from "@/topo/glb";
import type { TopoIndex } from "@/topo/model";
import { sourcesOf } from "@/topo/queries";
import { readGlbMesh, type GlbMesh } from "@/utils/glb/glbMesh";
import { cellIdOfName } from "@/utils/partition/studioPanes";
import { activeViewport } from "@/viewport/api/viewportApi";
import type { ResultMeshLayer } from "@/viewport/api/resultLayer";
import { positionsDiagonal } from "@/viewport/api/resultLayer";

import { FEA_EDGE_COLOR } from "./edgeColors";
import { feaEdgeLinear } from "./edgeLook";
import { paintNodalField } from "./nodalFieldPaint";
import { layerResultObjects } from "./streaming/layerSession";
import { linearHex } from "../sceneColor";

interface LoadedOverlay {
  kind: CompareItemKind;
  manifest: FeaManifest | null;
  mesh: GlbMesh;
  edgeIndices: Uint32Array | null;
  meshLayer: ResultMeshLayer | null;
  edgeLayer: ResultMeshLayer | null;
  lastOffsetKey: string;
}

const activeOverlays = new Map<string, LoadedOverlay>();
const plateToCellsCache = new WeakMap<TopoIndex, Map<string, number[]>>();
const validIdsCache = new WeakMap<readonly string[], Set<string>>();

function getPlateToCells(index: TopoIndex): Map<string, number[]> {
  let map = plateToCellsCache.get(index);
  if (map) return map;
  map = new Map<string, number[]>();
  for (const cell of index.model.cells) {
    for (const s of sourcesOf(cell.attrs)) {
      const k = s.trim().toLowerCase();
      const arr = map.get(k);
      if (arr) arr.push(cell.id);
      else map.set(k, [cell.id]);
    }
    if (cell.name) {
      const k = cell.name.trim().toLowerCase();
      const arr = map.get(k);
      if (arr) arr.push(cell.id);
      else map.set(k, [cell.id]);
    }
  }
  plateToCellsCache.set(index, map);
  return map;
}

function getValidIdSet(ids: readonly string[]): Set<string> {
  let set = validIdsCache.get(ids);
  if (!set) {
    set = new Set(ids);
    validIdsCache.set(ids, set);
  }
  return set;
}

/** Fast appearance update for an already-mounted overlay layer without re-fetching or repainting.
 *  Returns `true` if updated in-place, or `false` if the overlay is not yet mounted. */
export function setOverlayRunAppearance(
  id: string,
  patch: { visible?: boolean; opacity?: number },
): boolean {
  const ov = activeOverlays.get(id);
  if (!ov || !ov.meshLayer) return false;
  if (patch.opacity !== undefined) {
    ov.meshLayer.setOpacity(patch.opacity);
    if (ov.edgeLayer) {
      ov.edgeLayer.setOpacity(Math.min(0.6, patch.opacity));
    }
  }
  if (patch.visible !== undefined) {
    ov.meshLayer.setVisible(patch.visible);
    if (ov.edgeLayer) {
      ov.edgeLayer.setVisible(patch.visible);
    }
  }
  return true;
}

const GEOMETRY_TINT: Record<Exclude<CompareItemKind, "result">, readonly [number, number, number]> = {
  input: [0.42, 0.56, 0.78],
  adjusted: [0.35, 0.72, 0.62],
  partition: [0.78, 0.56, 0.34],
  mesh: [0.62, 0.68, 0.76],
};

/** Choose the best default nodal field (preferring displacement so deformation & contours match). */
export function pickDefaultNodalField(manifest: FeaManifest, preferred?: string | null): FeaManifestField | null {
  const nodal = manifest.fields.filter((f) => !!f.blob && f.support === "nodal");
  if (!nodal.length) return null;
  if (preferred) {
    const hit = nodal.find((f) => f.name_canonical === preferred);
    if (hit) return hit;
  }
  return (
    nodal.find((f) => f.category === "displacement") ??
    nodal.find((f) => f.category === "stress") ??
    nodal[0]
  );
}

/** Pick default displacement field for mesh warping. */
export function pickWarpField(manifest: FeaManifest): FeaManifestField | null {
  return manifest.fields.find((f) => !!f.blob && f.support === "nodal" && f.category === "displacement") ?? null;
}

function defaultReduction(field: FeaManifestField): string {
  const r = field.default_view?.reduction;
  if (r && (r === "magnitude" || field.components.includes(r))) return r;
  if (field.components.includes("ALL")) return "ALL";
  if (field.components.includes("VONMISES")) return "VONMISES";
  if (field.components.includes("VMIS")) return "VMIS";
  return field.components.length >= 3 ? "magnitude" : (field.components[0] ?? "magnitude");
}

function translatedMatrix(base: Float32Array | null | undefined, offset: readonly [number, number, number]): Float32Array {
  const m = base && base.length === 16 ? new Float32Array(base) : new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
  m[12] += offset[0];
  m[13] += offset[1];
  m[14] += offset[2];
  return m;
}

/** Extract merged triangle soup from any multi-node Studio GLB (`input.glb`, `topo.glb`, `mesh.glb`). */
function extractAllGlbTriangles(bytes: Uint8Array): GlbMesh {
  const doc = parseGlb(bytes);
  const chunks: Float32Array[] = [];
  let totalFloats = 0;
  for (const { node, world } of walkNodes(doc)) {
    if (node.mesh === undefined) continue;
    const mesh = doc.json.meshes?.[node.mesh];
    if (!mesh) continue;
    for (const prim of mesh.primitives) {
      const soup = primitiveSoup(doc, prim, world);
      if (soup.length > 0) {
        chunks.push(soup);
        totalFloats += soup.length;
      }
    }
  }
  const positions = new Float32Array(totalFloats);
  let at = 0;
  for (const c of chunks) {
    positions.set(c, at);
    at += c.length;
  }
  return {
    positions,
    indices: null,
    topology: "triangles",
    matrix: new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]),
  };
}

function disposeLayers(ov: LoadedOverlay): void {
  try {
    ov.meshLayer?.remove();
  } catch {
    // ignore viewport teardown
  }
  try {
    ov.edgeLayer?.remove();
  } catch {
    // ignore viewport teardown
  }
  ov.meshLayer = null;
  ov.edgeLayer = null;
}

export function disposeOverlayRun(id: string): void {
  const ov = activeOverlays.get(id);
  if (ov) {
    disposeLayers(ov);
    activeOverlays.delete(id);
  }
}

export function disposeAllOverlayRuns(): void {
  for (const ov of activeOverlays.values()) disposeLayers(ov);
  activeOverlays.clear();
}

export async function mountOrUpdateOverlayRun(entry: FeaOverlayRunEntry): Promise<void> {
  const vp = activeViewport();
  const store = useFeaCompareStore.getState();
  if (!vp) {
    store.updateOverlayRun(entry.id, { loading: false, error: "Viewport not ready" });
    return;
  }

  try {
    const scope = entry.scope as ScopeUrl;
    let ov = activeOverlays.get(entry.id);

    if (entry.kind !== "result") {
      // Geometry / mesh overlay from `.adafea` managed GLB blob
      if (!ov) {
        store.updateOverlayRun(entry.id, { loading: true, error: null });
        const raw = await capabilities.files.fetchBlob(scope, entry.resultKey);
        const bytes = new Uint8Array(raw);
        const mesh = extractAllGlbTriangles(bytes);
        if (mesh.positions.length === 0) {
          throw new Error(`No triangles found in ${entry.resultKey}`);
        }
        ov = { kind: entry.kind, manifest: null, mesh, edgeIndices: null, meshLayer: null, edgeLayer: null, lastOffsetKey: "" };
        activeOverlays.set(entry.id, ov);
      }

      if (!useFeaCompareStore.getState().overlayRuns.some((r) => r.id === entry.id)) {
        disposeOverlayRun(entry.id);
        return;
      }

      const offsetKey = entry.offset.join(",");
      if (!ov.meshLayer || ov.lastOffsetKey !== offsetKey) {
        disposeLayers(ov);
        const matrix = translatedMatrix(ov.mesh.matrix, entry.offset);
        ov.meshLayer = vp.results.createResultMesh(
          {
            positions: ov.mesh.positions,
            indices: ov.mesh.indices,
            topology: "triangles",
            matrix,
            color: GEOMETRY_TINT[entry.kind],
            opacity: entry.opacity,
          },
          { replaceModel: false },
        );
        ov.lastOffsetKey = offsetKey;
      }
      ov.meshLayer.setColorsVisible(false);
      ov.meshLayer.setOpacity(entry.opacity);
      ov.meshLayer.setVisible(entry.visible);
      store.updateOverlayRun(entry.id, { loading: false, error: null });
      return;
    }

    // Streaming FEA solver result overlay
    const { fetcher, rangeFetcher, cacheKey } = capabilities.fea.fieldFetchers(scope, entry.resultKey);
    if (!ov) {
      store.updateOverlayRun(entry.id, { loading: true, error: null });
      const manifest = await capabilities.fea.fetchManifest(scope, entry.resultKey);
      const glbBuf = await fetcher(manifest.mesh.url);
      const mesh = readGlbMesh(new Uint8Array(glbBuf));
      let edgeIndices: Uint32Array | null = null;
      if (manifest.mesh.edges_url) {
        try {
          edgeIndices = await fetchMeshEdges(fetcher, manifest.mesh.edges_url);
        } catch {
          edgeIndices = null;
        }
      }
      ov = { kind: "result", manifest, mesh, edgeIndices, meshLayer: null, edgeLayer: null, lastOffsetKey: "" };
      activeOverlays.set(entry.id, ov);
    }

    if (!useFeaCompareStore.getState().overlayRuns.some((r) => r.id === entry.id)) {
      disposeOverlayRun(entry.id);
      return;
    }

    const offsetKey = entry.offset.join(",");
    if (!ov.meshLayer || ov.lastOffsetKey !== offsetKey) {
      disposeLayers(ov);
      const matrix = translatedMatrix(ov.mesh.matrix, entry.offset);
      ov.meshLayer = vp.results.createResultMesh(
        {
          positions: ov.mesh.positions,
          indices: ov.mesh.indices,
          topology: ov.mesh.topology,
          matrix,
          opacity: entry.opacity,
        },
        { replaceModel: false },
      );
      if (ov.edgeIndices && ov.edgeIndices.length > 0) {
        ov.edgeLayer = vp.results.createResultMesh(
          {
            positions: ov.mesh.positions,
            indices: ov.edgeIndices,
            topology: "lines",
            matrix,
            color: feaEdgeLinear(FEA_EDGE_COLOR),
            sizePx: 1,
            opacity: Math.min(0.55, entry.opacity),
          },
          { replaceModel: false },
        );
      }
      ov.lastOffsetKey = offsetKey;
    }

    const colorField = ov.manifest ? pickDefaultNodalField(ov.manifest, entry.fieldName) : null;
    if (ov.manifest && colorField) {
      const reduction =
        entry.reduction && (entry.reduction === "magnitude" || colorField.components.includes(entry.reduction))
          ? entry.reduction
          : defaultReduction(colorField);
      const warpField = pickWarpField(ov.manifest);
      const colorStepValues = await fetchFieldStep(rangeFetcher, fetcher, colorField, 0, cacheKey);
      const warpStepValues = warpField
        ? warpField.name_canonical === colorField.name_canonical
          ? colorStepValues
          : await fetchFieldStep(rangeFetcher, fetcher, warpField, 0, cacheKey)
        : undefined;

      const nPoints = Math.floor(ov.mesh.positions.length / 3);
      const disp = new Float32Array(nPoints * 3);
      const colors = new Float32Array(nPoints * 3);
      paintNodalField(
        {
          nPoints,
          colorField,
          colorStepValues,
          reduction,
          warpField: warpField ?? undefined,
          warpStepValues,
          colormap: entry.colormap || "viridis",
        },
        disp,
        colors,
      );

      const anim = useFeaAnimationStore.getState();
      const diag = positionsDiagonal(ov.mesh.positions) || 1;
      const maxU = warpField?.scalar_range?.magnitude?.[1] ?? warpField?.scalar_range?.ALL?.[1] ?? 1;
      const autoScale = maxU > 1e-12 ? (0.08 * diag) / maxU : 1;
      const influence = anim.warpEnabled ? entry.scaleFactor * autoScale * anim.factor : 0;

      ov.meshLayer.setColors(colors);
      ov.meshLayer.setColorsVisible(true);
      ov.meshLayer.setDisplacement(disp);
      ov.meshLayer.setInfluence(influence);
      ov.meshLayer.setOpacity(entry.opacity);
      ov.meshLayer.setVisible(entry.visible);

      if (ov.edgeLayer) {
        ov.edgeLayer.setDisplacement(disp);
        ov.edgeLayer.setInfluence(influence);
        ov.edgeLayer.setOpacity(Math.min(0.6, entry.opacity));
        ov.edgeLayer.setVisible(entry.visible);
      }

      store.updateOverlayRun(entry.id, {
        fieldName: colorField.name_canonical,
        reduction,
        loading: false,
        error: null,
      });
    } else {
      ov.meshLayer.setOpacity(entry.opacity);
      ov.meshLayer.setVisible(entry.visible);
      store.updateOverlayRun(entry.id, { loading: false, error: null });
    }
  } catch (err) {
    store.updateOverlayRun(entry.id, {
      loading: false,
      error: err instanceof Error ? err.message : String(err),
    });
  }
}

/** Suggest a non-overlapping X offset so runs/models sit neatly side-by-side in the same scene. */
export function suggestedSameSceneOffset(index: number): [number, number, number] {
  const first = activeOverlays.values().next().value as LoadedOverlay | undefined;
  if (first) {
    const diag = positionsDiagonal(first.mesh.positions);
    if (diag > 0) return [Math.round(diag * 0.9 * index * 10) / 10, 0, 0];
  }
  return [4.0 * index, 0, 0];
}

export interface FeaResultTarget {
  readonly viewport: import("@/viewport/api/viewportApi").ViewportApi;
  readonly objects: { readonly model: string; readonly ids: readonly string[] } | null;
  readonly onVisibilityChanged?: () => void;
}

/** Resolve picked human-readable cell name(s) (`cell:42`) or plate/body name(s) from Input /
 *  Adjusted / Partition / Mesh into 1-based FEA element IDs from `meshVol`. */
export function resolveElementIdsForGeometry(pickedNames: readonly string[]): {
  label: string;
  elemIds: number[];
} {
  const { meshVol, index } = usePartitionStore.getState();
  const targetCells = new Set<number>();
  const labels: string[] = [];

  // Pre-build (and WeakMap-cache per TopoIndex) a case-insensitive lookup of plate source names -> cell IDs.
  const plateToCells = index ? getPlateToCells(index) : null;

  for (const rawName of pickedNames) {
    const directCell = cellIdOfName(rawName);
    if (directCell !== null) {
      targetCells.add(directCell);
      labels.push(`C${directCell}`);
      continue;
    }
    const clean = rawName.trim();
    labels.push(clean);
    const hits = plateToCells?.get(clean.toLowerCase());
    if (hits) {
      for (const cid of hits) targetCells.add(cid);
    }
  }

  const shortLabel = labels.length <= 2 ? labels.join(", ") : `${labels[0]} +${labels.length - 1}`;
  if (!meshVol || targetCells.size === 0) {
    return { label: shortLabel, elemIds: [] };
  }

  const elemIds: number[] = [];
  for (const blk of meshVol.blocks) {
    if (!targetCells.has(blk.cell)) continue;
    if (blk.ids) {
      for (let i = 0; i < blk.ids.length; i++) elemIds.push(blk.ids[i]);
    } else {
      for (let i = 0; i < blk.count; i++) elemIds.push(blk.first + i + 1);
    }
  }
  return { label: shortLabel, elemIds };
}

function matchObjectRefs(
  elemIds: readonly number[],
  objects: { readonly model: string; readonly ids: readonly string[] } | null,
): { model: string; id: string }[] {
  if (!objects || !elemIds.length) return [];
  const validIds = getValidIdSet(objects.ids);
  const refs: { model: string; id: string }[] = [];
  for (const eid of elemIds) {
    const eKey = `E${eid}`;
    if (validIds.has(eKey)) {
      refs.push({ model: objects.model, id: eKey });
    } else {
      const numKey = String(eid);
      if (validIds.has(numKey)) {
        refs.push({ model: objects.model, id: numKey });
      }
    }
  }
  return refs;
}

/** Resolve picked cell(s) or part/body name(s) from a neighboring Input/Adjusted/Partition/Mesh
 *  viewport into the associated FEA element IDs and select them on the primary FEA Results viewport
 *  (plus any secondary FEA result comparison viewports). */
export function selectFeaElementsForGeometry(
  pickedNames: readonly string[],
  extraResults: readonly FeaResultTarget[] = [],
): {
  label: string;
  elementCount: number;
} | null {
  const vp = activeViewport();
  const resObjs = layerResultObjects();
  if (!vp && !extraResults.length) return null;

  if (!pickedNames.length) {
    vp?.clearSelection();
    for (const r of extraResults) r.viewport.clearSelection();
    return null;
  }

  const { label, elemIds } = resolveElementIdsForGeometry(pickedNames);
  let selected = 0;
  if (vp && resObjs) {
    const refs = matchObjectRefs(elemIds, resObjs);
    selected = refs.length ? vp.setSelection(refs) : 0;
    if (!refs.length) vp.clearSelection();
  }
  for (const r of extraResults) {
    const refs = matchObjectRefs(elemIds, r.objects);
    if (refs.length) r.viewport.setSelection(refs);
    else r.viewport.clearSelection();
  }
  return { label, elementCount: selected };
}

/** Hide all FEA elements associated with `pickedNames` on the primary FEA Results viewport and any
 *  secondary FEA result comparison viewports. Returns how many elements were hidden on primary. */
export function hideFeaElementsForGeometry(
  pickedNames: readonly string[],
  extraResults: readonly FeaResultTarget[] = [],
): number {
  const { elemIds } = resolveElementIdsForGeometry(pickedNames);
  if (!elemIds.length) return 0;
  let count = 0;
  const vp = activeViewport();
  const resObjs = layerResultObjects();
  if (vp && resObjs) {
    const refs = matchObjectRefs(elemIds, resObjs);
    if (refs.length) {
      vp.hide(refs);
      count = refs.length;
    }
  }
  for (const r of extraResults) {
    const refs = matchObjectRefs(elemIds, r.objects);
    if (refs.length) {
      r.viewport.hide(refs);
      r.onVisibilityChanged?.();
    }
  }
  return count;
}

/** Isolate all FEA elements associated with `pickedNames` on the primary FEA Results viewport and
 *  any secondary FEA result comparison viewports. Returns how many elements were isolated on primary. */
export function isolateFeaElementsForGeometry(
  pickedNames: readonly string[],
  extraResults: readonly FeaResultTarget[] = [],
): number {
  const { elemIds } = resolveElementIdsForGeometry(pickedNames);
  if (!elemIds.length) return 0;
  let count = 0;
  const vp = activeViewport();
  const resObjs = layerResultObjects();
  if (vp && resObjs) {
    const refs = matchObjectRefs(elemIds, resObjs);
    if (refs.length) {
      vp.isolate(refs);
      count = refs.length;
    }
  }
  for (const r of extraResults) {
    const refs = matchObjectRefs(elemIds, r.objects);
    if (refs.length) {
      r.viewport.isolate(refs);
      r.onVisibilityChanged?.();
    }
  }
  return count;
}
