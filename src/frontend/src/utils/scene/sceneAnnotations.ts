// A plugin's own world-space 3D annotation lines with labels (e.g. the Docked UI's input grid
// lines and the spacing between them): the plugin states WHAT to draw (`lines()`, pulled fresh
// on every redraw so the plugin's own data can change between redraws without core knowing its
// shape) and WHEN (`when()`, re-checked on every actual render frame so a mode switch or similar
// needs no explicit nudge); core draws it -- the LINES itself (dashed, arrowheaded, the same
// look `cellDimensions.ts`'s own dimension lines use) through a managed `THREE.Group` per
// registration, and every LABEL through the viewer's own label manager instead of a sprite of
// its own (`viewport/api/billboards.ts`'s `BillboardLayer`, the SAME one load markers and FEA
// number labels draw through, `SceneHandle.addLabels`/`NumberLabels.tsx`'s own route to it) --
// see `labelDeclutter.ts`'s own header note on why. That manager already draws a constant
// SCREEN size on either renderer and clips with the section planes; what it does NOT do for a
// whole GROUP of labels -- decide which of several overlapping ones to show, and which axis the
// camera is close enough to be looking along -- is `labelDeclutter.ts`'s `declutterLabels` /
// `detectViewAxis`, run here against the viewport on screen (`activeViewport()`).
//
// Coordinates are model space -- the SAME, unrecentred frame the builder's own cells use. The
// drawn LINE group carries the scene's current recentring translation itself
// (`state/modelState.ts`'s `translation`, the same one `components/viewer/cellbuilder/
// sceneContext.ts`'s `syncOffset` applies to the cell container), kept in step by a subscription
// here: a plugin names a line's endpoints once, in the builder's own frame, and never has to
// know whether (or how far) the scene happens to be recentred right now. A label's billboard is
// positioned directly in the viewport's world (`ViewportApi.projectToScreen`/`cameraPose`
// already read the scene as it stands), so its own position is translated the same way before
// being handed to the billboard layer.
//
// No picking: every line disables its own raycast (`Object3D.raycast = () => {}`, the same
// convention `cellbuilder/mirrorPreviewOverlay.ts` and friends use), so a line never stands in
// front of whatever a click is meant to reach; a label billboard is never pickable either (no
// `tag`), for the same reason.

import * as THREE from "three";
import {useModelState} from "@/state/modelState";
import {requestRender} from "@/state/perfStore";
import {activeViewport, followActiveViewport} from "@/viewport/api/viewportApi";
import {sceneOverlays, type OverlayHandle} from "@/viewport/api/overlayManager";
import type {Billboard, BillboardLayer} from "@/viewport/api/billboards";
import {clipWithModel} from "./section_clipping";
import {declutterLabels, detectViewAxis, DEFAULT_LABEL_PIXEL_HEIGHT, type DeclutterBox, type ViewAxis, type Vec3} from "./labelDeclutter";

/** One world-space line a plugin draws, optionally labelled. Coordinates are model space -- see
 *  `registerSceneAnnotations`. */
export interface SceneAnnotationLine {
    /** Unique within its spec's own `lines()` call; not read by core beyond that. */
    id: string;
    from: readonly [number, number, number];
    to: readonly [number, number, number];
    /** 0xRRGGBB; default a neutral grey (the same the builder's own move-measure ghost uses). */
    color?: number;
    /** Shown at `labelAt`, or the line's own midpoint when that is absent. */
    label?: string;
    labelAt?: readonly [number, number, number];
    /** Default true -- the look `cellDimensions.ts`'s own dimension lines use. */
    dashed?: boolean;
    /** Arrowheads (cones pointing out of the line's own ends, `cellDimensions.ts`'s own look) at
     *  `"start"`, `"end"`, `"both"`, or none (the default) -- a grid-spacing dimension wants
     *  both, a plain reference line none. */
    arrows?: "both" | "start" | "end" | "none";
    /** Declutter: which of two overlapping labels on screen survives -- the
     *  higher one (a grid line's own name over the spacing figure between two of them, say).
     *  Declutter runs across EVERY registered spec's labels together (so a line's own and its
     *  matching spacing's, two different registrations, still compete), not just within one
     *  `lines()` call; default 0 for a caller that never sets it. */
    priority?: number;
    /** The label's CONSTANT screen size, in CSS pixels tall -- the viewer's own label manager
     *  draws it at exactly this height from every side and at every zoom level (see this
     *  module's own header note). Default `DEFAULT_LABEL_PIXEL_HEIGHT`; a plugin's own
     *  `gridOverlay.ts` asks for its own two smaller sizes instead (12 px lines, 11 px spacing
     *  figures), the sizes its own `GRID_LINE_PRIORITY`/`GRID_SPACING_PRIORITY` already tell
     *  apart. */
    labelPixelHeight?: number;
}

/** A plugin's own set of annotation lines, redrawn by core (see `registerSceneAnnotations`). */
export interface SceneAnnotationSpec {
    /** Unique among every REGISTERED spec; a later registration under the same id replaces the
     *  earlier one (same convention as `registerColorBySource`). */
    id: string;
    /** Pulled fresh on every (re)draw: registration, `requestSceneAnnotationsRedraw(id)`, and
     *  `when()` turning true after being false. */
    lines(): readonly SceneAnnotationLine[];
    /** Drawn only while this holds (default: always); re-checked on every actual render frame
     *  (`THREE.Object3D.onBeforeRender`, so the on-demand render loop still has to actually draw
     *  a frame for the check to run -- the same frame a `when()` flip's own effect would need
     *  drawn anyway). */
    when?(): boolean;
}

interface Registration {
    spec: SceneAnnotationSpec;
    owner: string;
}

/** Every registered spec, by id. */
const registered = new Map<string, Registration>();

/** What is actually drawn for a registered id: its own sub-group of `root` (lines/arrowheads
 *  only -- labels are the billboard layer's), and the `when()` result its content was last
 *  built for. */
interface Drawn {
    group: THREE.Group;
    lastWhen: boolean;
}
const drawn = new Map<string, Drawn>();

/** One label a registered id's own `lines()` asked for, computed by `redraw` alongside its
 *  three.js group and handed to the billboard layer by `syncLabels`. `key` is unique across
 *  EVERY spec (`${specId}::${line.id}`), since declutter and the billboard layer's own handles
 *  both work across every registration together. */
interface LabelRequest {
    key: string;
    position: readonly [number, number, number];
    text: string;
    color: number;
    priority: number;
    pixelHeight: number;
}

/** Every registered id's own current labels (in `lines()`' own order), kept apart from `drawn`'s
 *  three.js groups so `syncLabels` can read them without walking three.js objects at all. */
const labelsById = new Map<string, LabelRequest[]>();

/** The container every spec's own sub-group lives under, carrying the scene's translation; null
 *  until `mountSceneAnnotations` runs (nothing to draw into yet -- `registerSceneAnnotations`
 *  still records the registration, drawn once a viewport mounts). */
let root: THREE.Group | null = null;

/** The mounted scene and its ticker, the point whose drawing re-checks every `when()` (see
 *  `mountSceneAnnotations`); null while no viewport is mounted. */
let ticking: {scene: THREE.Scene; ticker: THREE.Points} | null = null;

/** Have the ticker in the scene while anything is REGISTERED, shown or not: a hidden spec is asked
 *  every frame, so that it appears by itself. With nothing registered there is nothing to ask, and
 *  the point would be a draw call a frame for nothing. */
function syncTicker(): void {
    if (!ticking) return;
    if (registered.size) ticking.scene.add(ticking.ticker);
    else ticking.scene.remove(ticking.ticker);
}

const DEFAULT_COLOR = 0x9ca3af;
const DASH_SIZE = 0.15;
const GAP_SIZE = 0.08;
const RENDER_ORDER = 7;

/** The label plate's own pixels (dark rounded plate, the line's own colour, bold monospace --
 *  the same look `cellDimensions.ts`'s own dimension labels use), as a `BillboardImage.draw`.
 *  Width fits the measured text so a short label ("X1", "3.2 m") stays compact and declutter
 *  sees its real on-screen footprint instead of a fixed, often mostly-empty, box. */
const LABEL_H = 64;
const LABEL_FONT = "bold 34px ui-monospace, monospace";
const LABEL_PAD_X = 16;
const LABEL_MAX_W = 512;
const LABEL_PLATE = "rgba(17,24,39,0.86)";

/** A plate width for when there is no 2D context to measure the text with. */
function estimateLabelWidth(text: string): number {
    return Math.round(LABEL_H * Math.min(LABEL_MAX_W / LABEL_H, Math.max(1.15, text.length * 0.42 + 0.65)));
}

/** Measured widths by text: declutter asks for every label's on each camera change. Emptied when
 *  full, so texts that keep changing cannot grow it without end. */
const labelWidths = new Map<string, number>();
const LABEL_WIDTHS_MAX = 1000;
let measureContext: CanvasRenderingContext2D | null = null;

/** The label plate's width in its own canvas pixels (`LABEL_H` tall): what `labelCanvas` draws
 *  and what declutter takes as its on-screen footprint. */
function labelWidth(text: string): number {
    const cached = labelWidths.get(text);
    if (cached !== undefined) return cached;
    measureContext ??= document.createElement("canvas").getContext("2d");
    if (!measureContext) return estimateLabelWidth(text);
    measureContext.font = LABEL_FONT;
    const measured = Math.ceil(measureContext.measureText(text).width);
    if (!(measured > 0)) return estimateLabelWidth(text);
    const width = Math.min(LABEL_MAX_W, Math.max(LABEL_H, measured + LABEL_PAD_X * 2));
    if (labelWidths.size >= LABEL_WIDTHS_MAX) labelWidths.clear();
    labelWidths.set(text, width);
    return width;
}

function labelCanvas(text: string, color: number): HTMLCanvasElement {
    const canvas = document.createElement("canvas");
    canvas.height = LABEL_H;
    const width = labelWidth(text);
    canvas.width = width;
    const g = canvas.getContext("2d");
    if (g) {
        g.fillStyle = LABEL_PLATE;
        const r = 12;
        g.beginPath();
        g.moveTo(r, 2);
        g.arcTo(width - 2, 2, width - 2, LABEL_H - 2, r);
        g.arcTo(width - 2, LABEL_H - 2, 2, LABEL_H - 2, r);
        g.arcTo(2, LABEL_H - 2, 2, 2, r);
        g.arcTo(2, 2, width - 2, 2, r);
        g.fill();
        g.fillStyle = `#${color.toString(16).padStart(6, "0")}`;
        g.font = LABEL_FONT;
        g.textAlign = "center";
        g.textBaseline = "middle";
        g.fillText(text, width / 2, LABEL_H / 2 + 2);
    }
    return canvas;
}

function midpoint(a: readonly [number, number, number], b: readonly [number, number, number]): [number, number, number] {
    return [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2];
}

const ARROW_HEAD_MIN = 0.08;
const ARROW_HEAD_MAX = 0.25;
const ARROW_UP = new THREE.Vector3(0, 1, 0);

/** One arrowhead cone (`cellDimensions.ts`'s own look) at `tip`, pointing along `dir` (unit). */
function arrowHead(tip: THREE.Vector3, dir: THREE.Vector3, color: number, headLen: number): THREE.Mesh {
    const cone = new THREE.Mesh(
        new THREE.ConeGeometry(headLen * 0.35, headLen, 12),
        new THREE.MeshBasicMaterial({color, depthTest: false, transparent: true}),
    );
    cone.position.copy(tip).addScaledVector(dir, -headLen / 2);
    cone.quaternion.setFromUnitVectors(ARROW_UP, dir);
    cone.renderOrder = RENDER_ORDER;
    cone.userData.__excludeFromFit = true;
    cone.raycast = () => {};
    return cone;
}

/** One drawn line's own three.js objects (the dashed shaft and its arrowheads, if any -- never
 *  a label: that is `LabelRequest`, drawn through the billboard layer instead), and the label
 *  request it asked for, if it had one. */
function buildLine(specId: string, ln: SceneAnnotationLine): {objects: THREE.Object3D[]; label: LabelRequest | null} {
    const color = ln.color ?? DEFAULT_COLOR;
    const dashed = ln.dashed ?? true;
    const from = new THREE.Vector3(...ln.from);
    const to = new THREE.Vector3(...ln.to);
    const geom = new THREE.BufferGeometry().setFromPoints([from, to]);
    const material = dashed
        ? new THREE.LineDashedMaterial({color, dashSize: DASH_SIZE, gapSize: GAP_SIZE, depthTest: false, transparent: true})
        : new THREE.LineBasicMaterial({color, depthTest: false, transparent: true});
    const line = new THREE.Line(geom, material);
    line.frustumCulled = false;
    line.renderOrder = RENDER_ORDER;
    line.userData.__excludeFromFit = true;
    line.raycast = () => {};
    if (dashed) line.computeLineDistances();
    const objects: THREE.Object3D[] = [line];
    const arrows = ln.arrows ?? "none";
    if (arrows !== "none") {
        const length = from.distanceTo(to);
        if (length > 1e-6) {
            const dir = to.clone().sub(from).normalize();
            const headLen = Math.min(Math.max(ARROW_HEAD_MIN, length / 8), ARROW_HEAD_MAX, length * 0.4);
            if (arrows === "end" || arrows === "both") objects.push(arrowHead(to, dir, color, headLen));
            if (arrows === "start" || arrows === "both") objects.push(arrowHead(from, dir.clone().negate(), color, headLen));
        }
    }
    const label: LabelRequest | null = ln.label
        ? {
              key: `${specId}::${ln.id}`,
              position: ln.labelAt ?? midpoint(ln.from, ln.to),
              text: ln.label,
              color,
              priority: ln.priority ?? 0,
              pixelHeight: ln.labelPixelHeight ?? DEFAULT_LABEL_PIXEL_HEIGHT,
          }
        : null;
    return {objects, label};
}

/** Remove and free every line/arrowhead drawn in `group` (not the group itself: it is reused
 *  across redraws, only disposed -- with its parent -- on unregister). No sprite to worry about
 *  here any more: a label lives in the billboard layer, not this group. */
function clearGroup(group: THREE.Group): void {
    for (let i = group.children.length - 1; i >= 0; i--) {
        const o = group.children[i];
        if (o instanceof THREE.Line || o instanceof THREE.Mesh) {
            o.geometry.dispose();
            (o.material as THREE.Material).dispose();
        }
        group.remove(o);
    }
}

/** This module's one entry in the overlay manager (`viewport/api/overlayManager.ts`) -- every
 *  OTHER module that draws over the scene goes through it rather than a viewport's own
 *  `billboards()`/`overlays()`/`images()` directly (`overlaysThroughManager.test.ts`'s own
 *  guard), so a renderer switch and the manager's bookkeeping reach this module's labels the
 *  same as everyone else's. `"until-removed"`: nothing here is tied to a loaded model or an FEA
 *  result, and a scene clear (Remove all) does not take a grid's own LINES away either (they
 *  answer to `when()`/registration, not to what is loaded) -- only this module's own
 *  `mountSceneAnnotations` cleanup removes it. No `draw` callback: `syncLabels` below manages
 *  the layer's own billboards directly, there is nothing for the manager to redraw on its own. */
let overlayHandle: OverlayHandle | null = null;
const BILLBOARD_LAYER_NAME = "scene-annotations";

function billboardLayer() {
    overlayHandle ??= sceneOverlays.register({owner: "core:scene-annotations", lifetime: {kind: "until-removed"}});
    return overlayHandle.labels(BILLBOARD_LAYER_NAME);
}

/** Every billboard this module currently has drawn, by its `LabelRequest.key`, and the layer
 *  instance those handles belong to. A renderer switch hands back a fresh `BillboardLayer`
 *  (this module's own entry re-registers on the new viewport) -- without tracking that, the old
 *  handles were dropped by `.clear()` alone, never `.remove()`d from the layer that drew them, so
 *  they stayed drawn there (a stale label) until something else happened to reuse that handle id. */
const billboardHandles = new Map<string, number>();
let lastBillboardLayer: BillboardLayer | null = null;

/** Removes every billboard this module still holds from the layer that drew them (a no-op once
 *  that layer itself is gone -- a renderer switch's old one needs no removal, it was disposed
 *  whole), then forgets them. Called whenever there is nothing left to draw: the set emptied, the
 *  owning spec went invisible, or the billboard layer itself changed. */
function clearBillboards(layer: BillboardLayer | null): void {
    if (layer && layer === lastBillboardLayer) {
        for (const handle of billboardHandles.values()) layer.remove(handle);
    }
    billboardHandles.clear();
}

/** Project every VISIBLE registered id's own current labels to screen, decide which of any that
 *  still overlap to show (`declutterLabels`), and bring the billboard layer's own handles in
 *  step with the result: added, updated (a redraw changed its text/position/colour) or removed
 *  (hidden by declutter, off screen, or its spec no longer visible/registered at all). A no-op
 *  with no viewport on screen, or nothing to draw -- whatever billboards this module still holds
 *  from before are removed from the layer, not just forgotten. */
function syncLabels(): void {
    const viewport = activeViewport();
    const layer = billboardLayer();
    if (layer !== lastBillboardLayer) {
        // The old layer (if any) is already gone -- nothing of this module's to remove from it.
        billboardHandles.clear();
        lastBillboardLayer = layer;
    }
    const requests: LabelRequest[] = [];
    for (const [id, d] of drawn) {
        if (!d.group.visible) continue;
        for (const r of labelsById.get(id) ?? []) requests.push(r);
    }
    if (!viewport || !layer || !requests.length) {
        clearBillboards(layer);
        return;
    }
    // A label's own world position is model space, like the line it belongs to; the LINE group
    // carries the scene's recentring translation through `root.position` (three.js parents it in
    // automatically), but a label is projected and drawn directly against the viewport's world,
    // so it has to add that same translation itself here.
    const tx = root?.position.x ?? 0;
    const ty = root?.position.y ?? 0;
    const tz = root?.position.z ?? 0;
    const world = new Float32Array(requests.length * 3);
    requests.forEach((r, i) => {
        world[i * 3] = r.position[0] + tx;
        world[i * 3 + 1] = r.position[1] + ty;
        world[i * 3 + 2] = r.position[2] + tz;
    });
    const screen = new Float32Array(requests.length * 3);
    viewport.projectToScreen(world, requests.length, screen);
    const boxes: DeclutterBox[] = [];
    const inView: boolean[] = new Array(requests.length).fill(false);
    for (let i = 0; i < requests.length; i++) {
        const x = screen[i * 3];
        const y = screen[i * 3 + 1];
        const depth = screen[i * 3 + 2];
        if (!(Number.isFinite(x) && Number.isFinite(y) && depth >= 0 && depth <= 1)) continue; // behind the camera, or past the far plane
        inView[i] = true;
        const halfH = requests[i].pixelHeight / 2;
        const halfW = (requests[i].pixelHeight * labelWidth(requests[i].text)) / LABEL_H / 2;
        boxes.push({id: String(i), x, y, halfW, halfH, priority: requests[i].priority});
    }
    const hidden = declutterLabels(boxes);
    const kept = new Set<string>();
    for (let i = 0; i < requests.length; i++) {
        if (!inView[i] || hidden.has(String(i))) continue;
        const req = requests[i];
        kept.add(req.key);
        const worldPos: [number, number, number] = [req.position[0] + tx, req.position[1] + ty, req.position[2] + tz];
        const billboard: Billboard = {
            position: worldPos,
            image: {key: `scene-annotation:${req.color}:${req.text}`, draw: () => labelCanvas(req.text, req.color), crisp: true},
            height: req.pixelHeight,
            sizing: "screen",
            order: RENDER_ORDER + 1,
            clipped: true,
        };
        const existing = billboardHandles.get(req.key);
        if (existing !== undefined) layer.update(existing, billboard);
        else billboardHandles.set(req.key, layer.add(billboard));
    }
    for (const [key, handle] of [...billboardHandles]) {
        if (kept.has(key)) continue;
        layer.remove(handle);
        billboardHandles.delete(key);
    }
}

/** Rebuild (or remove) what is drawn for `id`: the one place a redraw happens, called by
 *  registration, `requestSceneAnnotationsRedraw`, the per-frame `when()` check below, and a
 *  view-axis change (every registered id, since `gridOverlay.ts`'s own view-plane mode reads
 *  `currentViewAxis()` fresh from `lines()` itself). A no-op before `mountSceneAnnotations` runs
 *  (`root` null) -- nothing to draw into yet; the mount itself redraws every already-registered
 *  id. */
function redraw(id: string): void {
    if (!root) return;
    const reg = registered.get(id);
    const existing = drawn.get(id);
    if (!reg) {
        if (existing) {
            clearGroup(existing.group);
            root.remove(existing.group);
            drawn.delete(id);
            labelsById.delete(id);
            syncLabels();
            requestRender();
        }
        return;
    }
    const visible = reg.spec.when ? reg.spec.when() : true;
    const d = existing ?? {group: new THREE.Group(), lastWhen: visible};
    if (!existing) {
        d.group.name = `__scene_annotation__${id}`;
        d.group.userData.__excludeFromFit = true;
        root.add(d.group);
        drawn.set(id, d);
    }
    clearGroup(d.group);
    const labels: LabelRequest[] = [];
    if (visible) {
        for (const ln of reg.spec.lines()) {
            const built = buildLine(id, ln);
            for (const o of built.objects) d.group.add(o);
            if (built.label) labels.push(built.label);
        }
    }
    // Clip the lines and arrowheads with the active section planes, the same as the labels
    // (`clipped: true` on the billboard above) and the model they annotate.
    clipWithModel(d.group);
    labelsById.set(id, labels);
    d.group.visible = visible;
    d.lastWhen = visible;
    // Content or visibility just changed -- bring the billboard layer's own labels in step AT
    // ONCE, not on whatever the next camera-change event happens to be.
    syncLabels();
    requestRender();
}

/** Re-check every registered spec's `when()`; redraws only the ones that flipped (or have never
 *  been drawn at all). Called once per actual render frame while anything is registered -- see
 *  `mountSceneAnnotations`'s ticker. */
function checkWhenFlips(): void {
    for (const [id, reg] of registered) {
        const visible = reg.spec.when ? reg.spec.when() : true;
        const d = drawn.get(id);
        if (!d || d.lastWhen !== visible) redraw(id);
    }
}

/** Which principal axis (if any) the viewport's own camera is currently close enough to be
 *  looking along, with hysteresis (`detectViewAxis`); null in an oblique view. `gridOverlay.ts`'s
 *  own view-plane mode reads this (through `lines()`, pulled fresh on every redraw) to decide
 *  whether to draw the grid on the structure's own edges (oblique, today's look) or in one
 *  shared plane at its near face (`cameraPosition` -- which end of the held axis is nearer the
 *  camera is a position question, answered there, not here). */
let lastViewAxis: ViewAxis | null = null;
/** The camera's own position the last time `lastViewAxis` was computed, in MODEL space (the
 *  scene's current recentring translation already undone -- the same frame `gridOverlay.ts`'s
 *  own structure boxes are in, so a caller never has to know the scene is recentred at all). */
let lastCameraPosition: readonly [number, number, number] = [0, 0, 0];

/** Called whenever the viewport on screen says its camera moved (or a different viewport took
 *  its place): keeps `lastViewAxis`/`lastCameraPosition` current, redrawing every registered id
 *  when the axis itself changed (so a plugin's `lines()` sees the new `currentViewAxis()` at
 *  once, not on whatever next touches it), and otherwise just brings the labels' own screen
 *  positions (hence declutter) up to date -- a camera move alone never changes which axis, if
 *  any, it is looking along, but it always changes where a label projects to. */
function onViewportCameraChange(): void {
    const viewport = activeViewport();
    const pose = viewport?.cameraPose() ?? null;
    if (pose) {
        const forward: Vec3 = {
            x: pose.target[0] - pose.eye[0],
            y: pose.target[1] - pose.eye[1],
            z: pose.target[2] - pose.eye[2],
        };
        const next = detectViewAxis(forward, lastViewAxis);
        const t = root?.position ?? null;
        lastCameraPosition = t ? [pose.eye[0] - t.x, pose.eye[1] - t.y, pose.eye[2] - t.z] : [...pose.eye];
        if (next !== lastViewAxis) {
            lastViewAxis = next;
            for (const id of registered.keys()) redraw(id); // each redraw already re-syncs the labels too
            return;
        }
    }
    syncLabels();
}

/** The axis (and the camera's own current position, model space) `gridOverlay.ts`'s view-plane
 *  mode reads; null in an oblique view, or before any viewport has reported a camera at all. */
export function currentViewAxis(): {axis: ViewAxis; cameraPosition: readonly [number, number, number]} | null {
    return lastViewAxis ? {axis: lastViewAxis, cameraPosition: lastCameraPosition} : null;
}

/** Register a plugin's own world-space annotation lines (`owner`: an id/name for diagnostics,
 *  the same role it plays for `registerColorBySource`). Draws (or schedules, if no viewport has
 *  mounted yet) at once; the returned function unregisters -- disposing everything drawn for
 *  this id -- and is a no-op once called, or once a later registration under the same `spec.id`
 *  has replaced this one (the same guard `plugins/sceneLayers.ts`'s `own` uses, so an unregister
 *  that runs late can never remove something it no longer owns). */
export function registerSceneAnnotations(spec: SceneAnnotationSpec, owner: string): () => void {
    const entry: Registration = {spec, owner};
    registered.set(spec.id, entry);
    syncTicker();
    redraw(spec.id);
    let active = true;
    return () => {
        if (!active) return;
        active = false;
        if (registered.get(spec.id) !== entry) return;
        registered.delete(spec.id);
        syncTicker();
        redraw(spec.id);
    };
}

/** Ask core to pull `lines()` again and redraw: the plugin's own `lines()` moved and `when()`
 *  alone would not have noticed (its value did not change). A no-op for an id nothing has
 *  registered, or before a viewport has mounted (nothing to draw into yet). */
export function requestSceneAnnotationsRedraw(id: string): void {
    redraw(id);
}

/** Add the LINE container to `scene` and start its render-frame `when()` poll and its labels'
 *  camera-change sync; returns the matching teardown. One call per mounted three.js viewport
 *  (`SceneAnnotationsController`, `CanvasWrapper.tsx` -- the SAME viewport `cellDimensions.ts`
 *  itself draws into). Labels no longer need this viewport's own `THREE.Camera` at all -- they
 *  go through `activeViewport()` (`followActiveViewport`/`onCameraChange`, renderer-neutral),
 *  whichever viewport that happens to be; `scene` is still needed, for the LINE group alone. */
export function mountSceneAnnotations(scene: THREE.Scene): () => void {
    root = new THREE.Group();
    root.name = "__scene_annotations__";
    root.userData.__excludeFromFit = true;
    const t = useModelState.getState().translation;
    root.position.set(t?.x ?? 0, t?.y ?? 0, t?.z ?? 0);
    scene.add(root);

    const unsubTranslation = useModelState.subscribe((s, prev) => {
        if (s.translation === prev.translation || !root) return;
        root.position.set(s.translation?.x ?? 0, s.translation?.y ?? 0, s.translation?.z ?? 0);
        syncLabels(); // labels add root.position themselves (see syncLabels) -- bring them along too
        requestRender();
    });

    // A degenerate, always-visible point: `onBeforeRender` is this module's one hook into the
    // render loop (plain `THREE.Object3D`/`Group` never gets it -- only a drawn leaf does), used
    // to re-check every registered spec's `when()` each actual frame (`checkWhenFlips`). In the
    // scene only while something is registered (`syncTicker`). Labels
    // no longer ride this loop at all -- `onViewportCameraChange` is event-driven instead.
    const ticker = new THREE.Points(
        new THREE.BufferGeometry().setFromPoints([new THREE.Vector3()]),
        new THREE.PointsMaterial({size: 0, transparent: true, opacity: 0, depthTest: false}),
    );
    ticker.name = "__scene_annotations_ticker__";
    ticker.frustumCulled = false;
    ticker.raycast = () => {};
    ticker.onBeforeRender = () => checkWhenFlips();
    const own = {scene, ticker};
    ticking = own;
    syncTicker();

    lastViewAxis = null;
    lastCameraPosition = [0, 0, 0];
    const stopFollowingCamera = followActiveViewport((viewport) => viewport.onCameraChange(onViewportCameraChange));
    onViewportCameraChange(); // the view axis and every label's placement, against the camera as it stands now

    for (const id of registered.keys()) redraw(id);

    return () => {
        stopFollowingCamera();
        overlayHandle?.remove();
        overlayHandle = null;
        lastBillboardLayer = null;
        billboardHandles.clear();
        for (const id of [...drawn.keys()]) {
            const d = drawn.get(id);
            if (!d) continue;
            clearGroup(d.group);
            root?.remove(d.group);
        }
        drawn.clear();
        labelsById.clear();
        unsubTranslation();
        ticker.geometry.dispose();
        (ticker.material as THREE.Material).dispose();
        scene.remove(ticker);
        if (ticking === own) ticking = null;
        if (root) scene.remove(root);
        root = null;
        lastViewAxis = null;
    };
}

/** Whether there are annotations to show now, on a viewport that draws them. */
export function sceneAnnotationsToShow(): boolean {
    return [...registered.values()].some(({spec}) => (spec.when ? spec.when() : true) && spec.lines().length > 0);
}

/** Test-only: every registered id, in registration order. */
export function registeredSceneAnnotationIds(): string[] {
    return [...registered.keys()];
}
