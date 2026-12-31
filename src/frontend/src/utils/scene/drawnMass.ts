// How the objects of a take-off are drawn: each one's box and triangles, asked of the viewport on screen,
// for splitting them at a section plane (`./massSweep.ts`). No three.js.
//
// The metadata names an object and the file it is in; its mesh is the object of that name in that file's
// model, so a second copy of the model on screen is never read. Where a file has several objects of one
// name the metadata holds only one of them: the one whose box is nearest the stated centre of gravity.

import type {SourceObjects} from "@/viewport/api/sourceObjects";
import type {ViewportApi} from "@/viewport/api/viewportApi";
import type {DrawnShape} from "./massSweep";
import type {MassObjectEntry, Vec3} from "./massTakeoff";

export interface DrawnMass {
    /** How the object called `name` is drawn; null when the viewport draws no such object. */
    shapeOf(name: string): DrawnShape | null;
    /** The names of what is drawn and has no mass, each once. */
    readonly withoutMass: ReadonlySet<string>;
}

/** What `drawnMass` reads of a loaded file besides its objects with a mass. */
export interface MassSource {
    fileName: string;
    /** Whether an object is one that never has a mass of its own (a weld): not worth a word. */
    ignores(name: string): boolean;
}

/** Look up how `objects` are drawn by `viewport`, in the models of `sources`. `counted` tells the names that
 *  are weighed some other way (a mass or equipment glyph). `offset`: the scene's coordinates less the model's. */
export function drawnMass(
    objects: readonly MassObjectEntry[],
    sources: readonly MassSource[],
    counted: (name: string) => boolean,
    viewport: Pick<ViewportApi, "sourceObjects"> | null,
    offset: Vec3,
): DrawnMass {
    const wanted = new Map<string, number>();
    objects.forEach((o, i) => wanted.set(o.name, i));
    const ids = new Array<string | undefined>(objects.length);
    const boxes = new Float64Array(objects.length * 6);
    const models = new Map<string, SourceObjects>();
    const withoutMass = new Set<string>();

    const distance = (o: MassObjectEntry, box: ArrayLike<number>): number => {
        let d = 0;
        for (let k = 0; k < 3; k++) d += ((box[k] + box[k + 3]) / 2 - o.cog[k] - offset[k]) ** 2;
        return d;
    };
    for (const source of sources) {
        const model = viewport?.sourceObjects?.(source.fileName);
        if (!model) continue;
        models.set(source.fileName, model);
        model.forEach((id, name, box) => {
            const i = wanted.get(name);
            if (i === undefined) {
                if (!counted(name) && !source.ignores(name)) withoutMass.add(name);
                return;
            }
            const o = objects[i];
            if (o.source !== source.fileName) return;
            if (ids[i] !== undefined && distance(o, boxes.subarray(i * 6, i * 6 + 6)) <= distance(o, box)) return;
            ids[i] = id;
            for (let k = 0; k < 6; k++) boxes[i * 6 + k] = box[k];
        });
    }
    return {
        withoutMass,
        shapeOf(name) {
            const i = wanted.get(name);
            const id = i === undefined ? undefined : ids[i];
            if (i === undefined || id === undefined) return null;
            const model = models.get(objects[i].source ?? "");
            return {box: boxes.subarray(i * 6, i * 6 + 6), triangles: () => model?.triangles(id) ?? null};
        },
    };
}
