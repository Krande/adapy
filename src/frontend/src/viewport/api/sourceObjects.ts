// The objects of ONE loaded model as a viewport draws them: what each is called, the box around it, and
// its triangles. Asked for by the name the model was loaded as (`ViewportApi.sourceObjects`), which is
// how the per-object metadata names its file too (state/lineageStore), so a feature that works from an
// object's metadata reads the mesh of that same object, not of a copy of it in another model.
//
// Coordinates are the scene's: the model's own plus the scene's offset (state/sceneFrameStore), where the
// model was PLACED. A model drawn beside its place for a while (`ViewportApi.shiftSource`) answers as if
// it were not. No three.js here.

export interface ObjectMesh {
    /** xyz per vertex. */
    positions: ArrayLike<number>;
    /** Three per triangle, into `positions`. */
    indices: ArrayLike<number>;
}

export interface SourceObjects {
    /** The model's key, as `ObjectRef.model` has it. */
    readonly model: string;
    /** What the object with this id is called (its name in the metadata); null when the model has no such object
     *  or no name for it. */
    nameOf(id: string): string | null;
    /** Every object that draws triangles, once: its id, its name (its id where it has none) and its box
     *  (min xyz, max xyz). `box` is reused: read it, do not keep it. The box may be larger than the
     *  object, never smaller. */
    forEach(visit: (id: string, name: string, box: ArrayLike<number>) => void): void;
    /** The triangles that draw object `id`, hidden or cut away or not. Null when there are none to read:
     *  an object drawn as lines or points, a compressed file, a result, a model whose parts move. */
    triangles(id: string): ObjectMesh | null;
}
