// One loaded volume mesh and its quality, answering what the inspector asks. Runs in the worker
// (components/partition/meshQuality.worker.ts) so the UI never waits on it; pure, so tests run it
// directly with the real module or a stand-in.

import {
  cellsWithoutElements,
  computeQuality,
  crackFaces,
  elementFaces,
  elementsBox,
  elementTriangles,
  failing,
  fails,
  freeFaces,
  perCell,
  pickElement,
  skinByBin,
  worst,
  type CellQuality,
  type FreeFace,
  type MeshqEngine,
  type Metric,
  type QualityResult,
} from "./meshQuality";
import { blockOf, decodeMeshVol, remapMeshCells, type ElementType, type MeshVol } from "./meshVol";

export interface ElementRow {
  readonly element: number;
  /** The file's own element label, when it has one. */
  readonly label: number | null;
  readonly cell: number;
  readonly type: ElementType;
  readonly sj: number;
  readonly ar: number;
  readonly inverted: boolean;
}

export interface QualitySummary {
  readonly elements: number;
  readonly nodes: number;
  readonly cells: readonly CellQuality[];
  /** Cells of the topology with no element. */
  readonly unmeshedCells: readonly number[];
  readonly freeFaces: number;
  /** Free element faces on an internal face of the partition, per topology face id. */
  readonly cracks: readonly (readonly [number, number])[];
  readonly build: string | null;
}

export interface QualityQuery {
  readonly worst: readonly ElementRow[];
  readonly failing: number;
}

export interface SkinDraw {
  /** The skin's triangles by the colour bin of their element (COLOUR_BINS[metric]). */
  readonly bins: readonly Float32Array[];
  /** With a threshold: every face of the elements past it. */
  readonly failing: Float32Array | null;
}

export interface LoadOptions {
  /** The topology's cell ids (for the cells the mesh leaves out). */
  readonly cells?: readonly number[];
  /** The partition's internal faces as triangles, with the face id of each (the crack check). */
  readonly internal?: { soup: Float32Array; faceOf: Int32Array };
  /** How far off an internal face a free face may lie and still count as on it. */
  readonly tol?: number;
  /** Partition cell id -> topology cell id (meshPane.partitionIdMap): the blocks' cells as the
   *  topology numbers them. */
  readonly cellMap?: readonly (readonly [number, number])[] | null;
}

export class MeshQualitySession {
  readonly vol: MeshVol;
  readonly result: QualityResult;
  readonly skin: readonly FreeFace[];
  private readonly summaryValue: QualitySummary;

  constructor(bytes: ArrayBuffer | Uint8Array, engine: MeshqEngine, opts: LoadOptions = {}) {
    this.vol = remapMeshCells(decodeMeshVol(bytes), opts.cellMap);
    this.result = computeQuality(this.vol, engine);
    this.skin = freeFaces(this.vol);
    const cracks = opts.internal ? crackFaces(this.vol, this.skin, opts.internal, opts.tol ?? 1e-6) : new Map<number, number>();
    this.summaryValue = {
      elements: this.vol.elementCount,
      nodes: this.vol.nodes.length / 3,
      cells: [...perCell(this.vol, this.result).values()].sort((a, b) => a.cell - b.cell),
      unmeshedCells: opts.cells ? cellsWithoutElements(this.vol, opts.cells) : [],
      freeFaces: this.skin.length,
      cracks: [...cracks].sort((a, b) => b[1] - a[1]),
      build: this.vol.build,
    };
  }

  summary(): QualitySummary {
    return this.summaryValue;
  }

  element(e: number): ElementRow | null {
    const at = blockOf(this.vol, e);
    if (!at) return null;
    const r = this.result;
    return { element: e, label: at.block.ids ? at.block.ids[at.local] : null, cell: at.block.cell, type: at.block.type, sj: r.sj[e], ar: r.ar[e], inverted: r.inverted[e] === 1 };
  }

  query(m: Metric, threshold: number, n: number): QualityQuery {
    return { worst: worst(this.result, m, n).map((e) => this.element(e)!), failing: failing(this.result, m, threshold).length };
  }

  draw(m: Metric, threshold: number | null): SkinDraw {
    return {
      bins: skinByBin(this.vol, this.skin, this.result, m),
      failing: threshold === null ? null : elementTriangles(this.vol, failing(this.result, m, threshold)),
    };
  }

  /** The element a ray meets first: on the skin, or (with a threshold) any element past it. */
  pick(origin: readonly number[], dir: readonly number[], m: Metric, threshold: number | null): ElementRow | null {
    let faces: FreeFace[] = [...this.skin];
    if (threshold !== null) {
      for (const b of this.vol.blocks) {
        for (let i = 0; i < b.count; i++) {
          const e = b.first + i;
          // Every face of a failing element (inside ones too: it is drawn whole).
          if (fails(this.result, m, threshold, e)) faces = faces.concat(elementFaces(this.vol, e));
        }
      }
    }
    const hit = pickElement(this.vol, faces, origin, dir);
    return hit ? this.element(hit.element) : null;
  }

  box(elements: readonly number[]): [number[], number[]] | null {
    return elementsBox(this.vol, elements);
  }

  /** The faces of `elements` as triangles (a highlight). */
  triangles(elements: readonly number[]): Float32Array {
    return elementTriangles(this.vol, elements);
  }
}

