// state/modelCache.worker.ts
import Dexie, {Table} from "dexie";
import * as Comlink from "comlink";
import {TreeNodeData} from "@/components/tree_view/CustomNode";
import {ModelRecords, type Locks} from "./modelRecords";

export interface ModelData {
    key: string;
    hierarchy: Record<string, [string, string | number]>;
    drawRanges: Record<string, Record<number, [number, number]>>;
    faceRanges?: FaceRangesMap;
}

// In-worker, we’ll keep an in-memory map from key → its drawRanges
type DrawRangesMap = Record<string, Record<number, [number, number]>>;
// meshName → rangeId → list of [relStart, len, faceId, seq] (start/len relative to the draw range)
type FaceRangesMap = Record<string, Record<number, [number, number, number, number][]>>;
type HierarchyMap = Record<string, [string, string | number]>;

export class ModelWorkerAPI {
    private records: ModelRecords;
    private memoryCacheDrawRange = new Map<string, DrawRangesMap>();
    private memoryCacheHierarchy = new Map<string, HierarchyMap>();
    private memoryCacheFaceRange = new Map<string, FaceRangesMap>();

    constructor() {
        const db = new Dexie("ModelCacheDB");
        db.version(1).stores({models: "&key"});
        const models = db.table("models") as Table<ModelData, string>;
        const table = {
            get: (key: string) => models.get(key),
            put: (entry: ModelData) => models.put(entry),
            delete: (key: string) => models.delete(key),
            bulkDelete: (keys: string[]) => models.bulkDelete(keys),
            keys: () => models.toCollection().primaryKeys(),
        };
        const locks = (globalThis.navigator as {locks?: Locks} | undefined)?.locks;
        // Not `crypto.randomUUID`: a page not served securely has none.
        const page = Array.from(crypto.getRandomValues(new Uint32Array(4)), (n) => n.toString(36)).join("-");
        this.records = new ModelRecords(table, locks, page);
    }

    async add(key: string, hierarchy: Record<string, [string, string | number]>, drawRanges: Record<string, Record<number, [number, number]>>, faceRanges?: FaceRangesMap): Promise<void> {
        // In memory first, which is all that picking reads: it must not wait for the disk, nor for a
        // browser that refuses the write.
        this.memoryCacheDrawRange.set(key, drawRanges);
        this.memoryCacheHierarchy.set(key, hierarchy);
        if (faceRanges) this.memoryCacheFaceRange.set(key, faceRanges);
        else this.memoryCacheFaceRange.delete(key);
        this.records.put({key, hierarchy, drawRanges, faceRanges});
    }

    /** True iff this model carries per-face clickable regions (opt-in face_ranges_node extras). */
    async hasFaceRanges(key: string): Promise<boolean> {
        const fr = this.memoryCacheFaceRange.get(key);
        return !!fr && Object.keys(fr).length > 0;
    }

    /**
     * Resolve a clicked triangle to its source face region. Finds the object's draw range
     * (faceStart ∈ [start,start+len)) then the face sub-range within it (offsets are relative to
     * the draw-range start). Returns {rangeId, faceId, seq} or null.
     */
    async getFaceInfo(
        key: string,
        meshName: string,
        faceIndex: number
    ): Promise<{rangeId: string; faceId: number; seq: number; start: number; length: number} | null> {
        const faceRanges = this.memoryCacheFaceRange.get(key);
        const drawRanges = this.memoryCacheDrawRange.get(key);
        if (!faceRanges || !drawRanges) return null;
        const facesForMesh = faceRanges[meshName];
        const rangesForMesh = drawRanges[meshName];
        if (!facesForMesh || !rangesForMesh) return null;

        const faceStart = faceIndex * 3;
        for (const [rangeId, [start, length]] of Object.entries(rangesForMesh)) {
            if (faceStart >= start && faceStart < start + length) {
                const subs = facesForMesh[rangeId as unknown as number];
                if (!subs) return null;
                const rel = faceStart - start; // face offsets are relative to the draw range
                for (const [fStart, fLen, faceId, seq] of subs) {
                    if (rel >= fStart && rel < fStart + fLen) {
                        // start/length are ABSOLUTE index positions (draw-range start + face offset),
                        // ready for CustomBatchedMesh.highlightFaceRange.
                        return {rangeId, faceId, seq, start: start + fStart, length: fLen};
                    }
                }
                return null;
            }
        }
        return null;
    }

    /**
     * All face regions of a mesh as ABSOLUTE index ranges — for the GPU face picker, which bakes a
     * per-face pick id from these at registration (start = draw-range start + face offset). Empty
     * array when the model carries no face regions.
     */
    async getAllFaceRanges(
        key: string,
        meshName: string,
    ): Promise<{rangeId: string; faceId: number; seq: number; start: number; length: number}[]> {
        const faceRanges = this.memoryCacheFaceRange.get(key);
        const drawRanges = this.memoryCacheDrawRange.get(key);
        if (!faceRanges || !drawRanges) return [];
        const facesForMesh = faceRanges[meshName];
        const rangesForMesh = drawRanges[meshName];
        if (!facesForMesh || !rangesForMesh) return [];
        const out: {rangeId: string; faceId: number; seq: number; start: number; length: number}[] = [];
        for (const [rangeId, [start]] of Object.entries(rangesForMesh)) {
            const subs = facesForMesh[rangeId as unknown as number];
            if (!subs) continue;
            for (const [fStart, fLen, faceId, seq] of subs) {
                out.push({rangeId, faceId, seq, start: start + fStart, length: fLen});
            }
        }
        return out;
    }

    async get(key: string): Promise<ModelData | undefined> {
        return this.records.get(key);
    }

    /** Forget a model that has left the scene. */
    async remove(key: string): Promise<void> {
        this.memoryCacheDrawRange.delete(key);
        this.memoryCacheHierarchy.delete(key);
        this.memoryCacheFaceRange.delete(key);
        this.records.remove(key);
    }

    async listKeys(): Promise<string[]> {
        return this.records.keys();
    }

    /**
     * Off‐load the mesh/face → draw‐range logic entirely into the worker.
     * Returns [rangeId, start, length] or null if none matches.
     */
    async getDrawRange(
        key: string,
        meshName: string,
        faceIndex: number
    ): Promise<[string, number, number] | null> {
        const drawRanges = this.memoryCacheDrawRange.get(key)
        if (!drawRanges) {
            console.error("ModelWorkerAPI: No drawRanges found for key:", key);
            return null;
        }
        const rangesForMesh = drawRanges[meshName];
        if (!rangesForMesh) return null;

        const faceStart = faceIndex * 3;
        for (const [rangeId, [start, length]] of Object.entries(rangesForMesh)) {
            if (faceStart >= start && faceStart < start + length) {
                return [rangeId, start, length];
            }
        }
        return null;
    }

    async getPointId(
        key: string,
        meshName: string,
        pointIndex: number): Promise<[string, number, number] | null> {
        const drawRanges = this.memoryCacheDrawRange.get(key)
        if (!drawRanges) {
            console.error("ModelWorkerAPI: No drawRanges found for key:", key);
            return null;
        }
        const rangesForMesh = drawRanges[meshName];
        if (!rangesForMesh) return null;

        const faceStart = pointIndex;
        for (const [rangeId, [start, length]] of Object.entries(rangesForMesh)) {
            if (faceStart >= start && faceStart < start + length) {
                return [rangeId, start, length];
            }
        }
        return null;
    }

    async getPointRangeByRangeId(
        key: string,
        meshName: string,
        rangeId: string
    ): Promise<[number, number] | null> {
        const drawRanges = this.memoryCacheDrawRange.get(key);
        if (!drawRanges) {
            console.error("ModelWorkerAPI: No drawRanges found for key:", key);
            return null;
        }
        const rangesForMesh = drawRanges[meshName];
        if (!rangesForMesh) return null;
        const entry = (rangesForMesh as any)[rangeId];
        if (!entry) return null;
        const [start, length] = entry as [number, number];
        return [start, length];
    }

    async getNameFromRangeId(
        key: string,
        rangeId: string,
    ): Promise<string | null> {
        const hierarchy = this.memoryCacheHierarchy.get(key)
        if (!hierarchy) {
            console.error("ModelWorkerAPI: No hierarchy found for key:", key);
            return null;
        }
        const node = hierarchy[rangeId];
        if (!node) return null;
        return node[0];
    }

    /** Helper: build a map of elementId → meshName */
    private buildElementToMeshMap(key: string): Map<string, string> {
        const drawRanges = this.memoryCacheDrawRange.get(key) ?? {};
        const map = new Map<string, string>();
        for (const [meshName, ranges] of Object.entries(drawRanges)) {
            for (const elementId of Object.keys(ranges)) {
                map.set(elementId, meshName);
            }
        }
        return map;
    }

    /**
     * Build a pure parent/child tree from your id_hierarchy JSON.
     * Does NOT touch any THREE.Object3D or meshRefs.
     */
    buildHierarchy(
        key: string,
        hierarchy: Record<string, [string, string]>,
        start_id: number
    ): TreeNodeData | null {
        // instantiate nodes
        const nodes: Record<string, TreeNodeData> = {};
        const elementToMesh = this.buildElementToMeshMap(key);
        let id = start_id + 1;
        let id_rangeIdMap = new Map<string, string>();
        for (const [rangeId, [name]] of Object.entries(hierarchy)) {
            // convert id to string
            const string_id = String(id);
            nodes[string_id] = {
                id: string_id,
                name: name,
                children: [],
                rangeId: rangeId,
                model_key: key,
                node_name: elementToMesh.get(rangeId) ?? null,
            };
            id_rangeIdMap.set(rangeId, string_id);
            id++;
        }

        // link parents → children
        // EVERY top-level entry is kept: a GLB merged from several sources (one per site file, say)
        // carries one `"*"` root per source, and keeping only the last dropped the others' whole
        // subtrees -- their elements drew, but picking one found no tree row to select.
        const roots: TreeNodeData[] = [];
        for (const [rangeId, [, parent]] of Object.entries(hierarchy)) {
            // convert id to string
            const string_id = id_rangeIdMap.get(rangeId);
            if (!string_id) {
                console.warn(
                    `ModelWorkerAPI: No string_id found for ${rangeId} (${parent})`
                );
                continue;
            }
            if (parent === "*" || parent === null) {
                roots.push(nodes[string_id]);
            } else {
                // id_hierarchy keys are JSON strings, but the parent field is emitted as a NUMBER by
                // the native C++ writer (build_scene_extras: `hier << parent`), so a raw Map.get(0)
                // misses the "0" key and the whole tree flattens ("No parent found for X (0)").
                // Coerce to string so numeric and string parents both resolve.
                let parent_id = id_rangeIdMap.get(String(parent));
                if (!parent_id) {
                    console.warn(
                        `ModelWorkerAPI: No parent found for ${string_id} (${parent})`
                    );
                    continue;
                }
                const p = nodes[parent_id];
                if (p) p.children.push(nodes[string_id]);
            }
        }

        // natural‐sort each children array
        const sortRec = (n: TreeNodeData) => {
            n.children.sort((a, b) => {
                try {
                    return a.name.localeCompare(b.name, undefined, {
                        numeric: true,
                        sensitivity: "base",
                    });
                } catch (e) {
                    if (e instanceof TypeError) {
                        return 0;
                    }
                    throw e;
                }
            });
            n.children.forEach(sortRec);
        };
        // One root as before; several are held under a synthetic one (no rangeId: it draws nothing
        // and picks nothing), numbered after every real node so its id cannot collide.
        let root: TreeNodeData | null = roots.length === 1 ? roots[0] : null;
        if (roots.length > 1) {
            root = {
                id: String(id),
                name: roots.map((r) => r.name).join(" + "),
                children: roots,
                model_key: key,
                node_name: null,
            };
        }
        if (root) sortRec(root);

        return root;
    }

    /**
     * Find all draw ranges for elements that match the given member names
     * Returns array of [meshName, rangeId] pairs
     */
    async getDrawRangesByMemberNames(
        key: string,
        memberNames: string[]
    ): Promise<Array<[string, string]>> {
        const hierarchy = this.memoryCacheHierarchy.get(key);
        const drawRanges = this.memoryCacheDrawRange.get(key);

        if (!hierarchy || !drawRanges) {
            console.error("ModelWorkerAPI: No hierarchy or drawRanges found for key:", key);
            return [];
        }

        const results: Array<[string, string]> = [];
        const elementToMesh = this.buildElementToMeshMap(key);

        // Find all rangeIds that match the member names
        for (const [rangeId, [name]] of Object.entries(hierarchy)) {
            if (memberNames.includes(name)) {
                const meshName = elementToMesh.get(rangeId);
                if (meshName) {
                    results.push([meshName, rangeId]);
                }
            }
        }

        return results;
    }

}

Comlink.expose(new ModelWorkerAPI());
