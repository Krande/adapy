// FEA streaming: a result drawn through result layers.
//
// Owns: one streamed result on a viewport that is given typed arrays to draw
// (viewport/api/resultLayer.ts) instead of a three.js scene to edit: the mesh
// read from the bake's GLB as plain arrays, a face layer and the element-edge
// layers over it, a nodal field painted as colours and displacement
// (nodalFieldPaint.ts), the session registered with the controls and the legend
// (resultStores.ts), and the step callback. The three.js-free viewport shows
// results through this; the three.js viewport keeps its own loader
// (handlers/load_fea_streaming), which paints with the same kernel and
// registers through the same stores.
//
// Drawn here: nodal and element (integration point) fields on the shown mesh, with warp, steps
// and playback; an element field's result-point markers and the coloured lines of its line
// elements; beam elements as their sections; the undeformed outline; load combinations computed
// on request. The elements are objects of the viewport (picked, selected, hidden) and the rows
// of the Scene tree; a beam that only a coloured line draws is one too (hidden, shown, isolated
// and selected, though a click does not pick a line). An element's colour
// is its own, so the first element field makes the faces element-local (elemFieldPaint.ts) and
// every later paint goes through that numbering.
//
// No three.js in this module or in anything it imports.

import {capabilities} from "@/services/capabilities";
import type {FeaCapability} from "@/services/capabilities/types";
import type {FeaFetcher} from "@/services/fea/feaFetcher";
import {prefetchCase, resolveCase, resolveEnvelope} from "@/services/fea/feaCaseResolver";
import {withFieldDetail} from "@/services/fea/feaFieldDetail";
import {caseManifestView, isCaseRef} from "@/services/fea/feaStepRef";
import {FEA_STEP_CACHE} from "@/services/fea/stepCache";
import {fetchElemFieldStep} from "@/services/feaElemFieldBlob";
import {fetchFieldStep} from "@/services/feaFieldBlob";
import {fetchMeshEdges} from "@/services/feaMeshEdges";
import {fetchMeshElements} from "@/services/feaMeshElements";
import type {FeaManifest, FeaManifestField} from "@/services/viewerApi";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {useFemConceptsStore} from "@/state/femConceptsStore";
import {useOptionsStore} from "@/state/optionsStore";
import {usePerfStore} from "@/state/perfStore";
import {placeInSceneFrame} from "@/state/sceneFrameStore";
import type {Box6} from "@/viewport/api/sceneFrame";
import {useVisibilityStore} from "@/state/visibilityStore";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {readGlbMesh, type GlbMesh} from "@/utils/glb/glbMesh";
// An sRGB hex colour (0xrrggbb) as linear RGB in 0..1, which is what a layer takes.
import {linearHex as linear} from "@/utils/scene/sceneColor";
import {positionsDiagonal, type ResultMeshLayer, type ResultMeshObjects, type ViewportResults} from "@/viewport/api/resultLayer";
import {addObjectAt} from "@/viewport/api/objectAt";
import {activeViewport, followActiveViewport, notifyModelLoaded, type ObjectRef, type ViewportApi} from "@/viewport/api/viewportApi";
import {beamSolidNodalColors, beamSolidVertexValue, nodalScalars} from "../beamSolidNodalColors";
import {computeBeamSolidEdges, type BeamSolidEdgeData} from "../beamSolidFeatureEdges";
import {beamSolidDisplacement} from "../beamSolidWarp";
import {hasLazyCases, legendScopeFor, mergeCaseSteps, nextCaseToPrefetch, slotCount, slotRef} from "../caseSteps";
import {FEA_BEAM_EDGE_COLOR, FEA_EDGE_COLOR, FEA_UNDEFORMED_COLOR} from "../edgeColors";
import {edgeFadeOpacity, pixelsPerUnitAtFocus, typicalEdgeLength} from "../edgeFade";
import {feaEdgeLinear, onFeaEdgeLookChange} from "../edgeLook";
import {withoutEdges} from "../edgeSplit";
import {elementLocalVertices, expandTriplesInto, paintElemField, shownElemFieldRange, type PaintedPoints} from "../elemFieldPaint";
import {notifyFeaTargetGone, registerFeaTarget, type FeaOverlayTarget} from "../elementSource";
import {edgeOwners, maskHiddenEdges, type EdgeOwners} from "../feaEdgeFilter";
import type {LabelSource} from "../labelPlacement";
import {paintNodalField} from "../nodalFieldPaint";
import {isPropertyField} from "../propertyColors";
import {RangeAccumulator} from "../rangeAccumulator";
import {isTimeHistory} from "../timeHistory";
import {feaUnpaintedColor, onFeaUnpaintedColorChange} from "../unpaintedColor";
import {recordLayerValues} from "../visibleValues";
import {manifestHasBeamSolids} from "./beamSolidsToggle";
import {loadBeamSolidData, type BeamSolidData} from "./layerBeamSolids";
import {framesKey} from "./framesKey";
import {colorsFromBytes, LayerFrameRecorder} from "./layerFrames";
import {PaintedPointsLayer, ResultGroup} from "./layerGroup";
import {inFrontOf, lineAt} from "./layerLinePick";
import {elementLabels, lineObjects, linesWithout, pointObjects} from "./layerLines";
import {makeLayerOverlayTarget, type LayerMeshView} from "./layerOverlayTarget";
import {preloadFrames, prefetchFieldSteps, upcomingSteps} from "./prefetch";
import {syncResultStores} from "./resultStores";
import {requestStep} from "./stepQueue";
import type {ApplyStepOptions, LoadFeaStreaming, LoadFeaStreamingArgs} from "./types";
import {resolveWarpSource} from "./warpSource";

/** Result-point markers and the coloured lines of line elements, in CSS pixels: as the three.js
 *  viewport draws them. */
const MARKER_SIZE_PX = 7;
const RESULT_LINE_WIDTH_PX = 3;
const UNDEFORMED_OPACITY = 0.45;

interface LayerSession {
    sourceName: string;
    manifest: FeaManifest;
    scope: string;
    /** The viewport part the layers were made on: another viewport on screen is another session. */
    results: ViewportResults;
    /** The mesh as the bake wrote it: its nodes, and the index list in node numbering. */
    mesh: GlbMesh;
    /** Undeformed node positions, xyz per node. */
    basePositions: Float32Array;
    /** ``E<label>`` -> ``[start, count]`` in the index list for each element that has triangles;
     *  null when the bake has no elements sidecar. */
    drawRanges: Map<string, [number, number]> | null;
    /** The elements as objects of the viewport: picked, selected and hidden one at a time. Null
     *  when the bake has no elements sidecar. */
    objects: ResultMeshObjects | null;
    /** Where each element without faces (a beam, drawn as a line or as its section) is among the
     *  objects, by its label. */
    lineElements: Map<number, number> | null;
    /** The ids of the elements hidden on the viewport now. */
    hidden: Set<string>;
    /** The element edges as index pairs into the nodes, kept for the undeformed outline. */
    edgeIndices: Uint32Array | null;
    /** The edges of the elements that have faces, as the bake gave them, and which elements each
     *  borders (worked out the first time elements are hidden). */
    shellEdgeIndices: Uint32Array | null;
    edgeOwners: EdgeOwners | null;
    /** Whether the edges on screen leave out those of hidden elements, and whether they are to
     *  stay (the rest of an isolation, drawn as a wireframe). */
    shellEdgesMasked: boolean;
    hiddenEdgesKept: boolean;
    /** 1 for each node a face uses, or null when every node is drawn. */
    drawn: Uint8Array | null;
    /** What is drawn in colour now, worked out once per visibility (``drawnColoured``). */
    shownNodes: DrawnColoured | null;
    /** The displacement the layers hold now, xyz per node: what a layer made later starts from. */
    lastDisplacement: Float32Array | null;
    /** The colours the faces and the beam sections were last given, in the numbering each is
     *  drawn in: what a recorded frame keeps. */
    lastFaceColors: Float32Array | null;
    lastSolidColors: Float32Array | null;
    /** The result points and the coloured lines the last paint drew; null when it drew none. */
    lastMarkers: PaintedPoints | null;
    lastLines: PaintedPoints | null;
    /** Goes up each time a displacement is written to the layers. */
    displacementWrites: number;
    /** The displacement the beam sections hold now, xyz per vertex of theirs. */
    solidsDisplacement: Float32Array | null;
    /** Layers something else drew over the result (colours a plugin paints over elements): each
     *  moves with the vertices of the mesh it lies on. */
    pinned: Set<PinnedLayer>;
    /** Whether the last paint measured its scale over what is drawn. */
    rangeFromShown: boolean;
    /** Everything the result is made of on the viewport: what the controls and the playback
     *  driver scale. */
    group: ResultGroup;
    faces: ResultMeshLayer;
    /** The node each vertex of the faces is, once an element field made them element-local;
     *  null while the faces are in node numbering. */
    renderToSource: Uint32Array | null;
    /** Element-local faces are drawn in order: 0, 1, 2, ... */
    localIndices: Uint32Array | null;
    /** The edges of the elements with faces, and those of the line elements. */
    shellEdges: ResultMeshLayer | null;
    beamEdges: ResultMeshLayer | null;
    markers: PaintedPointsLayer;
    lines: PaintedPointsLayer;
    /** The undeformed outline, while it is asked for. */
    ghost: ResultMeshLayer | null;
    /** The beam sections the bake wrote (null: none), and what draws them once they are asked
     *  for: a layer, element-local like the faces after the first element field painted on it. */
    solids: BeamSolidData | null;
    solidsLayer: ResultMeshLayer | null;
    solidsLocal: {renderToSource: Uint32Array; indices: Uint32Array; colors: Float32Array; displacement: Float32Array} | null;
    /** Whether the beam sections carry the colours of the field shown. */
    solidsPainted: boolean;
    /** The edges of the beam sections, once they were asked for: the pairs of their vertices
     *  with the beam each outlines, and the lines that draw those of the beams not hidden. */
    solidEdgeData: BeamSolidEdgeData | null;
    solidEdgesPending: boolean;
    solidEdges: ResultMeshLayer | null;
    /** How far apart the shell grid's edges are, in model units (0: no grid), and how opaque the
     *  grid is drawn now: it fades as it is zoomed out (../edgeFade.ts). */
    edgeSpacing: number;
    edgeOpacity: number;
    /** Reused across steps, in node numbering: a step allocates nothing. */
    displacement: Float32Array;
    colors: Float32Array;
    /** The same for element-local faces, made with them. */
    renderDisplacement: Float32Array | null;
    renderColors: Float32Array | null;
    /** The identity numbering, for an element field averaged onto faces in node numbering. */
    identity: Uint32Array | null;
    unsubscribe: () => void;
}

/** A layer drawn over one of the result's meshes: the vertex of that mesh each of its vertices is,
 *  and the buffer its displacement is written through. */
interface PinnedLayer {
    layer: ResultMeshLayer;
    on: "model" | "beamSolids";
    toSource: Uint32Array;
    displacement: Float32Array;
}

let session: LayerSession | null = null;
// The (source, field, component) the last playback frame registered with the controls and the
// legend. While it matches, a playback frame only repaints: nothing they show can have changed
// between two frames of one play, and registering again woke every subscriber on each frame.
let playbackSyncedFor: string | null = null;
// The slot the step callback last asked for: tells a walk through the list (start on the next
// combination) from a jump (start nothing).
let lastAppliedSlot: number | null = null;
// The running "load every frame" job, and what it is loading. A load of anything else stops it.
let preload: {key: string; abort: AbortController} | null = null;
// The frames this play has painted, kept to be shown again on its next pass (./layerFrames.ts).
let frames: LayerFrameRecorder | null = null;

const labelSources = new WeakMap<LayerSession, LabelSource>();

/** The result shown through layers as what number labels are placed on (labelPlacement.ts): its
 *  elements, their nodes, and where each node is at the deformation drawn now. Null when no
 *  result is shown this way or it has no elements to label. */
export function layerLabelSource(): LabelSource | null {
    const s = session;
    if (!s || !s.drawRanges || !s.mesh.indices || s.mesh.topology !== "triangles") return null;
    let source = labelSources.get(s);
    if (!source) {
        const base = s.basePositions, m = s.mesh.matrix;
        source = {
            ranges: s.drawRanges,
            index: s.mesh.indices,
            position: (node, out, at) => {
                const i = node * 3;
                if (i + 2 >= base.length) return false;
                const moved = s.lastDisplacement, k = s.group.scale;
                const x = base[i] + (moved ? k * moved[i] : 0);
                const y = base[i + 1] + (moved ? k * moved[i + 1] : 0);
                const z = base[i + 2] + (moved ? k * moved[i + 2] : 0);
                out[at] = m[0] * x + m[4] * y + m[8] * z + m[12];
                out[at + 1] = m[1] * x + m[5] * y + m[9] * z + m[13];
                out[at + 2] = m[2] * x + m[6] * y + m[10] * z + m[14];
                return true;
            },
            isHidden: (key) => s.hidden.has(key),
        };
        labelSources.set(s, source);
    }
    return source;
}

let selectedElements: {token: unknown; ids: ReadonlySet<string> | null} | null = null;

/** The elements of the result shown through layers that are selected on the viewport, by their
 *  keys; null when none is. Read again only when the selection has changed. */
export function layerSelectedElements(): ReadonlySet<string> | null {
    const s = session;
    const viewport = activeViewport();
    if (!s?.objects || !viewport) return null;
    const token = viewport.selectionToken();
    const read = selectedElements;
    if (read && read.token === token) return read.ids;
    const ids = new Set<string>();
    if (viewport.selectionCount() > 0) {
        for (const ref of viewport.selection()) if (ref.model === s.objects.model) ids.add(ref.id);
    }
    const now = {token, ids: ids.size ? ids : null};
    selectedElements = now;
    return now.ids;
}

/** The scope a result shown through layers was loaded from, when `sourceName` is that result. */
export function layerSessionScope(sourceName: string | null | undefined): string | null {
    return session && sourceName && session.sourceName === sourceName ? session.scope : null;
}

/** Is a result shown through layers now. */
export function layerSessionActive(): boolean {
    return session !== null;
}

/** End the session: its layers leave the viewport. Called by the FEA teardown, so it must not
 *  assume one is open. */
export function closeLayerSession(): void {
    const s = session;
    if (!s) return;
    session = null;
    playbackSyncedFor = null;
    lastAppliedSlot = null;
    preload?.abort.abort();
    preload = null;
    frames?.dispose();
    frames = null;
    recordLayerValues(null);
    s.unsubscribe();
    s.group.remove();
    s.pinned.clear();
    const target = overlayTargets.get(s);
    if (target) notifyFeaTargetGone(target.token);
}

const overlayTargets = new WeakMap<LayerSession, FeaOverlayTarget>();

/** The result shown through layers as what overlays are drawn on (../elementSource.ts): its
 *  faces and beam sections at the deformation shown, element paint, hiding and isolating. */
function overlayTarget(s: LayerSession): FeaOverlayTarget {
    let target = overlayTargets.get(s);
    if (target) return target;
    const faces: LayerMeshView | null =
        s.drawRanges && s.mesh.indices && s.mesh.topology === "triangles"
            ? {positions: s.basePositions, indices: s.mesh.indices, ranges: s.drawRanges, displacement: () => s.lastDisplacement}
            : null;
    let solids: LayerMeshView | null = null;
    target = makeLayerOverlayTarget({
        results: s.results,
        matrix: s.mesh.matrix,
        model: s.objects?.model ?? null,
        ids: s.objects?.ids ?? null,
        mesh: (on) => {
            if (on === "model") return faces;
            if (!solidsOn(s) || !s.solidsLayer) return null;
            const data = s.solids!;
            return (solids ??= {positions: data.positions, indices: data.indices, ranges: data.drawRanges, displacement: () => s.solidsDisplacement});
        },
        scale: () => s.group.scale,
        serial: () => s.displacementWrites,
        pin: (layer, toSource, on) => {
            const pinned: PinnedLayer = {layer, on, toSource, displacement: new Float32Array(toSource.length * 3)};
            s.pinned.add(pinned);
            s.group.add(layer);
            const moved = on === "model" ? s.lastDisplacement : s.solidsDisplacement;
            if (moved) movePinned(pinned, moved);
            return () => {
                if (s.pinned.delete(pinned)) s.group.drop(layer);
            };
        },
    });
    overlayTargets.set(s, target);
    return target;
}

function movePinned(pinned: PinnedLayer, source: Float32Array): void {
    expandTriplesInto(source, pinned.toSource, pinned.displacement);
    pinned.layer.setDisplacement(pinned.displacement);
}

registerFeaTarget(() => (session ? overlayTarget(session) : null));

/** The bake's element edges as index pairs into the nodes: the shell grid, and the beam members
 *  when the bake says which those are. Best-effort, like the three.js loader's: a missing sidecar
 *  leaves the faces bare. */
async function elementEdges(fetcher: FeaFetcher, manifest: FeaManifest): Promise<{shell: Uint32Array | null; beam: Uint32Array | null}> {
    if (!manifest.mesh.edges_url || usePerfStore.getState().hideElementEdges) return {shell: null, beam: null};
    try {
        const all = await fetchMeshEdges(fetcher, manifest.mesh.edges_url);
        let beam: Uint32Array | null = null;
        if (manifest.mesh.line_edges_url) {
            try {
                const fetched = await fetchMeshEdges(fetcher, manifest.mesh.line_edges_url);
                if (fetched.length > 0) beam = fetched;
            } catch (err) {
                console.warn("[fea-streaming] failed to load line edges:", err);
            }
        }
        const shell = beam ? withoutEdges(all, beam) : all;
        return {shell: shell.length > 0 ? shell : null, beam};
    } catch (err) {
        console.warn("[fea-streaming] failed to load mesh edges:", err);
        return {shell: null, beam: null};
    }
}

/** The key a result's elements are known by as objects of the viewport, and in the Scene tree. */
export function resultModelKey(sourceName: string): string {
    return `fea-result:${sourceName}`;
}

/** The elements of the mesh, from the bake's elements sidecar: each one's range of the index
 *  list (what an element field is painted by), the same as objects of the viewport, and the
 *  hierarchy the Scene tree lists. Best-effort: without it nodal fields still draw, as one mesh. */
async function elementTable(fetcher: FeaFetcher, manifest: FeaManifest, sourceName: string): Promise<{
    drawRanges: Map<string, [number, number]>;
    objects: ResultMeshObjects;
    lineElements: Map<number, number>;
    extras: Record<string, unknown>;
} | null> {
    if (!manifest.mesh.elements_url) return null;
    try {
        const entries = await fetchMeshElements(fetcher, manifest.mesh.elements_url);
        const drawRanges = new Map<string, [number, number]>();
        const ids: string[] = new Array(entries.length);
        // As the three.js viewport's tree of a result: every element under one root.
        const hierarchy: Record<string, [string, string]> = {"fea-root": ["FEA elements", "*"]};
        const ranges: Record<string, [number, number]> = {};
        const drawing: number[] = [];
        const lineElements = new Map<number, number>();
        for (let i = 0; i < entries.length; i++) {
            const e = entries[i];
            const id = `E${e.label}`;
            ids[i] = id;
            hierarchy[id] = [id, "fea-root"];
            if (e.triCount <= 0) {
                lineElements.set(e.label, i);
                continue;
            }
            // The sidecar counts triangles; the index list has three corners for each.
            const range: [number, number] = [e.triStart * 3, e.triCount * 3];
            drawRanges.set(id, range);
            ranges[id] = range;
            drawing.push(i);
        }
        drawing.sort((x, y) => entries[x].triStart - entries[y].triStart);
        const segments = new Uint32Array(drawing.length * 2);
        drawing.forEach((entry, s) => {
            segments[s * 2] = entries[entry].triStart * 3;
            segments[s * 2 + 1] = entries[entry].triCount * 3;
        });
        return {
            drawRanges,
            objects: {model: resultModelKey(sourceName), sourceName, ids, segments, objectOf: Int32Array.from(drawing)},
            lineElements,
            extras: {id_hierarchy: hierarchy, draw_ranges_node0: ranges},
        };
    } catch (err) {
        console.warn("[fea-streaming] failed to load mesh elements:", err);
        return null;
    }
}

/** The faces of the mesh as a layer, in node numbering or element-local. */
function makeFaces(
    s: Pick<LayerSession, "results" | "mesh" | "objects">,
    local: {positions: Float32Array; indices: Uint32Array} | null,
    replaceModel: boolean,
): ResultMeshLayer {
    const {mesh} = s;
    const faces = s.results.createResultMesh(
        {
            positions: local ? local.positions : mesh.positions,
            indices: local ? local.indices : mesh.indices,
            topology: mesh.topology,
            matrix: mesh.matrix,
            // Element-local faces leave out the nodes only beams use, which are part of the model all the same.
            extent: mesh.positions,
            // An element's range of the index list is the same in either numbering.
            objects: mesh.topology === "triangles" && mesh.indices ? s.objects ?? undefined : undefined,
        },
        {replaceModel},
    );
    // The colour asked for the unpainted model, if one is.
    faces.setColor(feaUnpaintedColor());
    return faces;
}

/** Make the faces element-local, so each element can carry its own colour: once per session,
 *  by the first element field painted. The faces drawn until now are replaced. */
function ensureLocalFaces(s: LayerSession): Uint32Array {
    if (s.renderToSource) return s.renderToSource;
    const {renderToSource, indices} = elementLocalVertices(s.mesh.indices!);
    const positions = new Float32Array(renderToSource.length * 3);
    expandTriplesInto(s.basePositions, renderToSource, positions);
    // The new faces first: the elements stay objects of the viewport throughout, selected and
    // hidden as they were.
    const before = s.faces;
    s.faces = s.group.add(makeFaces(s, {positions, indices}, false));
    s.group.drop(before);
    s.group.faces = s.faces;
    s.renderToSource = renderToSource;
    s.localIndices = indices;
    s.renderDisplacement = new Float32Array(positions.length);
    s.renderColors = new Float32Array(positions.length);
    s.faces.setColorsVisible(useFeaAnimationStore.getState().resultColorsVisible);
    return renderToSource;
}

/** A step's displacement (xyz per node) onto every layer that moves with the nodes. */
function applyDisplacement(s: LayerSession, source: Float32Array): void {
    s.lastDisplacement = source;
    s.displacementWrites++;
    for (const pinned of s.pinned) if (pinned.on === "model") movePinned(pinned, source);
    s.shellEdges?.setDisplacement(source);
    s.beamEdges?.setDisplacement(source);
    if (s.renderToSource) {
        expandTriplesInto(source, s.renderToSource, s.renderDisplacement!);
        s.faces.setDisplacement(s.renderDisplacement!);
    } else {
        s.faces.setDisplacement(source);
    }
}

/** A step's colours (rgb per node) onto the faces. */
function applyNodalColors(s: LayerSession, source: Float32Array): void {
    if (s.renderToSource) {
        expandTriplesInto(source, s.renderToSource, s.renderColors!);
        s.faces.setColors(s.renderColors!);
        s.lastFaceColors = s.renderColors;
    } else {
        s.faces.setColors(source);
        s.lastFaceColors = source;
    }
}

/** The vertex counts a recorded frame is made for: the nodes, the faces as they are drawn now,
 *  and the beam sections while they are drawn. */
function frameShape(s: LayerSession): [number, number, number] {
    return [
        s.basePositions.length / 3,
        (s.renderToSource ? s.renderColors!.length : s.colors.length) / 3,
        solidsOn(s) ? s.solids!.positions.length / 3 : 0,
    ];
}

/** Keep the frame a playback paint just put on the layers, to be shown again from what is kept:
 *  the faces and the beam sections, and the result points and coloured lines while they are
 *  where the recording's first frame had them. */
function recordFrame(s: LayerSession, key: string, step: number, nFrames: number): void {
    if (!s.lastDisplacement || !s.lastFaceColors) return;
    const shape = frameShape(s);
    if (s.lastFaceColors.length !== shape[1] * 3) return;
    if (!frames) {
        frames = new LayerFrameRecorder(key, shape, nFrames, undefined, {markers: s.lastMarkers, lines: s.lastLines});
        if (frames.capacity === 0) {
            frames.dispose();
            frames = null;
            return;
        }
    }
    frames.record(step, {
        displacement: s.lastDisplacement,
        colors: s.lastFaceColors,
        solidColors: shape[2] && s.solidsPainted ? s.lastSolidColors : null,
        solidDisplacement: shape[2] ? s.solidsDisplacement : null,
        markers: s.lastMarkers,
        lines: s.lastLines,
    });
}

/** Show recorded frame `step` if this play has painted it under the same settings: the kept
 *  displacement and colours go to the layers as a paint's would, without fetching or painting
 *  the step. True when it is on screen. */
function showRecordedFrame(s: LayerSession, key: string, step: number, scale: number): boolean {
    if (!frames?.matches(key, frameShape(s))) return false;
    const frame = frames.get(step);
    if (!frame) return false;
    const colors = s.renderToSource ? s.renderColors! : s.colors;
    const solids = solidsOn(s) ? s.solidsLayer : null;
    let solidColors: Float32Array | null = null;
    if (solids && frame.solidColors) {
        solidColors = s.solidsLocal ? s.solidsLocal.colors : s.lastSolidColors;
        if (solidColors?.length !== frame.solidColors.length) return false;
    }
    applyDisplacement(s, frame.displacement);
    s.faces.setColors(colorsFromBytes(frame.colors, colors));
    s.lastFaceColors = colors;
    if (solids && solidColors) {
        solids.setColors(colorsFromBytes(frame.solidColors!, solidColors));
        s.lastSolidColors = solidColors;
    }
    if (solids && frame.solidDisplacement) moveSolids(s, frame.solidDisplacement);
    // The result points and the coloured lines the frame had, or none.
    const markers = frames.points("markers", frame);
    const lines = frames.points("lines", frame);
    const markersRemade = markers ? s.markers.show(markers) : s.markers.clear();
    const linesRemade = lines ? showLines(s, lines) : s.lines.clear();
    const remade = markersRemade || linesRemade;
    s.group.setInfluence(scale);
    // Which lines stand in for which edges follows from what is drawn.
    if (remade) applyView(s);
    return true;
}

/** Draw the coloured lines of line elements. True when their layer was made again. */
function showLines(s: LayerSession, lines: PaintedPoints): boolean {
    const made = s.lines.show(lines);
    // Beams that were no objects of the viewport may be now: what is isolated applies to them.
    if (made && lines.labels && s.objects) objectsListener?.();
    return made;
}

let objectsListener: (() => void) | null = null;

/** Call `listener` when a result shown through layers has made more of its elements objects of
 *  the viewport (beams drawn as lines, once a field colours them). One listener. */
export function onLayerObjectsAdded(listener: (() => void) | null): void {
    objectsListener = listener;
}

let dummyLabels: {ids: readonly string[]; labels: ReadonlySet<number> | null} | null = null;

/** The beams that only carry a mass to its centre of gravity, by label; null when there are none.
 *  A line between such a beam's nodes is not where the element is, so it is never drawn. */
function dummyMassLabels(): ReadonlySet<number> | null {
    const ids = useFemConceptsStore.getState().dummyMassIds;
    if (dummyLabels?.ids !== ids) dummyLabels = {ids, labels: ids.length ? elementLabels(ids) : null};
    return dummyLabels.labels;
}

/** The view switches a result has, applied to the layers as they are now. */
function applyView(s: LayerSession): void {
    const view = useFeaAnimationStore.getState();
    s.faces.setColorsVisible(view.resultColorsVisible);
    // A beam is drawn one way at a time: its section when asked for, else its coloured line,
    // which stands in for its grey edge and yields with the colours.
    const solids = solidsOn(s);
    s.group.setShown(s.solidsLayer, solids);
    s.solidsLayer?.setColorsVisible(view.resultColorsVisible && s.solidsPainted);
    // Their edges: built the first time they are wanted, and drawn with the sections.
    const solidEdges = solids && view.beamSolidEdgesVisible;
    if (solidEdges) requestSolidEdges(s);
    s.group.setShown(s.solidEdges, solidEdges);
    // What is painted over the beam sections is drawn while they are.
    for (const pinned of s.pinned) if (pinned.on === "beamSolids") s.group.setShown(pinned.layer, solids);
    const colouredLines = s.lines.drawn && view.resultColorsVisible && !solids;
    s.lines.setShown(colouredLines);
    s.markers.setShown(view.resultColorsVisible && view.resultPointMarkersVisible);
    // A mesh of line elements only has no faces: all its edges are the members themselves.
    const members = s.mesh.topology !== "triangles";
    s.group.setShown(s.shellEdges, view.elementEdgesVisible && !(members && colouredLines));
    s.group.setShown(s.beamEdges, view.elementEdgesVisible && !colouredLines);
    // The undeformed outline: the element edges where they were, never displaced.
    if (view.showUndeformed && !s.ghost && s.edgeIndices) {
        s.ghost = s.group.add(s.results.createResultMesh({
            positions: s.basePositions, indices: s.edgeIndices, topology: "lines", matrix: s.mesh.matrix,
            color: linear(FEA_UNDEFORMED_COLOR), opacity: UNDEFORMED_OPACITY,
        }));
    } else if (!view.showUndeformed && s.ghost) {
        s.group.drop(s.ghost);
        s.ghost = null;
    }
}

/** Element edges as a layer of lines over the nodes, in the edge colour the settings make of `color`. */
function edgeLines(s: Pick<LayerSession, "results" | "mesh">, indices: Uint32Array, color: number): ResultMeshLayer {
    return s.results.createResultMesh({positions: s.mesh.positions, indices, topology: "lines", matrix: s.mesh.matrix, color: feaEdgeLinear(color)});
}

/** Whether the beam sections are what draws the beams now. */
function solidsOn(s: Pick<LayerSession, "solids">): boolean {
    return !!s.solids && useFeaAnimationStore.getState().beamSolidsVisible;
}

/** What a nodal field is drawn in colour on, the surfaces its range is measured over. */
interface DrawnColoured {
    /** 1 for each node a face that is not hidden uses; null when every node is. */
    nodes: Uint8Array | null;
    /** 1 for each beam-section vertex of a beam that is not hidden, while the sections are on;
     *  null while they are off. A vertex, not its beam's end nodes: it is painted with the value
     *  between them at its own place (beamSolidVertexValue), and a section need not reach both. */
    solidVerts: Uint8Array | null;
}

function drawnColoured(s: LayerSession): DrawnColoured {
    if (s.shownNodes) return s.shownNodes;
    const {objects, hidden} = s;
    const indices = s.mesh.indices;
    let nodes = s.drawn;
    if (hidden.size && objects && indices && s.mesh.topology === "triangles") {
        nodes = new Uint8Array(s.basePositions.length / 3);
        for (let seg = 0; seg < objects.objectOf.length; seg++) {
            if (hidden.has(objects.ids[objects.objectOf[seg]])) continue;
            const start = objects.segments[seg * 2], end = start + objects.segments[seg * 2 + 1];
            for (let i = start; i < end; i++) nodes[indices[i]] = 1;
        }
    }
    let solidVerts: Uint8Array | null = null;
    const solids = solidsOn(s) ? s.solids! : null;
    if (solids?.warp) {
        solidVerts = new Uint8Array(solids.warp.n_verts);
        for (let beam = 0; beam < solids.labels.length; beam++) {
            if (hidden.size && hidden.has(`E${solids.labels[beam]}`)) continue;
            const start = solids.segments[beam * 2], end = start + solids.segments[beam * 2 + 1];
            for (let i = start; i < end; i++) solidVerts[solids.indices[i]] = 1;
        }
    }
    s.shownNodes = {nodes, solidVerts};
    return s.shownNodes;
}

/** The range of a nodal field's per-node ``scalars`` over what is drawn in colour now: the face
 *  nodes, and the values the beam sections are painted with. The three.js viewport's measure is
 *  ``shownNodalRange``; the two follow the same rule. */
function drawnNodalRange(s: LayerSession, scalars: Float32Array, nPoints: number): [number, number] | null {
    const {nodes, solidVerts} = drawnColoured(s);
    const range = new RangeAccumulator();
    for (let v = 0; v < nPoints; v++) if (!nodes || nodes[v]) range.add(scalars[v]);
    const warp = s.solids?.warp;
    if (solidVerts && warp) {
        for (let v = 0; v < solidVerts.length; v++) {
            if (solidVerts[v]) range.add(beamSolidVertexValue(scalars, warp, v, nPoints));
        }
    }
    return range.result();
}

/** Is element ``label`` drawn in colour now: by a face that is not hidden, by its beam section
 *  while those are on, or else by its coloured line. */
function elementShown(s: LayerSession): (label: number) => boolean {
    const {hidden, drawRanges} = s;
    const solids = solidsOn(s) ? s.solids!.drawRanges : null;
    if (!hidden.size && !solids) return () => true;
    return (label) => {
        const id = `E${label}`;
        if (hidden.has(id)) return false;
        // With the sections on, a beam without one is drawn by nothing coloured.
        return !solids || !!drawRanges?.has(id) || solids.has(id);
    };
}

/** The layer that draws the beam sections, made the first time they are asked for. Each beam is
 *  the same object of the viewport as its element, so it is picked, selected and hidden as one. */
function ensureSolidsLayer(s: LayerSession): ResultMeshLayer {
    if (s.solidsLayer) return s.solidsLayer;
    s.solidsLayer = s.group.add(makeSolids(s, null));
    return s.solidsLayer;
}

function makeSolids(s: LayerSession, local: {positions: Float32Array; indices: Uint32Array} | null): ResultMeshLayer {
    const solids = s.solids!;
    let objects: ResultMeshObjects | undefined;
    if (s.objects) {
        const at = new Map<string, number>();
        s.objects.ids.forEach((id, i) => at.set(id, i));
        objects = {
            ...s.objects,
            segments: solids.segments,
            objectOf: Int32Array.from(solids.labels, (label) => at.get(`E${label}`) ?? -1),
        };
    }
    const layer = s.results.createResultMesh({
        positions: local ? local.positions : solids.positions,
        indices: local ? local.indices : solids.indices,
        topology: "triangles",
        matrix: s.mesh.matrix,
        objects,
    });
    layer.setColor(feaUnpaintedColor());
    return layer;
}

/** Make the beam sections element-local, as the faces are for an element field. */
function ensureLocalSolids(s: LayerSession): NonNullable<LayerSession["solidsLocal"]> {
    if (s.solidsLocal) return s.solidsLocal;
    const {renderToSource, indices} = elementLocalVertices(s.solids!.indices);
    const positions = new Float32Array(renderToSource.length * 3);
    expandTriplesInto(s.solids!.positions, renderToSource, positions);
    const before = s.solidsLayer;
    s.solidsLayer = s.group.add(makeSolids(s, {positions, indices}));
    s.group.drop(before);
    s.solidsLocal = {renderToSource, indices, colors: new Float32Array(positions.length), displacement: new Float32Array(positions.length)};
    return s.solidsLocal;
}

/** Move the beam sections with the nodes: each vertex by its beam's two end nodes and their
 *  rotations (beamSolidWarp.ts). Without the bake's node mapping they stay where they are. */
function warpSolids(s: LayerSession, warp: {field: FeaManifestField; stepValues: Float32Array} | null): void {
    const solids = s.solids!;
    const layer = s.solidsLayer;
    if (!layer || !solids.warp) return;
    moveSolids(s, beamSolidDisplacement(solids.warp, solids.positions, warp?.field, warp?.stepValues, s.basePositions));
}

/** A displacement of the beam sections (xyz per vertex of theirs) onto them and onto what lies
 *  on them: their edges, and whatever is painted over them. */
function moveSolids(s: LayerSession, displacement: Float32Array): void {
    const layer = s.solidsLayer;
    if (!layer) return;
    s.solidsDisplacement = displacement;
    s.displacementWrites++;
    for (const pinned of s.pinned) if (pinned.on === "beamSolids") movePinned(pinned, displacement);
    s.solidEdges?.setDisplacement(displacement);
    if (s.solidsLocal) {
        expandTriplesInto(displacement, s.solidsLocal.renderToSource, s.solidsLocal.displacement);
        layer.setDisplacement(s.solidsLocal.displacement);
    } else {
        layer.setDisplacement(displacement);
    }
}

/** Have the edges of the beam sections worked out, off the main thread where a worker can be
 *  started, and drawn when they are ready: the corners of each section and the outline of each
 *  end, which is where one element ends and the next begins. Once per session. */
function requestSolidEdges(s: LayerSession): void {
    const solids = s.solids;
    if (!solids || s.solidEdgeData || s.solidEdgesPending) return;
    s.solidEdgesPending = true;
    const ranges: [number, number][] = [];
    for (let i = 0; i + 1 < solids.segments.length; i += 2) ranges.push([solids.segments[i], solids.segments[i + 1]]);
    void import("../beamSolidEdgesInWorker")
        .then(({computeBeamSolidEdgesInWorker}) => computeBeamSolidEdgesInWorker(solids.positions, solids.indices, ranges))
        .catch((err) => {
            console.warn("[fea] beam-solid edge worker unavailable; building on the main thread:", err);
            return computeBeamSolidEdges(solids.positions, solids.indices, ranges);
        })
        .then((data) => {
            s.solidEdgesPending = false;
            // Another result took its place meanwhile: nothing to draw them on.
            if (session !== s) return;
            s.solidEdgeData = data;
            drawSolidEdges(s);
        })
        .catch((err) => console.warn("[fea] beam-solid edges failed:", err));
}

/** The lines that draw the beam sections' edges, for the beams that are not hidden. */
function drawSolidEdges(s: LayerSession): void {
    const data = s.solidEdgeData, solids = s.solids;
    if (!data || !solids || data.pairs.length === 0) return;
    let pairs = data.pairs;
    // Kept whole while the hidden rest is drawn as a wireframe.
    if (s.hidden.size && !s.hiddenEdgesKept) {
        const hidden = Array.from(solids.labels, (label) => s.hidden.has(`E${label}`));
        pairs = new Uint32Array(data.pairs.length);
        // A hidden beam's edges become pairs of one vertex: nothing is drawn.
        for (let p = 0; p < data.owner.length; p++) {
            const a = data.pairs[p * 2];
            pairs[p * 2] = a;
            pairs[p * 2 + 1] = hidden[data.owner[p]] ? a : data.pairs[p * 2 + 1];
        }
    }
    const before = s.solidEdges;
    s.solidEdges = s.group.add(
        s.results.createResultMesh({positions: solids.positions, indices: pairs, topology: "lines", matrix: s.mesh.matrix, color: feaEdgeLinear(FEA_EDGE_COLOR)}),
        solidsOn(s) && useFeaAnimationStore.getState().beamSolidEdgesVisible,
    );
    s.group.drop(before);
    // In step with the shell grid.
    s.solidEdges.setOpacity(s.edgeOpacity);
    if (s.solidsDisplacement) s.solidEdges.setDisplacement(s.solidsDisplacement);
}

/** The beam sections were switched on or off: they and the coloured lines swap places, and the
 *  field is painted again, onto the sections and on a scale measured over what is drawn now. */
function toggleSolids(s: LayerSession): void {
    if (!s.solids) return;
    s.shownNodes = null;
    if (solidsOn(s)) ensureSolidsLayer(s);
    applyView(s);
    const {sessionActive, applyStep, stepIndex} = useFeaAnimationStore.getState();
    if (sessionActive && applyStep) {
        applyStep(stepIndex).catch((err) => console.warn("[fea] repaint after switching the beam sections failed", err));
    }
}

/** The beam sections of a manifest that arrived after the session opened (a running bake's later
 *  manifest): loaded and drawn as they would have been at open. The caller paints the step. */
async function addLaterBeamSolids(
    s: LayerSession,
    fetcher: FeaFetcher,
    compute?: Parameters<typeof loadBeamSolidData>[3],
): Promise<void> {
    const solids = await loadBeamSolidData(fetcher, s.manifest, s.basePositions, compute);
    // Another source opened meanwhile, or another load of this one got there first.
    if (!solids || session !== s || s.solids) return;
    s.solids = solids;
    s.shownNodes = null;
    if (solidsOn(s)) ensureSolidsLayer(s);
    applyView(s);
}

const hiddenRefresh = new WeakMap<LayerSession, ReturnType<typeof setTimeout>>();

/** Elements were hidden or shown: once per burst of changes (an isolation hides and shows many
 *  in one go), bring the session in line with what is drawn. */
function scheduleHiddenRefresh(s: LayerSession): void {
    if (hiddenRefresh.has(s)) return;
    hiddenRefresh.set(s, setTimeout(() => {
        hiddenRefresh.delete(s);
        if (session === s) refreshHidden(s);
    }, 0));
}

/** The edges of the elements with faces, for what is hidden now: an edge is drawn while an
 *  element it borders is, or all of them while the hidden rest is kept as a wireframe. */
function redrawShellEdges(s: LayerSession): void {
    if (!s.shellEdges || !s.shellEdgeIndices || !s.drawRanges || !s.mesh.indices) return;
    const {hidden} = s;
    const masked = hidden.size > 0 && !s.hiddenEdgesKept;
    // Nothing to mask now and nothing masked before: the edges on screen are the right ones.
    if (!masked && !s.shellEdgesMasked) return;
    let indices = s.shellEdgeIndices;
    if (masked) {
        s.edgeOwners ??= edgeOwners(s.drawRanges, s.mesh.indices, s.basePositions.length / 3, s.shellEdgeIndices);
        indices = new Uint32Array(s.shellEdgeIndices.length);
        // An edge all of whose elements are hidden becomes a pair of one node: nothing is drawn.
        maskHiddenEdges(s.shellEdgeIndices, s.edgeOwners, (id) => hidden.has(id), indices);
    }
    s.shellEdgesMasked = masked;
    const before = s.shellEdges;
    s.shellEdges = s.group.add(edgeLines(s, indices, FEA_EDGE_COLOR));
    s.group.drop(before);
    if (s.lastDisplacement) s.shellEdges.setDisplacement(s.lastDisplacement);
    applyView(s);
}

/** The elements of the result shown through layers as objects of the viewport: the model they
 *  belong to and their ids. Null when no result is shown this way or its elements are not objects. */
export function layerResultObjects(): {model: string; ids: readonly string[]} | null {
    return session?.objects ?? null;
}

/** Keep the edges of hidden elements on screen (the rest of an isolation, as a wireframe), or
 *  let them go with their elements. */
export function setLayerHiddenEdgesKept(kept: boolean): void {
    const s = session;
    if (!s || s.hiddenEdgesKept === kept) return;
    s.hiddenEdgesKept = kept;
    redrawShellEdges(s);
    if (s.solidEdges && s.hidden.size) drawSolidEdges(s);
}

/** Read which elements are hidden on the viewport. When that changed: an edge is drawn while an
 *  element it borders is, and a scale measured over what is drawn is measured again. */
function refreshHidden(s: LayerSession): void {
    const vp = activeViewport();
    if (!vp || !s.objects) return;
    // O(1) fast-path when nothing is hidden on the viewport and nothing was hidden before.
    if (vp.hasHidden && !vp.hasHidden() && s.hidden.size === 0) return;
    const {model, ids} = s.objects;
    let hidden: Set<string>;
    if (vp.hiddenIdsForModel) {
        const modelHidden = vp.hiddenIdsForModel(model);
        if (modelHidden.size === 0 && s.hidden.size === 0) return;
        hidden = new Set(modelHidden);
    } else {
        const visibility = vp.objectVisibility();
        if (!visibility) return;
        hidden = new Set<string>();
        for (const id of ids) if (visibility(model, id) === "hidden") hidden.add(id);
    }
    let same = hidden.size === s.hidden.size;
    if (same) for (const id of hidden) if (!s.hidden.has(id)) { same = false; break; }
    if (same) return;
    s.hidden = hidden;
    s.shownNodes = null;
    redrawShellEdges(s);
    if (s.solidEdges) drawSolidEdges(s);

    const {sessionActive, applyStep, stepIndex} = useFeaAnimationStore.getState();
    if (s.rangeFromShown && sessionActive && applyStep) {
        applyStep(stepIndex).catch((err) => console.warn("[fea] repaint after a visibility change failed", err));
    }
}

/** Place a result's mesh in the scene frame both viewports share (state/sceneFrameStore), as a model
 *  load places a model: it joins the frame on screen (the model the result was computed on), or
 *  establishes one from its own box. The offset is folded into the mesh's matrix, which every layer
 *  of the session draws and picks by, so faces, edges, beam solids and labels all move together. */
export function placeResultMesh(mesh: GlbMesh): GlbMesh {
    const m = mesh.matrix, p = mesh.positions;
    const box = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
    for (let i = 0; i + 2 < p.length; i += 3) {
        const x = p[i], y = p[i + 1], z = p[i + 2];
        const w = [m[0] * x + m[4] * y + m[8] * z + m[12], m[1] * x + m[5] * y + m[9] * z + m[13], m[2] * x + m[6] * y + m[10] * z + m[14]];
        for (let k = 0; k < 3; k++) {
            if (w[k] < box[k]) box[k] = w[k];
            if (w[k] > box[k + 3]) box[k + 3] = w[k];
        }
    }
    const known = box[0] <= box[3] ? (box as unknown as Box6) : null;
    const offset = placeInSceneFrame(known, {zIsUp: true, locked: useOptionsStore.getState().lockTranslation, reuse: true});
    // Added in double precision before the matrix is stored back as 32-bit.
    m[12] = m[12] + offset[0];
    m[13] = m[13] + offset[1];
    m[14] = m[14] + offset[2];
    return mesh;
}

async function openLayerSession(args: {
    results: ViewportResults;
    fetcher: FeaFetcher;
    sourceName: string;
    manifest: FeaManifest;
    stage: (label: string, progress: number) => void;
    throwIfAborted: () => void;
    compute?: Parameters<typeof loadBeamSolidData>[3];
}): Promise<LayerSession> {
    const {results, fetcher, sourceName, manifest, stage, throwIfAborted, compute} = args;
    stage("loading mesh", 0.05);
    throwIfAborted();
    const mesh = placeResultMesh(readGlbMesh(new Uint8Array(await fetcher(manifest.mesh.url))));
    const [edges, elements, solids] = await Promise.all([
        elementEdges(fetcher, manifest),
        elementTable(fetcher, manifest, sourceName),
        loadBeamSolidData(fetcher, manifest, mesh.positions, compute),
    ]);
    throwIfAborted();
    stage("loading mesh", 0.35);

    closeLayerSession();
    const group = new ResultGroup();
    const objects = elements?.objects ?? null;
    const faces = group.add(makeFaces({results, mesh, objects}, null, true));
    group.faces = faces;
    const lines = (indices: Uint32Array | null, color: number) =>
        indices ? group.add(edgeLines({results, mesh}, indices, color)) : null;
    const shellEdges = lines(edges.shell, FEA_EDGE_COLOR);
    const beamEdges = lines(edges.beam, FEA_BEAM_EDGE_COLOR);
    // The panels list the viewport's model: the Scene tree gets the result's elements, which are
    // the viewport's objects by the same ids. The result is listed by its file name: the hierarchy's
    // root ("FEA elements") is not the name of anything the user opened, and with no name given the
    // Scene tree, and the loaded-models list that follows it, would call the model that.
    notifyModelLoaded({
        model: resultModelKey(sourceName),
        sourceName,
        displayName: sourceName.split("/").pop() || sourceName,
        sceneExtras: "",
        extras: elements?.extras,
    });

    const nPoints = mesh.positions.length / 3;
    let drawn: Uint8Array | null = null;
    if (mesh.topology === "triangles" && mesh.indices) {
        drawn = new Uint8Array(nPoints);
        for (let i = 0; i < mesh.indices.length; i++) drawn[mesh.indices[i]] = 1;
    }

    const lineElements = elements?.lineElements ?? null;
    // An element's object index by its label, for the markers: any element can carry result points.
    let objectIndex: Map<number, number> | null = null;
    const objectOfLabel = (label: number): number | undefined => {
        if (!objects) return undefined;
        if (!objectIndex) {
            const index = new Map<number, number>();
            objects.ids.forEach((id, i) => {
                const l = Number(id.slice(1));
                if (id.startsWith("E") && Number.isInteger(l)) index.set(l, i);
            });
            objectIndex = index;
        }
        return objectIndex.get(label);
    };
    const points = (topology: "points" | "lines", sizePx: number) =>
        new PaintedPointsLayer(group, ({positions, labels}) => results.createResultMesh({
            // White under the painted colours, which a layer draws times its own colour.
            positions, indices: null, topology, matrix: mesh.matrix, sizePx, color: [1, 1, 1],
            // A line is the object its element is, and so is a result-point marker: each hides,
            // shows and isolates with its element.
            objects: topology === "lines" && labels && objects && lineElements
                ? lineObjects(objects, labels, (label) => lineElements.get(label))
                : topology === "points" && labels?.length && objects
                  ? pointObjects(objects, labels, objectOfLabel)
                  : undefined,
        }));
    const opened: LayerSession = {
        sourceName,
        manifest,
        scope: scopeUrlPart(useScopeStore.getState().current),
        results,
        mesh,
        basePositions: mesh.positions,
        drawRanges: elements?.drawRanges ?? null,
        objects,
        lineElements,
        hidden: new Set(),
        edgeIndices: edges.shell && edges.beam ? concat(edges.shell, edges.beam) : (edges.shell ?? edges.beam),
        shellEdgeIndices: edges.shell,
        edgeOwners: null,
        shellEdgesMasked: false,
        hiddenEdgesKept: false,
        drawn,
        shownNodes: null,
        lastDisplacement: null,
        lastFaceColors: null,
        lastSolidColors: null,
        lastMarkers: null,
        lastLines: null,
        displacementWrites: 0,
        solidsDisplacement: null,
        pinned: new Set(),
        rangeFromShown: false,
        group,
        faces,
        renderToSource: null,
        localIndices: null,
        shellEdges,
        beamEdges,
        markers: points("points", MARKER_SIZE_PX),
        lines: points("lines", RESULT_LINE_WIDTH_PX),
        ghost: null,
        solids,
        solidsLayer: null,
        solidsLocal: null,
        solidsPainted: false,
        solidEdgeData: null,
        solidEdgesPending: false,
        solidEdges: null,
        edgeSpacing: edges.shell ? typicalEdgeLength(mesh.positions, edges.shell) : 0,
        edgeOpacity: 1,
        displacement: new Float32Array(nPoints * 3),
        colors: new Float32Array(nPoints * 3),
        renderDisplacement: null,
        renderColors: null,
        identity: null,
        unsubscribe: () => {},
    };
    group.onDisplacement = (xyz) => applyDisplacement(opened, xyz);
    if (solidsOn(opened)) ensureSolidsLayer(opened);
    // The view switches apply to the layers as they change.
    applyView(opened);
    const offView = useFeaAnimationStore.subscribe((now, before) => {
        if (
            now.resultColorsVisible !== before.resultColorsVisible || now.elementEdgesVisible !== before.elementEdgesVisible ||
            now.resultPointMarkersVisible !== before.resultPointMarkersVisible || now.showUndeformed !== before.showUndeformed ||
            now.beamSolidEdgesVisible !== before.beamSolidEdgesVisible
        ) applyView(opened);
        if (now.beamSolidsVisible !== before.beamSolidsVisible) toggleSolids(opened);
    });
    // Elements hidden or shown on the viewport: the edges and the scale follow what is drawn.
    const offVisibility = objects ? useVisibilityStore.subscribe(() => scheduleHiddenRefresh(opened)) : () => {};
    // The colour asked for the unpainted model: on the faces and the beam sections.
    const offPlain = onFeaUnpaintedColorChange(() => {
        const color = feaUnpaintedColor();
        opened.faces.setColor(color);
        opened.solidsLayer?.setColor(color);
    });
    // The element-edge colour and brightness settings, on the edges drawn now.
    const offEdgeLook = onFeaEdgeLookChange(() => {
        opened.shellEdges?.setColor(feaEdgeLinear(FEA_EDGE_COLOR));
        opened.solidEdges?.setColor(feaEdgeLinear(FEA_EDGE_COLOR));
        opened.beamEdges?.setColor(feaEdgeLinear(FEA_BEAM_EDGE_COLOR));
    });
    // The dummy-mass beams became known (a result's sets are read after its first paint): the
    // coloured lines are worked out again without them.
    const offDummies = useFemConceptsStore.subscribe((now, before) => {
        if (now.dummyMassIds === before.dummyMassIds || !(now.dummyMassIds.length || before.dummyMassIds.length)) return;
        // No line drawn and none left out: nothing to work out again.
        if (!opened.lines.drawn && !before.dummyMassIds.length) return;
        // Frames kept with the lines as they were are of another picture.
        frames?.dispose();
        frames = null;
        const {sessionActive, applyStep, stepIndex} = useFeaAnimationStore.getState();
        if (sessionActive && applyStep) {
            applyStep(stepIndex).catch((err) => console.warn("[fea] repaint without the dummy-mass beams failed", err));
        }
    });
    // The grid fades as it is zoomed out: with the camera, and with the setting.
    const fade = () => fadeEdges(opened);
    const offFade = followActiveViewport((viewport) => {
        fade();
        return viewport.onCameraChange(fade);
    });
    const offFadeSetting = usePerfStore.subscribe((now, before) => {
        if (now.edgeFade !== before.edgeFade || now.edgeFadeFullPx !== before.edgeFadeFullPx) fade();
    });
    // A click on a beam drawn as a line, which a renderer that picks triangles does not see.
    const offLinePick = addObjectAt((viewport, x, y, surface) => lineElementAt(opened, viewport, x, y, surface));
    opened.unsubscribe = () => {
        offFade();
        offFadeSetting();
        offLinePick();
        offView();
        offVisibility();
        offPlain();
        offEdgeLook();
        offDummies();
    };
    session = opened;
    return opened;
}

const NO_POINTS = new Float32Array(0);
const ONE_POINT = new Float32Array(3), ONE_PROJECTED = new Float32Array(3);

/** Fade the shell grid, and the beam sections' edges with it, by how far apart the grid's edges
 *  are on screen where the user is looking. */
function fadeEdges(s: LayerSession): void {
    const {edgeFade, edgeFadeFullPx} = usePerfStore.getState();
    let opacity = 1;
    const viewport = activeViewport();
    if (edgeFade && s.edgeSpacing > 0 && viewport) {
        const pose = viewport.cameraPose();
        const box = viewport.modelBounds();
        if (pose && box) {
            const {height} = viewport.projectToScreen(NO_POINTS, 0, NO_POINTS);
            opacity = edgeFadeOpacity(s.edgeSpacing * pixelsPerUnitAtFocus(pose.eye, pose.target, box, pose.fovDeg, height), edgeFadeFullPx);
        }
    }
    if (opacity === s.edgeOpacity) return;
    s.edgeOpacity = opacity;
    s.shellEdges?.setOpacity(opacity);
    s.solidEdges?.setOpacity(opacity);
}

/** The line element drawn at a point of the view, when it is in front of the surface the
 *  viewport's own pick found there. */
function lineElementAt(s: LayerSession, viewport: ViewportApi, x: number, y: number, surface: ArrayLike<number> | null): ObjectRef | null {
    const lines = s.lastLines;
    const view = useFeaAnimationStore.getState();
    if (session !== s || !lines?.labels || !s.objects || !s.lines.drawn || !view.resultColorsVisible || solidsOn(s)) return null;
    const labels = lines.labels;
    const hit = lineAt(
        {
            positions: lines.positions, displacement: lines.displacement, influence: s.group.scale, matrix: s.mesh.matrix,
            skip: s.hidden.size ? (line) => s.hidden.has(`E${labels[line * 2]}`) : undefined,
        },
        (world, count, out) => viewport.projectToScreen(world, count, out), x, y,
    );
    if (!hit) return null;
    if (surface) {
        ONE_POINT[0] = surface[0], ONE_POINT[1] = surface[1], ONE_POINT[2] = surface[2];
        viewport.projectToScreen(ONE_POINT, 1, ONE_PROJECTED);
        if (!inFrontOf(hit.depth, ONE_PROJECTED[2])) return null;
    }
    const id = `E${labels[hit.line * 2]}`;
    return s.lineElements?.has(labels[hit.line * 2]) ? {model: s.objects.model, id} : null;
}

function concat(a: Uint32Array, b: Uint32Array): Uint32Array {
    const out = new Uint32Array(a.length + b.length);
    out.set(a, 0);
    out.set(b, a.length);
    return out;
}

/** Paint one step of an element field: its values per element-type bucket are fetched, each
 *  element is coloured by its own (or, averaged, each node by its elements'), and the result
 *  points and line elements the field has are drawn beside the faces. Returns the range measured
 *  over what is shown, when asked to measure it. */
async function paintElementField(args: {
    active: LayerSession;
    field: FeaManifestField;
    step: number;
    reduction: string;
    colormap: string;
    warp: {field: FeaManifestField; stepValues: Float32Array} | null;
    rangeFetcher: Parameters<typeof fetchElemFieldStep>[0];
    fetcher: FeaFetcher;
    cacheKey: string;
    rangeFromShown: boolean;
    stillCurrent: () => boolean;
}): Promise<[number, number] | null> {
    const {active, step, reduction, colormap, warp, rangeFetcher, fetcher, cacheKey, rangeFromShown} = args;
    // The buckets' element labels and node indices: inline on an older bake, else the field's
    // detail sidecar, fetched once and cached.
    const field = await withFieldDetail(args.field, fetcher, cacheKey);
    const buckets = field.per_type ?? [];
    const perTypeStepValues = await Promise.all(
        buckets.map((bucket) =>
            fetchElemFieldStep(rangeFetcher, fetcher, bucket, step, cacheKey).catch((err) => {
                throw new Error(
                    `element field ${field.name_canonical} bucket ${bucket.elem_type} step ${step}: ${err instanceof Error ? err.message : String(err)}`,
                );
            }),
        ),
    );
    if (!args.stillCurrent()) return null;
    const view = useFeaAnimationStore.getState();
    const {layer, ipReduction, contour} = view;
    const faces = active.mesh.topology === "triangles" && !!active.mesh.indices;
    if (faces && !active.drawRanges) {
        throw new Error(`${field.name_canonical} is an element field, and this result has no element ranges to paint it by`);
    }
    const autoRange = rangeFromShown
        ? shownElemFieldRange({field, perTypeStepValues, layer, ipReduction, reduction, isShown: elementShown(active)})
        : null;
    // A property is never averaged; an averaged field is painted in whatever numbering the faces
    // have, an element's own colour needs element-local faces.
    const averaged = view.nodalAverage && !isPropertyField(field);
    let renderToSource: Uint32Array;
    if (!faces || averaged) {
        renderToSource = active.renderToSource ?? (active.identity ??= Uint32Array.from({length: active.basePositions.length / 3}, (_, i) => i));
    } else {
        renderToSource = ensureLocalFaces(active);
    }
    const local = renderToSource === active.renderToSource;
    const outColors = local ? active.renderColors! : active.colors;
    const painted = paintElemField(
        {
            basePositions: active.basePositions,
            renderToSource,
            // Element-local faces are drawn in order; a mesh of lines has no element triangles.
            indices: local ? active.localIndices! : faces ? active.mesh.indices! : [],
            drawRanges: faces ? active.drawRanges! : NO_RANGES,
            colorField: field,
            perTypeStepValues,
            layer,
            ipReduction,
            reduction,
            warpField: warp?.field,
            warpStepValues: warp?.stepValues,
            colormap,
            contour,
            autoRange,
            nodalAverage: view.nodalAverage,
        },
        outColors,
    );
    applyDisplacement(active, painted.sourceDisplacement);
    if (faces) active.faces.setColors(outColors);
    active.lastFaceColors = faces ? outColors : null;
    // The beam sections carry the same field: each beam's value on its own solid. The elements
    // with faces have no range there, and the beams none on the faces.
    if (solidsOn(active)) {
        const solids = active.solids!;
        ensureSolidsLayer(active);
        const local = ensureLocalSolids(active);
        paintElemField(
            {
                basePositions: solids.positions, renderToSource: local.renderToSource, indices: local.indices,
                drawRanges: solids.drawRanges, colorField: field, perTypeStepValues, layer, ipReduction, reduction,
                colormap, contour, autoRange, lineFallback: false, resultPoints: false,
            },
            local.colors,
        );
        active.solidsLayer!.setColors(local.colors);
        active.lastSolidColors = local.colors;
        active.solidsPainted = true;
        warpSolids(active, warp);
    }
    const lines = linesWithout(painted.lines, painted.lineVertexLabels, dummyMassLabels());
    active.markers.show(painted.markers);
    showLines(active, lines);
    active.lastMarkers = painted.markers.positions.length ? painted.markers : null;
    active.lastLines = lines.positions.length ? lines : null;
    recordLayerValues(painted.values, (id) => active.hidden.has(id));
    return autoRange;
}

const NO_RANGES = new Map<string, [number, number]>();
/** One streaming-FEA load, drawn through the result layers of the viewport on screen. The same
 *  contract as the three.js loader's ``load_fea_streaming``: a call for the source already shown
 *  only repaints.
 *
 *  ``reload`` is what the step callback registered here calls for another step: the loader that
 *  chose this one, so a step change goes the way the first load did. ``fea`` is the transport's FEA
 *  capability (the selected one by default; tests pass their own). */
export async function loadFeaOnLayers(
    args: LoadFeaStreamingArgs,
    opts: {reload?: LoadFeaStreaming; fea?: FeaCapability; compute?: Parameters<typeof loadBeamSolidData>[3]} = {},
): Promise<void> {
    const fea = opts.fea ?? capabilities.fea;
    const reload = opts.reload ?? ((next: LoadFeaStreamingArgs) => loadFeaOnLayers(next, opts));
    if (!fea.supports("fetchManifest") || !fea.supports("fieldFetchers")) {
        throw new Error("This transport cannot serve streamed FEA results");
    }
    const results = activeViewport()?.results;
    if (!results) throw new Error("No 3D view to show the result in");
    const {sourceName, manifest, fieldName, stepIndex, reduction, onStage, signal, playback = false} = args;
    const playbackKey = `${sourceName}\u0000${fieldName ?? ""}\u0000${reduction ?? ""}`;
    if (!playback) playbackSyncedFor = null;
    const displacementScale = args.displacementScale ?? 1;
    const colormap = args.colormap ?? useFeaAnimationStore.getState().colormap;
    const stage = (label: string, progress: number) => onStage?.(label, progress);
    const throwIfAborted = () => {
        if (signal?.aborted) throw new DOMException("load_fea_streaming aborted", "AbortError");
    };
    if (!manifest || !Array.isArray(manifest.fields)) {
        throw new Error("load_fea_streaming: manifest is missing or has no fields array");
    }
    const field = fieldName == null ? null : manifest.fields.find((f) => f.name_canonical === fieldName) ?? null;
    // Slots: the field's stored steps, then the load combinations the bake left to compute on
    // request (caseSteps.ts).
    const nSlots = field ? slotCount(manifest, field) : 0;
    if (fieldName != null) {
        if (!field) throw new Error(`field ${fieldName} not found in manifest`);
        if (stepIndex < 0 || stepIndex >= nSlots) throw new Error(`step index ${stepIndex} out of range (0..${nSlots - 1})`);
    }

    const scope = session?.sourceName === sourceName ? session.scope : scopeUrlPart(useScopeStore.getState().current);
    const {fetcher, rangeFetcher, cacheKey} = fea.fieldFetchers(scope, sourceName);

    let active = session;
    if (!active || active.sourceName !== sourceName || active.results !== results) {
        active = await openLayerSession({results, fetcher, sourceName, manifest, stage, throwIfAborted, compute: opts.compute});
    } else if (active.manifest !== manifest) {
        // A later manifest of a running bake: the mesh is the same file. What it can add is the
        // beam sections, which the bake builds after the mesh: the manifest this session opened
        // on may not name them yet, and nothing else loads them later.
        const previous = active.manifest;
        active.manifest = manifest;
        if (!active.solids && !manifestHasBeamSolids(previous) && manifestHasBeamSolids(manifest)) {
            await addLaterBeamSolids(active, fetcher, opts.compute);
            throwIfAborted();
        }
    }
    const opened = active;
    // A newer load opened another source while this one was fetching: its picture stands.
    const stillCurrent = () => session === opened;

    stage("loading field data", 0.55);
    throwIfAborted();

    // What is painted. A stored slot reads the field's own blobs at its index. A combination is
    // made first (cached, or computed on request), and then the whole manifest is read through
    // the combination's view, so the colour field and the warp source are the same case.
    let paintManifest = manifest;
    let paintField = field;
    let paintStep = stepIndex;
    let isCase = false;
    if (field) {
        const ref = slotRef(manifest, field, stepIndex);
        if (isCaseRef(ref)) {
            stage("materialising load combination", 0.6);
            const resolution = await resolveCase(manifest, {scope, sourceKey: sourceName}, ref.case, {field: field.name_canonical, signal});
            throwIfAborted();
            paintManifest = caseManifestView(manifest, resolution.overlay, resolution.relPrefix);
            paintField = paintManifest.fields.find((f) => f.name_canonical === field.name_canonical) ?? null;
            if (!paintField || paintField === field) throw new Error(`load combination ${ref.case} has no ${field.name_canonical} field`);
            paintStep = 0;
            isCase = true;
        } else {
            paintStep = ref.stored;
        }
    }
    // The range the scale is measured over: the painted field's own, or every combination's when
    // the user asked for that and the server offers one.
    const lazy = hasLazyCases(manifest);
    let envelopeAvailable = false;
    if (paintField && lazy && useFeaAnimationStore.getState().envelopeMode && !isPropertyField(paintField)) {
        const envelope = await resolveEnvelope(manifest, {scope, sourceKey: sourceName}, paintField.name_canonical);
        if (envelope) {
            paintField = {...paintField, scalar_range: {...paintField.scalar_range, ...envelope.scalar_range}};
            envelopeAvailable = true;
        }
    }

    let shownRange: [number, number] | null = null;
    if (field && paintField) {
        const reductionStr = reduction ?? "magnitude";
        const view = useFeaAnimationStore.getState();
        const contour = view.contour;
        // Otherwise the scale describes the picture: this step's values on what is drawn.
        // Playback holds it over every frame instead (the field's own range), so colours mean the
        // same from frame to frame; a scale pinned at both ends and a property's own range are
        // not measured.
        const rangeFromShown =
            !playback && !envelopeAvailable && !isPropertyField(paintField) && !(contour.min !== null && contour.max !== null);
        const warpSource = resolveWarpSource(rangeFetcher, fetcher, cacheKey, paintManifest, paintField, paintStep, view.warpEnabled);
        if (paintField.per_type && paintField.per_type.length > 0) {
            const warp = await warpSource;
            throwIfAborted();
            if (!stillCurrent()) return;
            shownRange = await paintElementField({
                active, field: paintField, step: paintStep, reduction: reductionStr, colormap, warp,
                rangeFetcher, fetcher, cacheKey, rangeFromShown, stillCurrent,
            });
            if (!stillCurrent()) return;
        } else {
            const nPoints = active.basePositions.length / 3;
            const [colorStepValues, warp] = await Promise.all([
                fetchFieldStep(rangeFetcher, fetcher, paintField, paintStep, cacheKey),
                warpSource,
            ]);
            throwIfAborted();
            if (!stillCurrent()) return;
            if (rangeFromShown) {
                const scalars = nodalScalars(paintField, colorStepValues, reductionStr, nPoints);
                shownRange = drawnNodalRange(active, scalars, nPoints);
            }
            paintNodalField(
                {
                    nPoints, colorField: paintField, colorStepValues, reduction: reductionStr,
                    warpField: warp?.field, warpStepValues: warp?.stepValues, colormap, contour, autoRange: shownRange,
                },
                active.displacement,
                active.colors,
            );
            applyDisplacement(active, active.displacement);
            applyNodalColors(active, active.colors);
            if (solidsOn(active)) {
                // A beam section is not made of nodes, but each of its vertices sits between its
                // beam's two: the field is carried onto it the way the displacement is.
                const solids = active.solids!;
                const layer = ensureSolidsLayer(active);
                const colors = solids.warp
                    ? beamSolidNodalColors(paintField, colorStepValues, reductionStr, solids.warp, colormap, nPoints, contour, shownRange)
                    : null;
                if (colors) {
                    if (active.solidsLocal) {
                        expandTriplesInto(colors, active.solidsLocal.renderToSource, active.solidsLocal.colors);
                        layer.setColors(active.solidsLocal.colors);
                        active.lastSolidColors = active.solidsLocal.colors;
                    } else {
                        layer.setColors(colors);
                        active.lastSolidColors = colors;
                    }
                }
                active.solidsPainted = colors !== null;
                warpSolids(active, warp);
            }
            // A nodal field has no result points and paints no line element.
            active.markers.clear();
            active.lines.clear();
            active.lastMarkers = active.lastLines = null;
            recordLayerValues(null);
        }
        active.rangeFromShown = rangeFromShown;
        active.group.setInfluence(displacementScale);
        // Which lines stand in for which edges follows from what was just painted.
        applyView(active);
        // What is on screen is this paint. A recording made under other settings is dropped; a
        // playback paint is kept, so the next pass through the history shows it without painting.
        const recKey = framesKey(sourceName, fieldName ?? null, reduction ?? null);
        if (frames && !frames.matches(recKey, frameShape(active))) {
            frames.dispose();
            frames = null;
        }
        if (playback && !isCase) recordFrame(active, recKey, stepIndex, nSlots);
    }

    stage("rendering", 0.9);
    throwIfAborted();
    if (playback && playbackSyncedFor === playbackKey) {
        stage("ready", 1.0);
        return;
    }

    const basePositions = active.basePositions;
    syncResultStores({
        layer: active.group,
        mesh: null,
        modelSize: () => positionsDiagonal(basePositions),
        sourceName,
        manifest,
        field,
        fieldName,
        reduction,
        colormap,
        stepIndex,
        sliderFactor: args.sliderFactor,
        rangeField: paintField,
        nSlots: field ? nSlots : undefined,
        legendScope: legendScopeFor({
            hasCombinations: lazy,
            isCase,
            envelopeMode: useFeaAnimationStore.getState().envelopeMode,
            envelopeAvailable,
            fromShown: shownRange !== null,
        }),
        autoRange: shownRange,
    });

    if (field) {
        const store = useFeaAnimationStore.getState();
        // Playing reads the next frames while this one paints, and a time history can be loaded
        // whole ahead of playing it: both fill the step cache the paint reads from.
        const readAhead = (step: number) =>
            prefetchFieldSteps({
                manifest, field, steps: upcomingSteps(step, nSlots),
                warpEnabled: useFeaAnimationStore.getState().warpEnabled, fetcher, rangeFetcher, cacheKey,
            });
        const preloadKey = `${scope}\u0000${sourceName}\u0000${field.name_canonical}`;
        if (preload && preload.key !== preloadKey) {
            // Another field or source: stop loading the old one's frames.
            preload.abort.abort();
            preload = null;
            store.setFramePreload(null);
        }
        store.setStartFramePreload(
            isTimeHistory(field, manifest) && nSlots > 1
                ? () => {
                    if (preload?.key === preloadKey) return;
                    const abort = new AbortController();
                    preload = {key: preloadKey, abort};
                    const now = useFeaAnimationStore.getState();
                    void preloadFrames({
                        manifest, field, warpEnabled: now.warpEnabled, fetcher, rangeFetcher, cacheKey, nFrames: nSlots,
                        startStep: now.stepIndex, budgetBytes: FEA_STEP_CACHE.budgetBytes, signal: abort.signal,
                        onProgress: (p) => {
                            if (!abort.signal.aborted) useFeaAnimationStore.getState().setFramePreload(p);
                        },
                    }).finally(() => {
                        if (preload?.abort === abort) preload = null;
                    });
                }
                : null,
        );
        store.setApplyStep((newStepIndex: number, stepOpts?: ApplyStepOptions) =>
            requestStep(newStepIndex, async (step) => {
                // Read at call time: the slider and the warp scale the user has set now.
                const {factor, scaleFactor} = useFeaAnimationStore.getState();
                // Walking the list in order (play, stepping one by one): start on the next
                // combination while this one loads. A jump starts nothing nobody asked for.
                const sequential = lastAppliedSlot !== null && step === lastAppliedSlot + 1;
                lastAppliedSlot = step;
                if (sequential) {
                    const next = nextCaseToPrefetch(mergeCaseSteps(manifest, field), step);
                    if (next !== null) prefetchCase(manifest, {scope, sourceKey: sourceName}, next);
                }
                if (stepOpts?.playback) readAhead(step);
                // A frame this play already painted once: show the recording.
                if (
                    stepOpts?.playback && session === opened &&
                    showRecordedFrame(opened, framesKey(sourceName, fieldName ?? null, reduction ?? null), step, factor * scaleFactor)
                ) return;
                await reload({
                    sourceName,
                    manifest,
                    fieldName,
                    stepIndex: step,
                    reduction,
                    displacementScale: factor * scaleFactor,
                    playback: stepOpts?.playback,
                });
            }),
        );
    }
    if (playback) playbackSyncedFor = playbackKey;
    stage("ready", 1.0);
}
