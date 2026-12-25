import * as THREE from "three";
import {LineMaterial} from "three/examples/jsm/lines/LineMaterial";
import {LineSegments2} from "three/examples/jsm/lines/LineSegments2";
import {LineSegmentsGeometry} from "three/examples/jsm/lines/LineSegmentsGeometry";

import {clipWithModel, isClippedAway} from "../section_clipping";
import {selectedSegments} from "./lineSegmentIds";
import {selectionColor} from "@/utils/default_materials";

// Beam (line) elements, drawn with their result colour.
//
// The reference postprocessor colours beams whether or not they are drawn as solids, and so do we now.
// Previously this renderer only ran when the bake carried NO beam solids at all,
// so a deck that HAD solids showed black beams the moment the solids were
// switched off — the values were there, the colour was not.
//
// Fat lines, not THREE.Line. LineBasicMaterial's linewidth is silently ignored on
// every WebGL platform we ship to, and a one-pixel line is too thin to read a
// colour off, which is the whole point of colouring it. LineSegments2 draws each
// segment as camera-facing quads, so linewidth is real pixels.
//
// The cost of that: instanced geometry has no morph targets, so deformation is
// applied on the CPU here rather than by the GPU as it is for the meshes. That is
// affordable because it is per BEAM, not per mesh vertex — a few thousand numbers
// on a slider drag — and it is recomputed only when the influence changes.

const RESULT_LINE_SEGMENTS = "__fea_result_line_segments__";
/** The coloured beam lines' object name, for a caller that swaps them for another
 *  rendering of the same elements (the embed's beam solids). */
export const RESULT_LINE_SEGMENTS_NAME = RESULT_LINE_SEGMENTS;
const RESULT_LINE_HIGHLIGHT = "__fea_result_line_highlight__";


/** Beam lines, in pixels. Deliberately above the element-edge wireframe's
 *  hairline so a coloured beam reads as a member, not as another mesh line. */
const BEAM_LINEWIDTH = 3;

/** The selection, thicker again so it shows against the beam under it. */
const HIGHLIGHT_LINEWIDTH = 5;

function disposeChild(parent: THREE.Object3D, name: string): void {
    const existing = parent.getObjectByName(name) as LineSegments2 | undefined;
    if (!existing) return;
    existing.removeFromParent();
    existing.geometry.dispose();
    const material = existing.material;
    if (Array.isArray(material)) material.forEach((m) => m.dispose());
    else material.dispose();
}

export function clearResultLineSegments(mesh: THREE.Mesh): void {
    disposeChild(mesh, RESULT_LINE_SEGMENTS);
    disposeChild(mesh, RESULT_LINE_HIGHLIGHT);
    delete mesh.userData.__feaLineSelection;
}

/** Forget the beams entirely — the full set and any isolation of it.
 *
 *  Separate from clearing the drawn objects, which happens on every repaint: the
 *  full set is what a repaint is rebuilt from, so dropping it there would make the
 *  first repaint after an isolation permanent. */
export function forgetResultLineSegments(mesh: THREE.Mesh): void {
    clearResultLineSegments(mesh);
    delete mesh.userData.__feaLineFull;
    delete mesh.userData.__feaLineIsolation;
    delete mesh.userData.__feaLineExcluded;
}

/**
 * Drive a fat line's positions from base + influence * displacement.
 *
 * Writes into the interleaved buffer the geometry already owns rather than
 * calling setPositions again, which allocates a fresh one every call. The
 * returned hook no-ops until the influence actually moves.
 */
function morphDriver(
    line: LineSegments2,
    positions: Float32Array,
    displacement: Float32Array,
    source: THREE.Object3D,
): () => void {
    // A COPY of the undeformed positions, and it has to be.
    //
    // LineSegmentsGeometry.setPositions keeps a Float32Array it is handed rather
    // than copying it, so the array the caller built IS the geometry's instance
    // buffer. Reading base from it and then writing the deformed result back into
    // it meant every frame started from the previous frame's answer: the beams
    // walked further away on each pass of the oscillator while the shells, driven
    // by a GPU morph off an untouched base, stayed where they were.
    const base = positions.slice();
    const working = new Float32Array(base.length);
    let applied = Number.NaN;
    return () => {
        const influence = (source as THREE.Mesh).morphTargetInfluences?.[0] ?? 0;
        if (influence === applied) return;
        applied = influence;
        for (let i = 0; i < base.length; i++) {
            working[i] = base[i] + influence * displacement[i];
        }
        const attr = line.geometry.getAttribute("instanceStart") as THREE.InterleavedBufferAttribute;
        if (!attr) return;
        (attr.data.array as Float32Array).set(working);
        attr.data.needsUpdate = true;
        // Bounds follow the deformed line. LineSegments2.raycast rejects on the
        // bounding sphere before it looks at a single segment, and a sphere left
        // around the undeformed beams makes them unclickable exactly when the
        // model is warped far enough that you want to click one.
        line.geometry.computeBoundingBox();
        line.geometry.computeBoundingSphere();
    };
}

function buildLine(
    positions: Float32Array,
    colors: Float32Array | null,
    color: number | undefined,
    linewidth: number,
): LineSegments2 {
    const geometry = new LineSegmentsGeometry();
    geometry.setPositions(positions);
    if (colors) geometry.setColors(colors);
    const material = new LineMaterial({
        color: color ?? 0xffffff,
        linewidth,
        vertexColors: !!colors,
        // Depth ON: a line that draws through the hull looked, on the deck this
        // was built against, exactly like a stray line across the model.
        depthTest: true,
    });
    const line = new LineSegments2(geometry, material);
    line.frustumCulled = false;
    // Layer 1: drawn, never picked. Element picking continues through the parent
    // mesh's draw ranges rather than intercepting raycasts here.
    line.layers.set(1);
    return line;
}

/** Everything needed to draw the beam lines, kept so a subset can be redrawn. */
interface LineData {
    positions: Float32Array;
    colors: Float32Array;
    displacement: Float32Array;
    segmentIds: readonly string[];
}

/** Take the segments belonging to `keep` (all, when null) and not to `drop` out of a full set. */
function subsetOf(data: LineData, keep: ReadonlySet<string> | null, drop?: ReadonlySet<string>): LineData {
    const picked: number[] = [];
    for (let i = 0; i < data.segmentIds.length; i++) {
        const id = data.segmentIds[i];
        if ((keep === null || keep.has(id)) && !drop?.has(id)) picked.push(i);
    }
    const positions = new Float32Array(picked.length * 6);
    const colors = new Float32Array(picked.length * 6);
    const displacement = new Float32Array(picked.length * 6);
    const segmentIds: string[] = new Array(picked.length);
    for (let out = 0; out < picked.length; out++) {
        const from = picked[out] * 6;
        positions.set(data.positions.subarray(from, from + 6), out * 6);
        colors.set(data.colors.subarray(from, from + 6), out * 6);
        displacement.set(data.displacement.subarray(from, from + 6), out * 6);
        segmentIds[out] = data.segmentIds[picked[out]];
    }
    return {positions, colors, displacement, segmentIds};
}

/**
 * Show only the beams in `keep`, or all of them again when null.
 *
 * The counterpart of hiding draw ranges on the mesh, for the elements that have
 * none. Isolating "the S355 members" hid every plate and left every beam drawn,
 * because a beam contributes no triangles for a draw range to hide — so the one
 * kind of element the isolation could not touch was the kind a stiffener
 * selection is mostly made of.
 *
 * A rebuild rather than a visibility flag: the lines are one instanced geometry,
 * and there is no per-segment `visible`. Cheap — a few thousand floats, on a
 * click.
 *
 * The choice is remembered on the mesh so a repaint (a new step, a new component)
 * re-applies it. Without that, changing step silently un-isolated the beams.
 */
export function setResultLineSegmentsIsolation(
    mesh: THREE.Mesh,
    keep: ReadonlySet<string> | null,
): void {
    const full = mesh.userData.__feaLineFull as LineData | undefined;
    if (keep === null) delete mesh.userData.__feaLineIsolation;
    else mesh.userData.__feaLineIsolation = keep;
    if (!full) return;
    installLines(mesh, shownOf(mesh, full));
}

/**
 * Never draw the beams in `ids` as lines.
 *
 * Separate from the isolation, which a group picker owns and replaces wholesale:
 * these are elements whose node-to-node line is not where the element is (GeniE's
 * dummy-mass beams run, node to node, from each footprint node to one COG node),
 * and no isolation should bring that web back. Remembered like the isolation, so
 * a repaint keeps it.
 */
export function setResultLineSegmentsExcluded(mesh: THREE.Mesh, ids: ReadonlySet<string> | null): void {
    const next = ids === null || ids.size === 0 ? undefined : ids;
    // Nothing to redo: every load and isolation re-applies this, and a rebuild
    // disposes and re-creates the lines' GPU buffers for no change.
    if (mesh.userData.__feaLineExcluded === next) return;
    if (next === undefined) delete mesh.userData.__feaLineExcluded;
    else mesh.userData.__feaLineExcluded = next;
    const full = mesh.userData.__feaLineFull as LineData | undefined;
    if (full) installLines(mesh, shownOf(mesh, full));
}

/** Is the beam `id` among the coloured lines drawn on `mesh`: inside the isolation (when
 *  there is one) and not excluded. Whether the lines are on screen at all is the caller's
 *  question -- they stand aside for the beam solids. */
export function resultLineShown(mesh: THREE.Object3D, id: string): boolean {
    const keep = mesh.userData.__feaLineIsolation as ReadonlySet<string> | undefined;
    const drop = mesh.userData.__feaLineExcluded as ReadonlySet<string> | undefined;
    return (!keep || keep.has(id)) && !drop?.has(id);
}

/** The mesh's hidden ranges: a hidden beam is hidden by its id (`E<label>`), as a plate is, though no
 *  triangle of the mesh draws it. */
const hiddenOf = (mesh: THREE.Mesh): ReadonlySet<string> | undefined => {
    const hidden = (mesh as unknown as {getHiddenRanges?: () => ReadonlySet<string>}).getHiddenRanges?.();
    return hidden && hidden.size ? hidden : undefined;
};

/** What of `full` is drawn: the isolation's members, less the excluded and the hidden. */
function shownOf(mesh: THREE.Mesh, full: LineData): LineData {
    const keep = (mesh.userData.__feaLineIsolation as ReadonlySet<string> | undefined) ?? null;
    const excluded = mesh.userData.__feaLineExcluded as ReadonlySet<string> | undefined;
    const hidden = hiddenOf(mesh);
    const drop = excluded && hidden ? new Set([...excluded, ...hidden]) : (excluded ?? hidden);
    return keep === null && !drop ? full : subsetOf(full, keep, drop);
}

/** Draw the beams again when the mesh's hidden ranges change: a hide, an unhide, an isolate. Once per
 *  mesh; the lines are rebuilt from the full set the last paint left (a repaint keeps it too). */
function followHidden(mesh: THREE.Mesh): void {
    if (mesh.userData.__feaLineFollowsHidden) return;
    const on = (mesh as unknown as {onHiddenChange?: (l: () => void) => () => void}).onHiddenChange;
    if (!on) return;
    mesh.userData.__feaLineFollowsHidden = true;
    on.call(mesh, () => {
        const full = mesh.userData.__feaLineFull as LineData | undefined;
        if (!full) return;
        installLines(mesh, shownOf(mesh, full));
        // The selection outline is drawn from the lines: put it back.
        const restore = mesh.userData.__feaLineSelection as ((ids: readonly string[]) => void) | undefined;
        const selected = Array.from((mesh as unknown as {selectedRanges?: Set<string>}).selectedRanges ?? []);
        if (restore && selected.length) restore(selected);
    });
}

/** Install a result-coloured rendering of the line elements.
 *
 * Positions, colours and displacement carry two duplicated vertices per element,
 * so discontinuous element values never bleed across beam ends. */
export function installResultLineSegments(
    mesh: THREE.Mesh,
    positions: Float32Array,
    colors: Float32Array,
    displacement: Float32Array,
    segmentIds: readonly string[] = [],
): void {
    const full = {positions, colors, displacement, segmentIds};
    mesh.userData.__feaLineFull = full;
    followHidden(mesh);
    // A repaint rebuilds these from scratch, so an isolation set before it would
    // otherwise be lost — the beams would come back while the plates stayed hidden.
    installLines(mesh, shownOf(mesh, full));
}

function installLines(mesh: THREE.Mesh, data: LineData): void {
    const {positions, colors, displacement, segmentIds} = data;
    clearResultLineSegments(mesh);
    if (positions.length === 0) return;

    const segments = buildLine(positions, colors, undefined, BEAM_LINEWIDTH);
    segments.name = RESULT_LINE_SEGMENTS;
    segments.renderOrder = 4;

    const drive = morphDriver(segments, positions, displacement, mesh);
    segments.onBeforeRender = (renderer) => {
        // LineMaterial needs the drawing-buffer size to turn linewidth into
        // pixels; without it the lines render at a nonsense width after a resize.
        renderer.getSize((segments.material as LineMaterial).resolution);
        drive();
    };
    // Built fresh on every repaint, and a repaint (a step, a component, "colour by
    // section") comes long after the section planes were applied to the model. Only
    // a tag, and these beams showed straight through the cut until a plane moved.
    clipWithModel(segments);
    mesh.add(segments);

    // Which element each drawn segment belongs to, carried on the object the
    // raycast returns so a hit can be named without a second lookup table.
    segments.userData.__feaSegmentIds = segmentIds;

    // A generic hook rather than an import from the selection machinery: the mesh
    // this hangs off is a CustomBatchedMesh, which has no business knowing about
    // FEA line rendering, and this keeps the dependency pointing one way.
    if (segmentIds.length) {
        mesh.userData.__feaLineSelection = (selected: readonly string[]) =>
            highlightResultLineSegments(mesh, positions, displacement, segmentIds, selected);
    }
}

/**
 * Draw the selected elements' line segments in the selection colour.
 *
 * A separate object rather than a recolour of the base one: the base geometry's
 * colour attribute is the result field, and overwriting part of it would mean
 * restoring it exactly on deselect.
 */
export function highlightResultLineSegments(
    mesh: THREE.Mesh,
    positions: Float32Array,
    displacement: Float32Array,
    segmentIds: readonly string[],
    selected: readonly string[],
): void {
    disposeChild(mesh, RESULT_LINE_HIGHLIGHT);

    const picked = selectedSegments(segmentIds, selected);
    if (picked.length === 0) return;

    const pos = new Float32Array(picked.length * 6);
    const disp = new Float32Array(picked.length * 6);
    for (let i = 0; i < picked.length; i++) {
        // Two vertices per segment, three floats each.
        const from = picked[i] * 6;
        pos.set(positions.subarray(from, from + 6), i * 6);
        disp.set(displacement.subarray(from, from + 6), i * 6);
    }

    const highlight = buildLine(pos, null, undefined, HIGHLIGHT_LINEWIDTH);
    // The selection's colour object itself (utils/default_materials): it follows the setting.
    (highlight.material as LineMaterial).uniforms.diffuse.value = selectionColor();
    highlight.name = RESULT_LINE_HIGHLIGHT;
    // Above the result lines (4) and the element edges (3).
    highlight.renderOrder = 9;
    const drive = morphDriver(highlight, pos, disp, mesh);
    highlight.onBeforeRender = (renderer) => {
        renderer.getSize((highlight.material as LineMaterial).resolution);
        drive();
    };
    clipWithModel(highlight);
    mesh.add(highlight);
}

/**
 * The beam under the cursor, or null.
 *
 * Line elements are the one part of an FE model with nothing to click. Picking
 * goes through the main mesh's draw ranges, a beam contributes no triangles to
 * it, and with the section solids switched off there is simply no surface under
 * the pointer — the beam is drawn, and clicking it does nothing. That is what
 * this closes: the drawn line is what gets picked, so what you can see you can
 * select.
 *
 * Screen-space, via LineSegments2's own raycast, so the clickable width is the
 * width you see plus the caller's threshold rather than a mathematical line
 * nobody can hit.
 */
export function pickResultLineSegment(
    mesh: THREE.Object3D,
    raycaster: THREE.Raycaster,
): {rangeId: string; point: THREE.Vector3; distance: number} | null {
    const line = mesh.getObjectByName(RESULT_LINE_SEGMENTS) as LineSegments2 | undefined;
    if (!line || !line.visible) return null;
    const ids = line.userData.__feaSegmentIds as readonly string[] | undefined;
    if (!ids || ids.length === 0) return null;

    const hits: THREE.Intersection[] = [];
    // The line sits on layer 1 so it stays out of the scene-wide raycast; this
    // one asks it directly, so the layer mask must not be consulted.
    line.raycast(raycaster, hits);
    // What a section plane cuts away is not drawn, so it must not be hit either: a
    // click on empty space beyond the cut would select a beam nobody can see. The
    // planes are the line's own, so the pick agrees with the render.
    const planes = (line.material as LineMaterial).clippingPlanes;
    const shown = hits.filter((hit) => !isClippedAway(hit.point, planes));
    if (shown.length === 0) return null;
    shown.sort((a, b) => a.distance - b.distance);
    const hit = shown[0];
    const segment = hit.faceIndex ?? -1;
    if (segment < 0 || segment >= ids.length) return null;
    return {rangeId: ids[segment], point: hit.point.clone(), distance: hit.distance};
}

/** Has this mesh got coloured beam lines at all?
 *
 *  Only an ELEMENT field builds them — a nodal field paints the shells and clears
 *  them. So "are result colours on" does not answer "is a beam being drawn in
 *  colour", and treating the two as the same made a beam disappear entirely under a
 *  displacement field: the grey element edge stood aside for a coloured line that
 *  was never installed. */
export function hasResultLineSegments(mesh: THREE.Object3D): boolean {
    return !!mesh.getObjectByName(RESULT_LINE_SEGMENTS);
}

/** Show or hide the coloured beam lines — the counterpart to the beam-solid
 *  toggle, since the two are alternative renderings of the same elements. */
export function setResultLineSegmentsVisible(mesh: THREE.Object3D, visible: boolean): void {
    for (const name of [RESULT_LINE_SEGMENTS, RESULT_LINE_HIGHLIGHT]) {
        const child = mesh.getObjectByName(name);
        if (child) child.visible = visible;
    }
}
