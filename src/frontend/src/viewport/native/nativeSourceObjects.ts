// `ViewportApi.sourceObjects` on the three.js-free viewport: the objects its reader found in the file
// (names and boxes, placed by the scene's offset), and their triangles, which are read from the file again
// as the renderer keeps the geometry on the GPU.
import type {LoadedGlbObjects} from "@/viewport/adacpp/types";
import type {ObjectMesh, SourceObjects} from "@/viewport/api/sourceObjects";

/** The objects of `table`, of the model `key`; `triangles` reads one's by its id. */
export function nativeSourceObjects(key: string, table: LoadedGlbObjects, triangles: (id: string) => ObjectMesh | null): SourceObjects {
    let byId: Map<string, number> | null = null;
    return {
        model: key,
        nameOf(id) {
            byId ??= new Map(table.ids.map((v, i) => [v, i]));
            return table.names[byId.get(id) ?? -1] || null;
        },
        forEach(visit) {
            for (let i = 0; i < table.count; i++) {
                // A level of the hierarchy draws nothing itself; an inverted box is of nothing drawn.
                if (table.segmentOffsets[i + 1] <= table.segmentOffsets[i]) continue;
                const box = table.bounds.subarray(i * 6, i * 6 + 6);
                if (box[0] <= box[3]) visit(table.ids[i], table.names[i] || table.ids[i], box);
            }
        },
        triangles,
    };
}
