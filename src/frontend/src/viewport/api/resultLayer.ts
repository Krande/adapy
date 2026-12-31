// What a viewport draws of an FEA result: a mesh whose per-vertex colours and displacement are
// replaced step by step, and whose deformation scale changes every frame while a result plays.
//
// The numbers are computed once, outside any viewport, as plain typed arrays
// (utils/scene/fea/nodalFieldPaint.ts): a colour and an un-scaled displacement per vertex. A layer
// only draws them. The drawn position of a vertex is `base + influence * displacement`, so playing
// a mode shape or dragging the scale is one number per frame and no vertex data moves.
//
// Nothing in this module (or anything it imports at runtime) may import three.js: the
// three.js-free viewport's chunk depends on it.

/** The objects a result mesh is made of (the elements of an FEA mesh): what a click on it picks,
 *  and what is selected, hidden and shown one at a time through the viewport's own interface, as
 *  `ObjectRef {model, id}`. A viewport that keeps its objects elsewhere ignores it. */
export interface ResultMeshObjects {
    /** The model the objects belong to. Meshes naming the same model share its objects. */
    model: string;
    /** The file the model came from, as the loaded-models list names it. */
    sourceName?: string;
    /** Every object id of the model: the same list for every mesh of it. */
    ids: readonly string[];
    /** The part of the index list each object draws here: start and count, two numbers per
     *  segment, ascending and not overlapping. An object may have none (it is drawn by another
     *  mesh, or not at all). */
    segments: Uint32Array;
    /** The object (an index into `ids`) of each segment. */
    objectOf: Int32Array;
}

/** A result mesh as plain data, in the mesh's own (source) vertex numbering. */
export interface ResultMeshData {
    /** xyz per vertex: the undeformed shape. */
    positions: Float32Array;
    /** Corner indices into `positions`: three per triangle, two per line. Null draws the vertices
     *  in order. */
    indices: Uint32Array | null;
    topology: "triangles" | "lines" | "points";
    /** Where the mesh stands in the model: a column-major 4x4, identity when absent. The
     *  displacement is in the mesh's own axes, as the positions are. */
    matrix?: ArrayLike<number> | null;
    /** One colour for the whole layer (linear RGB in 0..1) until `setColors` paints it; a line
     *  layer that is never painted (element edges) keeps it. */
    color?: readonly [number, number, number];
    /** Lines: their width, points: their diameter, in CSS pixels. One pixel (lines) and a small
     *  dot (points) when absent. */
    sizePx?: number;
    /** How opaque the layer is, 0..1; fully opaque when absent. */
    opacity?: number;
    /** The vertices (xyz each) the model's box is measured over, when the mesh draws only some of what it
     *  stands for (faces made again without the nodes only beams use); `positions` when absent. */
    extent?: Float32Array;
    /** The objects the mesh is made of, when they can be picked, selected and hidden. The viewport then keeps
     *  `positions` and `indices` themselves (it outlines the selected ones): they may not be changed afterwards. */
    objects?: ResultMeshObjects;
    /** Drawn as an annotation over the model instead of as part of it: unlit, never picked, and
     *  in front of the faces it lies on. What an overlay of lines or points is made of, and the
     *  colours a feature paints over elements. */
    overlay?: ResultOverlayLook;
}

/** How a mesh that is an annotation (`ResultMeshData.overlay`) is drawn. */
export interface ResultOverlayLook {
    /** Over the model, never hidden behind it. */
    onTop?: boolean;
    /** Cut by the section planes; true when left out. */
    clipped?: boolean;
    /** Lines: dashes, measured by `distances` (the length along the line at each vertex). */
    dashed?: {dash: number; gap: number; distances: Float32Array};
    /** Triangles: drawn from their front only; from both sides when left out. */
    frontOnly?: boolean;
    /** Triangles: lit as the model is, with this material, instead of unlit. */
    lit?: {metalness: number; roughness: number};
    /** With `lit`: a normal per vertex (xyz), each face's own when absent. */
    normals?: Float32Array | null;
    /** three.js' renderOrder, among see-through and on-top annotations. */
    renderOrder?: number;
    /** False: it leaves the depth as it found it (three.js' `depthWrite: false`), so what is drawn
     *  after it still shows where it is. True when left out. */
    depthWrite?: boolean;
    /** Faces drawn over the model: how far in front of what lies on them they still win, in world units (a box
     *  over plates modelled a few centimetres outside it, seen close up). Two pixels' worth when left out. */
    depthReach?: number;
}

/** One mesh of a shown result. Each call replaces what the previous one of its kind set; the arrays
 *  handed in to it are read during the call and not kept, so a caller reuses its buffers across steps. */
export interface ResultMeshLayer {
    /** Vertices of the mesh: every array below holds three floats for each. */
    readonly vertexCount: number;
    /** RGB per vertex, each channel in 0..1 (linear). */
    setColors(rgb: Float32Array): void;
    /** The step's displacement, xyz per vertex, not scaled. */
    setDisplacement(xyz: Float32Array): void;
    /** How much of the displacement is drawn: the deformation scale times the playback factor. */
    setInfluence(influence: number): void;
    /** Draw the painted colours (true, the state after `setColors`) or the layer's plain colour. */
    setColorsVisible(visible: boolean): void;
    /** The layer's plain colour (linear RGB in 0..1): what it is drawn in while its painted
     *  colours are not. Null gives back the colour it was made with. */
    setColor(rgb: readonly [number, number, number] | null): void;
    /** How opaque the layer is drawn from now on, 0..1. */
    setOpacity(opacity: number): void;
    setVisible(visible: boolean): void;
    /** Take the mesh off the viewport. The layer does nothing afterwards. */
    remove(): void;
}

/** The result-drawing part of a viewport (`ViewportApi.results`). */
export interface ViewportResults {
    /** Draw `data` as a result mesh. With `replaceModel` it becomes what the viewport shows: the
     *  loaded model goes, and the camera frames the mesh. */
    createResultMesh(data: ResultMeshData, opts?: {replaceModel?: boolean}): ResultMeshLayer;
}

/** The diagonal of the box around `positions` (xyz per vertex): the size a deformation scale is
 *  chosen against. 0 for an empty mesh. */
export function positionsDiagonal(positions: Float32Array): number {
    if (positions.length < 3) return 0;
    let x0 = Infinity, y0 = Infinity, z0 = Infinity, x1 = -Infinity, y1 = -Infinity, z1 = -Infinity;
    for (let i = 0; i + 2 < positions.length; i += 3) {
        const x = positions[i], y = positions[i + 1], z = positions[i + 2];
        if (x < x0) x0 = x;
        if (x > x1) x1 = x;
        if (y < y0) y0 = y;
        if (y > y1) y1 = y;
        if (z < z0) z0 = z;
        if (z > z1) z1 = z;
    }
    return Math.hypot(x1 - x0, y1 - y0, z1 - z0);
}
