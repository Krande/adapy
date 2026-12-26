// state/utils/setupPointerHandler.ts
import * as THREE from "three";
import {handleClickEmptySpace} from "@/utils/mesh_select/handleClickEmptySpace";
import {handleClickMesh} from "@/utils/mesh_select/handleClickMesh";
import {handleClickPoints} from "@/utils/mesh_select/handleClickPoints";
import {isAdditiveClick} from "@/utils/mesh_select/additiveClick";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
// handleClickMesh signature change accommodates a prefilledRangeId
// from the GPU mesh picker; the raycast fallback still passes only
// the intersection.
import {useOptionsStore} from "@/state/optionsStore";
import {clashPickAt} from "@/utils/scene/clashOverlayPicks";
import {focusJoint} from "@/utils/scene/clashJointFocus";
import {onEmptySpaceClick} from "@/utils/scene/jointViewExit";
import {useClashContactPickStore} from "@/state/clashContactPickStore";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {pickResultLineSegment} from "@/utils/scene/fea/resultLineSegments";
import {OrbitControls} from "three/examples/jsm/controls/OrbitControls";
import CameraControls from "camera-controls";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {useTreeViewStore} from "@/state/treeViewStore";
import {useSceneMenuStore} from "@/state/sceneMenuStore";
import {selectedLeafNodes} from "@/utils/tree_view/treeNavigation";
import {useFemConceptsStore} from "@/state/femConceptsStore";
import {useObjectInfoStore} from "@/state/objectInfoStore";
import {conceptAt, depthOf, selectClickedConcept} from "@/utils/fem/conceptPicking";
import {activeViewport} from "@/viewport/api/viewportApi";
import {pickSelectionBox} from "@/components/viewer/BBoxSelectionController";
import {useBBoxSelectionStore} from "@/state/bboxSelectionStore";
import type {FemConceptRef} from "@/utils/fem/femSelection";
import {selectInScreenRect} from "@/utils/bboxSelection/applyBoxSelection";
import {drawMarquee, marqueeElement} from "@/utils/bboxSelection/marquee";
import {ndcRect, screenBoxMode} from "@/utils/bboxSelection/screenBox";
import {pickMeshAt, pickPointAt} from "@/viewport/picking";
import {pickMeshThroughTransparency} from "@/viewport/pickThroughTransparency";
import {offerSceneClick, sceneClicksHeld} from "@/viewport/api/sceneClicks";
import {builderLayerEditing, pressClaimed, selectCellsInScreenRect} from "@/components/viewer/cellbuilder/cellBoxSelect";
import {useCameraControlsStore} from "@/state/cameraControlsStore";
import {mouseButtonOf, selectsByDrag} from "@/utils/camera/cameraMapping";

// A second click/tap inside this window + radius counts as a double.
// 350ms matches the OS-level double-tap threshold on iOS / Android and
// is well within typical mouse double-click intervals; the 24px radius
// is generous on touch (finger taps are imprecise) and inert for mouse
// (real mouse double-clicks land within a few pixels).
const DOUBLE_TAP_MS = 350;
const DOUBLE_TAP_PX = 24;

export function setupPointerHandler(
    container: HTMLDivElement,
    camera: THREE.PerspectiveCamera,
    scene: THREE.Scene,
    renderer: THREE.WebGLRenderer,
    controls?: CameraControls | OrbitControls,
) {
    let pointerDownPos: { x: number; y: number } | null = null;
    const clickThreshold = 5;

    let lastTapTime = 0;
    let lastTapPos: { x: number; y: number } | null = null;

    // One signal detaches every listener below: the container outlives a
    // canvas re-mount, and a listener left behind would pick with the old
    // camera on every click, next to the new one.
    const listeners = new AbortController();
    const {signal} = listeners;

    // A DRAG THE MAPPING CALLS "select" (Shift + left by default, any left drag in the GeniE controls)
    // draws a selection rectangle (`screenBox`): rightwards a window, leftwards a crossing. Held with
    // Shift or Ctrl it adds to the selection, else it replaces it. The camera controls are told the
    // drag is not theirs (bindCameraMapping), and the rectangle starts as the press bubbles up from the
    // input surface: whatever takes a press there first -- a selection box's handle, a cell builder
    // gizmo, a builder face drag -- stops it, and no rectangle is drawn behind it. A press that does not
    // move is a click, handled as any other (a builder cell, or the click handler below).
    // While the cell builder edits its cells the rectangle selects cells (`cellBoxSelect`); a
    // procedural model merely open behind the mode (its layer hidden) does not take the gesture
    // from the model on screen.
    let marquee: {start: {x: number; y: number}; el: HTMLDivElement | null; cells: THREE.Object3D | null; add: boolean} | null = null;
    let swallowClick = false;
    const endMarquee = () => {
        marquee?.el?.remove();
        marquee = null;
        window.removeEventListener("pointermove", onMarqueeMove);
        window.removeEventListener("pointerup", onMarqueeUp);
    };
    const onMarqueeMove = (e: PointerEvent) => {
        if (!marquee) return;
        const {start} = marquee;
        if (!marquee.el && Math.hypot(e.clientX - start.x, e.clientY - start.y) <= clickThreshold) return;
        marquee.el ??= marqueeElement(container);
        drawMarquee(marquee.el, container, start, {x: e.clientX, y: e.clientY});
    };
    const onMarqueeUp = (e: PointerEvent) => {
        if (!marquee) return;
        const {start, el, cells, add} = marquee;
        endMarquee();
        if (!el) return; // never moved: the click that follows selects, as any click does
        swallowClick = true;
        const rect = ndcRect(start, {x: e.clientX, y: e.clientY}, renderer.domElement.getBoundingClientRect());
        const mode = screenBoxMode(start.x, e.clientX);
        if (cells) selectCellsInScreenRect(cells, camera, rect, mode, add);
        else selectInScreenRect(rect, mode, add);
    };
    signal.addEventListener("abort", endMarquee);

    // Every press, whoever then takes it: where a click started.
    container.addEventListener("pointerdown", (e) => {
        pointerDownPos = {x: e.clientX, y: e.clientY};
        swallowClick = false;
    }, {signal, capture: true});
    container.addEventListener("pointerdown", (e) => {
        const button = e.pointerType === "mouse" || e.pointerType === "" ? mouseButtonOf(e.button) : null;
        if (!button || !selectsByDrag(useCameraControlsStore.getState().mapping, button, e)) return;
        if (pressClaimed(e)) return; // a builder gizmo's handle: the gizmo's drag
        // A tool holding the clicks (the Measure tab) changes no selection, a dragged box's neither.
        if (sceneClicksHeld()) return;
        endMarquee();
        const add = e.shiftKey || e.ctrlKey || e.metaKey;
        marquee = {start: {x: e.clientX, y: e.clientY}, el: null, cells: builderLayerEditing(scene), add};
        window.addEventListener("pointermove", onMarqueeMove);
        window.addEventListener("pointerup", onMarqueeUp);
    }, {signal});

    container.addEventListener("click", async (e: MouseEvent) => {
        if (swallowClick) {
            swallowClick = false;
            return;
        }
        if (!pointerDownPos) return;
        const dx = e.clientX - pointerDownPos.x;
        const dy = e.clientY - pointerDownPos.y;
        if (dx * dx + dy * dy > clickThreshold * clickThreshold) return;

        // Double-click / double-tap → set the camera's rotation pivot
        // to the world point under the cursor. Same gesture for mouse
        // and touch: the first click already set selection state; the
        // second one is dedicated to repositioning the orbit center.
        //
        // We check timing against the previous tap here rather than
        // relying on the browser's `dblclick` event, which fires
        // inconsistently on mobile browsers (Safari iOS in particular)
        // and would arrive AFTER the second `click` had already
        // re-toggled selection on desktop.
        // When the click happened, not when it is handled: a busy page handles the second click late,
        // and the two would no longer count as one gesture.
        const now = e.timeStamp;
        if (
            controls &&
            lastTapPos &&
            now - lastTapTime <= DOUBLE_TAP_MS &&
            Math.hypot(e.clientX - lastTapPos.x, e.clientY - lastTapPos.y) <= DOUBLE_TAP_PX
        ) {
            // Reset so a third quick tap doesn't immediately pair with
            // the second and chain double-taps.
            lastTapTime = 0;
            lastTapPos = null;
            const point = await pickWorldPoint(e, camera, scene, renderer);
            if (point) {
                applyOrbitPoint(controls, point);
                // Skip normal selection on the double-tap — the first
                // tap already set the selection state; the second is
                // dedicated to camera repositioning.
                return;
            }
            // No surface under the second tap → fall through to normal
            // selection logic. Avoids "double-tap on empty space did
            // nothing" surprise.
        }
        lastTapTime = now;
        lastTapPos = {x: e.clientX, y: e.clientY};
        // A core tool holding the scene's clicks (the Measure tab) has them first, wherever they land:
        // such a click picks and selects nothing. In the view's CSS pixels, as `projectToScreen` counts.
        if (sceneClicksHeld()) {
            const view = renderer.domElement.getBoundingClientRect();
            if (offerSceneClick({x: e.clientX - view.left, y: e.clientY - view.top, additive: isAdditiveClick(e)})) return;
        }
        await pickAndSelect(e);
    }, {signal});

    // RIGHT-CLICK: the Scene's menu for what is under the cursor -- the same menu its tree row has.
    // A right DRAG pans the camera, so only a click that stayed put opens it. An object already in
    // the selection keeps the selection (as in the tree); anything else is selected first, by the
    // same picking a left click does. Nothing under the cursor: no menu, and the selection stays.
    container.addEventListener("contextmenu", async (e: MouseEvent) => {
        // A right-click on a cell or a port is the cell builder's menu: its handler, on the input
        // surface below, stops the event. Anything else is the scene's, also while a procedural
        // model is open behind the mode.
        e.preventDefault();
        if (pointerDownPos) {
            const dx = e.clientX - pointerDownPos.x;
            const dy = e.clientY - pointerDownPos.y;
            if (dx * dx + dy * dy > clickThreshold * clickThreshold) return;
        }
        // A selection box in front of the geometry has its own menu.
        const boxId = await pickSelectionBox(e.clientX, e.clientY);
        if (boxId) {
            useBBoxSelectionStore.getState().openMenu({boxId, x: e.clientX, y: e.clientY});
            return;
        }
        let pick: Awaited<ReturnType<typeof pickMeshAt>> = null;
        try {
            pick = await pickMeshAt(e.clientX, e.clientY);
        } catch {
            pick = null;
        }
        if (!pick) return;
        const key = pick.mesh.unique_key;
        const selected = useSelectedObjectStore.getState().selectedObjects.get(pick.mesh)?.has(pick.rangeId) ?? false;
        if (!selected) await pickAndSelect(e);
        const tv = useTreeViewStore.getState();
        const row = tv.findNodeByRangeId(key, pick.rangeId);
        if (!row) return;
        const rows = selectedLeafNodes();
        const api = tv.tree && typeof tv.tree.get === "function" ? tv.tree.get(row.id) : null;
        useSceneMenuStore.getState().open({row, rows: rows.length ? rows : [row], node: api ?? undefined, x: e.clientX, y: e.clientY, owner: e.target instanceof HTMLElement ? e.target : undefined});
    }, {signal});

    /** What a left click selects at the cursor: a joint marker, a point, a beam line or a mesh, or
     *  nothing (empty space clears the selection). Shared with the right-click menu. */
    async function pickAndSelect(e: MouseEvent): Promise<void> {
        // 0) A clash-check joint marker, if one is under the cursor. Asked FIRST because the
        //    markers are annotations drawn ON the geometry they describe: resolved after the mesh
        //    pickers, a sphere sitting on a beam would never be clickable. One object and a few
        //    hundred instances, so the cost of asking on every click is nil.
        //    A contact patch of the contacts overlay (`clashContactOverlay`) counts the same: it
        //    names one contact, and clicking it focuses that contact like its marker would. Both are
        //    drawn through the viewport's layers and matched on the screen (`clashOverlayPicks`).
        const clashView = activeViewport();
        const clashRect = renderer.domElement.getBoundingClientRect();
        const jointId = clashView ? clashPickAt(clashView, e.clientX - clashRect.left, e.clientY - clashRect.top) : null;
        if (jointId) {
            // Selected like any clicked object: no panel is opened or switched (see `fromView`).
            await focusJoint(jointId, {fromView: true});
            return;
        }
        // Anything else clicked is what the Selected Object panel describes now, not the contact.
        useClashContactPickStore.getState().clear();

        // 0b) A FEM concept glyph (mass, support, load arrow, constraint node, equipment box). The
        //     point glyphs are drawn over the structure, so -- like the joint markers -- they are
        //     asked before the geometry. An equipment box is a volume the structure is often
        //     inside or behind: it wins only when it is nearer than the surface under the cursor,
        //     or a deck could never be clicked through the box standing on it.
        const additive = isAdditiveClick(e) || useSelectedObjectStore.getState().additiveMode;
        const viewport = activeViewport();
        const view = renderer.domElement.getBoundingClientRect();
        const femPick = viewport ? conceptAt(viewport, e.clientX - view.left, e.clientY - view.top) : null;
        if (viewport && femPick && (!femPick.solid || (await femBoxInFront(e, femPick.depth, camera, renderer)))) {
            selectClickedConcept(femPick.ref, additive, () => handleClickEmptySpace(e));
            return;
        }
        // Anything else clicked replaces the FEM selection, as it replaces any other.
        if (!additive) useFemConceptsStore.getState().clearConceptSelection();

        // 1) Try GPU point picking first so points in front of meshes are prioritized
        if (useOptionsStore.getState().useGpuPointPicking) {
            try {
                const pick = await pickPointAt(e.clientX, e.clientY);
                if (pick) {
                    const fakeIntersection: THREE.Intersection = {
                        object: pick.object,
                        index: pick.index,
                        point: pick.worldPosition.clone(),
                        distance: 0,
                    } as THREE.Intersection;
                    await handleClickPoints(fakeIntersection, e);
                    return;
                }
                // if pick is null => miss; continue to raycast
            } catch (err) {
                console.warn("GPU picking threw an error; falling back to raycast:", err);
            }
        }

        // 1a) The beam under the cursor, if any.
        //
        // Line elements have no triangles, so they are invisible to both the GPU
        // picker and the mesh raycast: with section solids off a beam was drawn
        // and could not be clicked. Resolved against the DRAWN line, and only
        // preferred over the mesh hit when it is actually in front — a stiffener
        // grid on a deck plate would otherwise swallow every click meant for the
        // plate behind it.
        const beamPick = pickFeaBeam(e, camera, renderer);

        // 1b) GPU mesh picking — O(1) regardless of triangle count and
        //     morph-aware for free. Replaces the linear CPU raycast over
        //     every triangle in the scene. On a 3M-tri mobile FEA model
        //     this drops selection latency from ~800ms to ~3ms. Falls
        //     through to the raycast block on miss so plain (non
        //     CustomBatchedMesh) meshes + empty-space clicks still work
        //     via the legacy path.
        try {
            // Resolves through a Transparent-view plate/solid to whatever is behind it,
            // keeping the plate itself only when nothing is (see pickThroughTransparency.ts).
            // A no-op identical to plain pickMeshAt while Transparent view is off anywhere in
            // the scene (isRangeTransparentView is false for every range then).
            const meshPick = await pickMeshThroughTransparency(e.clientX, e.clientY);
            if (meshPick) {
                if (meshPick.faceId !== undefined) {
                    // GPU FACE picking (gpuFacePicking): the pixel decoded straight to the source
                    // face, so we skip the whole-mesh CPU raycast — this is the whole point, it stays
                    // instant on merged-by-colour meshes with millions of triangles where the raycast
                    // lags (and above MAX_REFINE_TRIS returns no faceIndex at all). The exact click
                    // point still comes from a raycast, but against ONLY the clicked face's triangles
                    // (tens, not millions); on a morphed mesh that returns null and we keep the face's
                    // representative vertex (which computeWorldPosition morphs).
                    const exact =
                        raycastPointOnFace(
                            e, camera, renderer, meshPick.mesh, meshPick.faceStart ?? 0, meshPick.faceLen ?? 0,
                        );
                    const surface = exact ?? meshPick.worldPosition.clone();
                    if (beamPick && beamInFront(beamPick, surface, camera)) {
                        await handleClickMesh(
                            {object: meshPick.mesh, point: beamPick.point, distance: 0} as THREE.Intersection,
                            e,
                            beamPick.rangeId,
                        );
                        return;
                    }
                    const fakeIntersection: THREE.Intersection = {
                        object: meshPick.mesh,
                        point: surface,
                        faceIndex: undefined,
                        distance: 0,
                    } as THREE.Intersection;
                    await handleClickMesh(fakeIntersection, e, meshPick.rangeId, {
                        faceId: meshPick.faceId,
                        seq: meshPick.seq ?? 0,
                        start: meshPick.faceStart ?? 0,
                        length: meshPick.faceLen ?? 0,
                    });
                    return;
                }
                // Per-solid pick (face picking off, or a GLB without face_ranges): the GPU picker
                // gives the object + a representative vertex, NOT the exact clicked point. Refine it
                // with a raycast against just the picked mesh; that also yields the triangle index the
                // raycast face-picking path needs. Falls back to the vertex above MAX_REFINE_TRIS.
                //
                // A draw range the pick already named (every FEA element, solid beams included) is
                // ray-tested on its own triangles. Raycasting the whole mesh instead -- a JS loop over
                // every triangle, morph applied per vertex -- is what hung the viewer on a click on a
                // beam solid: the beam-solid mesh is an extruded outline per beam, millions of
                // triangles on a platform deck, where its shells are two per element.
                const range =
                    meshPick.mesh instanceof CustomBatchedMesh && meshPick.rangeId
                        ? meshPick.mesh.drawRanges.get(meshPick.rangeId)
                        : undefined;
                const refined = range
                    ? raycastRangeOnMesh(e, camera, renderer, meshPick.mesh as THREE.Mesh, range[0], range[1])
                    : raycastPointOnMesh(e, camera, renderer, meshPick.mesh);
                const surface = refined?.point ?? meshPick.worldPosition.clone();
                if (beamPick && beamInFront(beamPick, surface, camera)) {
                    await handleClickMesh(
                        {object: meshPick.mesh, point: beamPick.point, distance: 0} as THREE.Intersection,
                        e,
                        beamPick.rangeId,
                    );
                    return;
                }
                const fakeIntersection: THREE.Intersection = {
                    object: meshPick.mesh,
                    point: surface,
                    faceIndex: refined?.faceIndex,
                    distance: 0,
                } as THREE.Intersection;
                await handleClickMesh(fakeIntersection, e, meshPick.rangeId);
                return;
            }
        } catch (err) {
            console.warn("GPU mesh picking threw; falling back to raycast:", err);
        }

        // 2) Raycast scene as fallback to detect meshes and points
        const rect = renderer.domElement.getBoundingClientRect();
        const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
        const ny = -((e.clientY - rect.top) / rect.height) * 2 + 1;
        const pointer = new THREE.Vector2(nx, ny);
        const ray = new THREE.Raycaster();

        // Set point picking tolerance (world units) for CPU points fallback
        ray.params.Points = { ...ray.params.Points, threshold: 0.02 };
        ray.layers.set(0);
        ray.layers.disable(1);
        ray.setFromCamera(pointer, camera);

        const hits = ray.intersectObjects(scene.children, true);

        // Separate nearest mesh vs nearest points from raycast results
        let nearestMesh: THREE.Intersection | null = null;
        let nearestPoints: THREE.Intersection | null = null;
        // The nearest hit that is a Transparent-view range (CustomBatchedMesh.setTransparentView),
        // kept only as a fallback -- raycaster.intersectObjects already returns hits distance-sorted,
        // so skipping it here and continuing the loop is exactly "look for what is behind it".
        let nearestTransparentMesh: THREE.Intersection | null = null;
        for (const h of hits) {
            if ((h.object as any).isPoints) {
                if (!nearestPoints) nearestPoints = h;
                continue;
            }
            if (
                h.object instanceof CustomBatchedMesh &&
                h.faceIndex != null &&
                h.object.isFaceIndexTransparent(h.faceIndex)
            ) {
                if (!nearestTransparentMesh) nearestTransparentMesh = h;
                continue; // keep looking for something solid behind it
            }
            nearestMesh = h;
            break; // meshes are opaque/solid; take the first
        }
        // Nothing solid was behind it: the transparent plate/solid itself stays pickable.
        if (!nearestMesh) nearestMesh = nearestTransparentMesh;

        if (beamPick && (!nearestMesh || beamPick.distance <= nearestMesh.distance)) {
            const feaMesh = useFeaAnimationStore.getState().mesh;
            if (feaMesh) {
                await handleClickMesh(
                    {object: feaMesh, point: beamPick.point, distance: 0} as THREE.Intersection,
                    e,
                    beamPick.rangeId,
                );
                return;
            }
        }

        if (nearestMesh) {
            // Only imported geometry (CustomBatchedMesh) is selectable. If the first opaque
            // hit is anything else — a section-plane cap, a helper, a non-shape mesh — treat
            // the click as a deselect, not a no-op: clicking off a shape clears the selection.
            if (nearestMesh.object instanceof CustomBatchedMesh) {
                await handleClickMesh(nearestMesh, e);
            } else {
                clickedEmptySpace(e);
            }
            return;
        }

        // 3) If raycast had a points hit, use it; else treat as empty space
        if (nearestPoints) {
            await handleClickPoints(nearestPoints, e);
        } else {
            clickedEmptySpace(e);
        }
    }

    /** A click that hit no object: the selection is cleared, and a left click also leaves a joint's
     *  faded connection view (`jointViewExit`; a drag never gets here, see the click handler). */
    function clickedEmptySpace(e: MouseEvent): void {
        handleClickEmptySpace(e);
        if (e.button === 0) onEmptySpaceClick();
    }

    return () => listeners.abort();
}

/** Select a picked FEM concept and show it in the Selected Object Info panel. A plain click
 *  replaces the whole selection, geometry included; an additive one toggles the concept in. */
/** Is the equipment box hit at the depth `boxDepth` in front of the geometry under the cursor? */
async function femBoxInFront(
    e: MouseEvent,
    boxDepth: number,
    camera: THREE.PerspectiveCamera,
    renderer: THREE.WebGLRenderer,
): Promise<boolean> {
    let pick: Awaited<ReturnType<typeof pickMeshAt>> = null;
    try {
        pick = await pickMeshAt(e.clientX, e.clientY);
    } catch {
        pick = null;
    }
    if (!pick) return true;
    const surface = raycastPointOnMesh(e, camera, renderer, pick.mesh)?.point ?? pick.worldPosition;
    const viewport = activeViewport();
    return !viewport || boxDepth <= depthOf(viewport, [surface.x, surface.y, surface.z]);
}

/**
 * The FEA beam line under the cursor, or null.
 *
 * Its own raycaster, because the scene-wide one deliberately excludes layer 1 —
 * where the coloured beam lines live so they are drawn and never picked by
 * accident. Asking the line object directly keeps that arrangement and still
 * makes a deliberate click on a beam work.
 *
 * ``Line2.threshold`` widens the target in the same screen-space pixels the line
 * is drawn in: four either side of a three-pixel line is a comfortable target
 * without becoming a trap for clicks aimed at what is behind it.
 */
function pickFeaBeam(
    e: MouseEvent,
    camera: THREE.PerspectiveCamera,
    renderer: THREE.WebGLRenderer,
): {rangeId: string; point: THREE.Vector3; distance: number} | null {
    const mesh = useFeaAnimationStore.getState().mesh;
    if (!mesh) return null;
    const rect = renderer.domElement.getBoundingClientRect();
    const pointer = new THREE.Vector2(
        ((e.clientX - rect.left) / rect.width) * 2 - 1,
        -((e.clientY - rect.top) / rect.height) * 2 + 1,
    );
    const ray = new THREE.Raycaster();
    ray.params.Line2 = {threshold: 4};
    ray.setFromCamera(pointer, camera);
    // LineSegments2 reads the camera off the raycaster for its screen-space path.
    ray.camera = camera;
    try {
        return pickResultLineSegment(mesh, ray);
    } catch (err) {
        console.warn("FEA beam picking threw; ignoring the beam:", err);
        return null;
    }
}

/**
 * Is the beam in front of the surface the mesh picker found?
 *
 * "In front" with a small tolerance, because a stiffener modelled on a plate sits
 * exactly ON it and floating-point depth would otherwise pick the winner. The
 * tolerance is relative to the distance from the camera, so it holds at any zoom.
 */
function beamInFront(
    beam: {distance: number},
    surface: THREE.Vector3,
    camera: THREE.PerspectiveCamera,
): boolean {
    const surfaceDistance = camera.position.distanceTo(surface);
    return beam.distance <= surfaceDistance * 1.002;
}

/** World-space surface point under the cursor, for the double-tap
 *  "set rotation pivot" gesture. Returns null on a clean miss.
 *
 *  GPU mesh pick first: depth-buffer accurate and the same picker the
 *  selection path trusts. The CPU raycast fallback must NOT use the
 *  Raycaster defaults — ``Points.threshold`` / ``Line.threshold``
 *  default to 1 *world unit*, so on FEM models (node points + edge
 *  lines everywhere) the "nearest" hit was often a vertex passing
 *  within a unit of the ray right next to the camera. The pivot then
 *  landed essentially at the camera position and rotation degenerated
 *  into spinning in place — easiest to trigger on mobile, where you
 *  pinch in close before double-tapping. */
// Raycast the clicked pixel against a SINGLE mesh to recover the exact world-space hit point AND
// the triangle index face-level picking needs. This is the picked mesh only (not the whole scene),
// so the cost is one ray against that mesh's tris — ~tens of ms even at a few million, since the
// GPU picker already narrowed the click to this one mesh. The cap only exists to protect truly huge
// FEA batches (tens of millions of tris) from a multi-hundred-ms stall; it must sit ABOVE a
// merged-by-colour CAD mesh (a busy STEP colour group runs a few million tris) or face picking
// silently no-ops there — which is exactly what happened on KR_6's orange group (~3.4M tris) at the
// old 600k cap.
const MAX_REFINE_TRIS = 8_000_000;

// Exact hit point for a GPU face pick, WITHOUT a whole-mesh raycast: the pick already told us the
// face's triangle range, so we ray-test only those triangles (tens, not millions). Recovers the
// pixel-exact "Clicked at" coordinate the whole-mesh raycast used to give, at negligible cost and
// with no MAX_REFINE_TRIS cap. Returns null for morphed meshes (position attr lacks the deformation)
// — the caller then keeps the face's representative vertex, which computeWorldPosition morphs.
function raycastPointOnFace(
    e: MouseEvent,
    camera: THREE.PerspectiveCamera,
    renderer: THREE.WebGLRenderer,
    mesh: THREE.Mesh,
    faceStart: number,
    faceLen: number,
): THREE.Vector3 | null {
    try {
        const geom = mesh.geometry as THREE.BufferGeometry;
        const idx = geom.index;
        const pos = geom.attributes.position as THREE.BufferAttribute | undefined;
        if (!idx || !pos || faceLen <= 0) return null;
        if ((geom.morphAttributes?.position?.length ?? 0) > 0) return null; // deformed — use vertex
        const rect = renderer.domElement.getBoundingClientRect();
        const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
        const ny = -((e.clientY - rect.top) / rect.height) * 2 + 1;
        const ray = new THREE.Raycaster();
        ray.setFromCamera(new THREE.Vector2(nx, ny), camera);
        const a = new THREE.Vector3(), b = new THREE.Vector3(), c = new THREE.Vector3(), hit = new THREE.Vector3();
        const mw = mesh.matrixWorld;
        let best: THREE.Vector3 | null = null;
        let bestD = Infinity;
        const end = Math.min(faceStart + faceLen, idx.count);
        for (let i = faceStart; i + 2 < end; i += 3) {
            a.fromBufferAttribute(pos, idx.getX(i)).applyMatrix4(mw);
            b.fromBufferAttribute(pos, idx.getX(i + 1)).applyMatrix4(mw);
            c.fromBufferAttribute(pos, idx.getX(i + 2)).applyMatrix4(mw);
            const p = ray.ray.intersectTriangle(a, b, c, false, hit);
            if (p) {
                const d = ray.ray.origin.distanceToSquared(p);
                if (d < bestD) {
                    bestD = d;
                    best = p.clone();
                }
            }
        }
        return best;
    } catch {
        return null;
    }
}

// The exact hit point and triangle index on ONE draw range of a mesh -- ``start``/``count`` in
// index units, as ``CustomBatchedMesh.drawRanges`` holds them. Morph-aware, unlike
// ``raycastPointOnFace``: an FEA result is almost always deformed, and the point people read off
// "Clicked at" is where the deformed element is drawn. Null on a miss (the caller keeps the GPU
// pick's representative vertex).
export function raycastRangeOnMesh(
    e: MouseEvent,
    camera: THREE.PerspectiveCamera,
    renderer: THREE.WebGLRenderer,
    mesh: THREE.Mesh,
    start: number,
    count: number,
): {point: THREE.Vector3; faceIndex: number | undefined} | null {
    try {
        const geom = mesh.geometry as THREE.BufferGeometry;
        const idx = geom.index;
        const pos = geom.attributes.position as THREE.BufferAttribute | undefined;
        if (!idx || !pos || count <= 0) return null;
        const morphs = (geom.morphAttributes?.position ?? []) as THREE.BufferAttribute[];
        const influences = mesh.morphTargetInfluences ?? [];
        const relative = geom.morphTargetsRelative;
        const rect = renderer.domElement.getBoundingClientRect();
        const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
        const ny = -((e.clientY - rect.top) / rect.height) * 2 + 1;
        const ray = new THREE.Raycaster();
        ray.setFromCamera(new THREE.Vector2(nx, ny), camera);
        const tmp = new THREE.Vector3();
        const vertex = (i: number, out: THREE.Vector3) => {
            out.fromBufferAttribute(pos, i);
            if (morphs.length) {
                const base = out.clone();
                for (let k = 0; k < morphs.length; k++) {
                    const w = influences[k] ?? 0;
                    if (!w) continue;
                    tmp.fromBufferAttribute(morphs[k], i);
                    // Relative targets are offsets; absolute ones are positions, blended from the base.
                    if (relative) out.addScaledVector(tmp, w);
                    else out.addScaledVector(tmp.sub(base), w);
                }
            }
            return out.applyMatrix4(mesh.matrixWorld);
        };
        const a = new THREE.Vector3(), b = new THREE.Vector3(), c = new THREE.Vector3(), hit = new THREE.Vector3();
        let best: {point: THREE.Vector3; faceIndex: number} | null = null;
        let bestD = Infinity;
        const end = Math.min(start + count, idx.count);
        for (let i = start; i + 2 < end; i += 3) {
            vertex(idx.getX(i), a);
            vertex(idx.getX(i + 1), b);
            vertex(idx.getX(i + 2), c);
            const p = ray.ray.intersectTriangle(a, b, c, false, hit);
            if (!p) continue;
            const d = ray.ray.origin.distanceToSquared(p);
            if (d < bestD) {
                bestD = d;
                best = {point: p.clone(), faceIndex: i / 3};
            }
        }
        return best;
    } catch {
        return null;
    }
}

export function raycastPointOnMesh(
    e: MouseEvent,
    camera: THREE.PerspectiveCamera,
    renderer: THREE.WebGLRenderer,
    mesh: THREE.Object3D,
): {point: THREE.Vector3; faceIndex: number | undefined} | null {
    try {
        const geom = (mesh as THREE.Mesh).geometry as THREE.BufferGeometry | undefined;
        if (!geom) return null;
        const triCount = (geom.index ? geom.index.count : geom.attributes.position?.count ?? 0) / 3;
        if (triCount > MAX_REFINE_TRIS) return null;
        const rect = renderer.domElement.getBoundingClientRect();
        const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
        const ny = -((e.clientY - rect.top) / rect.height) * 2 + 1;
        const ray = new THREE.Raycaster();
        ray.layers.set(0);
        ray.layers.disable(1);
        ray.setFromCamera(new THREE.Vector2(nx, ny), camera);
        // Only the picked mesh — never the edge/wireframe overlays — so the triangle index is reliable
        // regardless of zoom (the full-scene raycast would hit an edge line first when zoomed out).
        const hit = ray.intersectObject(mesh, false)[0];
        return hit?.point ? {point: hit.point.clone(), faceIndex: hit.faceIndex ?? undefined} : null;
    } catch {
        return null;
    }
}

async function pickWorldPoint(
    e: MouseEvent,
    camera: THREE.PerspectiveCamera,
    scene: THREE.Scene,
    renderer: THREE.WebGLRenderer,
): Promise<THREE.Vector3 | null> {
    try {
        const meshPick = await pickMeshAt(e.clientX, e.clientY);
        if (meshPick) return meshPick.worldPosition.clone();
    } catch {
        // GPU pick unavailable — CPU raycast below still works.
    }
    const rect = renderer.domElement.getBoundingClientRect();
    const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
    const ny = -((e.clientY - rect.top) / rect.height) * 2 + 1;
    const pointer = new THREE.Vector2(nx, ny);
    const ray = new THREE.Raycaster();
    ray.params.Points = {...ray.params.Points, threshold: 0.02};
    ray.params.Line = {...ray.params.Line, threshold: 0.02};
    ray.layers.set(0);
    ray.layers.disable(1);
    ray.setFromCamera(pointer, camera);
    // Never pivot onto something hugging the near plane — a hit that
    // close is a threshold artifact, not a tapped surface.
    const minDist = camera.near * 2;
    const hits = ray.intersectObjects(scene.children, true);
    const hit = hits.find((h) => h.distance > minDist);
    return hit ? hit.point.clone() : null;
}

/** Set the camera's rotation pivot without moving the camera. */
export function applyOrbitPoint(
    controls: CameraControls | OrbitControls,
    point: THREE.Vector3,
): void {
    if (controls instanceof CameraControls) {
        // setOrbitPoint pivots without translating the camera, which
        // is what the user expects from a "set rotation center" gesture.
        controls.setOrbitPoint(point.x, point.y, point.z);
    } else {
        // OrbitControls' .target *is* the rotation pivot. Updating it
        // re-anchors orbit/zoom around the new point.
        controls.target.copy(point);
        controls.update();
    }
}
