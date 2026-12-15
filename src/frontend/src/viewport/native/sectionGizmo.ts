// The section plane's visual and drag handle on the three.js-free WebGPU viewport: a faint fill and a
// thin border fitted to the model, and a slim double-headed arrow through a hub on the plane, the same
// size on screen at any zoom. The planes themselves live in state/sectionStore (shared with the
// three.js viewport). No three.js here.
import {useSectionStore, type SectionPlane} from "@/state/sectionStore";
import {InstanceFlag, NO_TEXTURE} from "@/viewport/adacpp/types";
import type {NativeResultLayer} from "./nativeResultLayer";
import type {NativeScene} from "./nativeScene";

type V3 = [number, number, number];
const add = (a: V3, b: V3, k = 1): V3 => [a[0] + b[0] * k, a[1] + b[1] * k, a[2] + b[2] * k];
const dot = (a: V3, b: V3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a: V3, b: V3): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const unit = (a: V3): V3 => {
    const l = Math.hypot(a[0], a[1], a[2]) || 1;
    return [a[0] / l, a[1] / l, a[2] / l];
};

// Linear RGB. The plane is a neutral slate, so that only the handle carries the axis colour.
const PLANE: V3 = [0.16, 0.30, 0.48];
const PLANE_INACTIVE: V3 = [0.20, 0.24, 0.30];
/** An inactive plane under the pointer: a click on its border makes it the one the handle is on. */
const PLANE_PICK: V3 = [0.42, 0.62, 0.92];
const DRAG: V3 = [0.95, 0.50, 0.04];
const HUB: V3 = [0.72, 0.75, 0.79];
const HALO: V3 = [0.012, 0.016, 0.024];

const FILL_OPACITY = 0.05;
const FILL_OPACITY_HOT = 0.09;
const FILL_OPACITY_INACTIVE = 0.025;
const FILL_OPACITY_PICK = 0.07;

/** The handle in CSS pixels, along its axis and across it. */
const HANDLE = {reach: 62, head: 17, headRadius: 5.5, shaftRadius: 1.5, hub: 2.5, hubRadius: 7, halo: 1} as const;

/** A pointer this close to the handle, in CSS pixels, highlights it or grabs the drag. */
const GRAB_PX = 10;

/** Axis-coded linear RGB for the drag handle: X red, Y green, Z blue, oblique cyan. */
export function gizmoAxisColors(normal: readonly [number, number, number]): {idle: V3; hover: V3} {
    const n = unit([normal[0], normal[1], normal[2]]);
    if (Math.abs(n[0]) > 0.85) return {idle: [0.66, 0.06, 0.06], hover: [0.95, 0.16, 0.13]};
    if (Math.abs(n[1]) > 0.85) return {idle: [0.07, 0.40, 0.11], hover: [0.14, 0.66, 0.22]};
    if (Math.abs(n[2]) > 0.85) return {idle: [0.05, 0.21, 0.70], hover: [0.14, 0.40, 1.0]};
    return {idle: [0.03, 0.38, 0.48], hover: [0.08, 0.62, 0.76]};
}

export interface GizmoGeometry {
    /** The model's centre, moved onto the plane: where the handle stands. */
    base: V3;
    halfU: number;
    halfV: number;
    u: V3;
    v: V3;
    n: V3;
    /** Column-major 4x4 placing the unit square [-0.5, 0.5]^2 x {0} onto the fitted section plane. */
    planeMatrix: Float32Array;
}

export interface GizmoMesh {
    positions: Float32Array;
    normals: Float32Array;
    indices: Uint32Array;
}

/** Where the gizmo stands for `plane` around a model box: the frame fitted to the box, and the handle's axes. */
export function gizmoGeometry(plane: Pick<SectionPlane, "normal" | "constant">, box: readonly number[]): GizmoGeometry {
    const n = unit([plane.normal[0], plane.normal[1], plane.normal[2]]);
    const centre: V3 = [(box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2];
    const extents: V3 = [(box[3] - box[0]) / 2, (box[4] - box[1]) / 2, (box[5] - box[2]) / 2];
    const diagonal = Math.hypot(box[3] - box[0], box[4] - box[1], box[5] - box[2]) || 1;
    const base = add(centre, n, -(dot(n, centre) + plane.constant));
    const u = unit(cross(n, Math.abs(n[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0]));
    const v = cross(n, u);

    // The box's shadow on (u, v), and a margin that keeps the border clear of the model.
    const projU = Math.abs(u[0]) * extents[0] + Math.abs(u[1]) * extents[1] + Math.abs(u[2]) * extents[2];
    const projV = Math.abs(v[0]) * extents[0] + Math.abs(v[1]) * extents[1] + Math.abs(v[2]) * extents[2];
    const pad = diagonal * 0.04;
    const minHalf = diagonal * 0.1;
    const halfU = Math.max(projU + pad, minHalf);
    const halfV = Math.max(projV + pad, minHalf);

    const planeMatrix = new Float32Array([
        u[0] * (2 * halfU), u[1] * (2 * halfU), u[2] * (2 * halfU), 0,
        v[0] * (2 * halfV), v[1] * (2 * halfV), v[2] * (2 * halfV), 0,
        n[0], n[1], n[2], 0,
        base[0], base[1], base[2], 1,
    ]);
    return {base, halfU, halfV, u, v, n, planeMatrix};
}

/** Column-major 4x4 placing the handle (made in pixels, its axis along +Z) at the plane, `scale` world
 *  units to a pixel. */
export function gizmoHandleMatrix(g: Pick<GizmoGeometry, "base" | "u" | "v" | "n">, scale: number): Float32Array {
    const {base, u, v, n} = g;
    return new Float32Array([
        u[0] * scale, u[1] * scale, u[2] * scale, 0,
        v[0] * scale, v[1] * scale, v[2] * scale, 0,
        n[0] * scale, n[1] * scale, n[2] * scale, 0,
        base[0], base[1], base[2], 1,
    ]);
}

/** A closed solid of revolution about Z through `profile`, its (radius, z) points by rising z; a first
 *  or last radius above 0 is closed with a flat cap. Wound counter-clockwise seen from outside, each
 *  band with its own normals so its edges stay crisp. */
export function revolve(profile: readonly (readonly [number, number])[], segments = 32): GizmoMesh {
    const pos: number[] = [], norm: number[] = [], idx: number[] = [];
    const ring = (r: number, z: number, nr: number, nz: number): number => {
        const start = pos.length / 3;
        for (let i = 0; i <= segments; i++) {
            const a = (i / segments) * Math.PI * 2;
            pos.push(Math.cos(a) * r, Math.sin(a) * r, z);
            norm.push(Math.cos(a) * nr, Math.sin(a) * nr, nz);
        }
        return start;
    };
    const cap = (r: number, z: number, sign: 1 | -1): void => {
        if (r <= 0) return;
        const centre = pos.length / 3;
        pos.push(0, 0, z);
        norm.push(0, 0, sign);
        const at = ring(r, z, 0, sign);
        for (let i = 0; i < segments; i++) {
            if (sign > 0) idx.push(centre, at + i, at + i + 1);
            else idx.push(centre, at + i + 1, at + i);
        }
    };
    cap(profile[0][0], profile[0][1], -1);
    for (let k = 0; k + 1 < profile.length; k++) {
        const [r0, z0] = profile[k], [r1, z1] = profile[k + 1];
        const slope = Math.hypot(z1 - z0, r0 - r1) || 1;
        const nr = (z1 - z0) / slope, nz = (r0 - r1) / slope;
        const a = ring(r0, z0, nr, nz), b = ring(r1, z1, nr, nz);
        for (let i = 0; i < segments; i++) {
            if (r0 > 0) idx.push(a + i, a + i + 1, b + i);
            if (r1 > 0) idx.push(b + i, a + i + 1, b + i + 1);
        }
    }
    const last = profile[profile.length - 1];
    cap(last[0], last[1], 1);
    return {positions: new Float32Array(pos), normals: new Float32Array(norm), indices: new Uint32Array(idx)};
}

export interface HandlePart {
    /** The part's own span of the axis, in pixels: the spans meet but never overlap. */
    z0: number;
    z1: number;
    hub: boolean;
    mesh: GizmoMesh;
    /** The part a pixel larger all round: drawn dark under every part, it outlines the handle. */
    halo: GizmoMesh;
}

/**
 * The handle's parts by rising z: head, shaft, hub, shaft, head. Each is CONVEX and has a span of the
 * axis to itself. The renderer draws on-top instances with no depth test, so nothing but the order
 * hides one triangle behind another: with back faces culled a convex part cannot overdraw itself, and
 * parts in spans of their own have an exact order (`handleDrawOrder`).
 */
export function buildGizmoHandle(segments = 32): HandlePart[] {
    const {reach, head, headRadius: hr, shaftRadius: sr, hub, hubRadius: br, halo: w} = HANDLE;
    const neck = reach - head, bevel = 1;
    const part = (profile: [number, number][], grown: [number, number][], isHub = false): HandlePart => ({
        z0: profile[0][1], z1: profile[profile.length - 1][1], hub: isHub,
        mesh: revolve(profile, segments), halo: revolve(grown, segments),
    });
    // A cone's outline, w wide square to its side, moves its tip further than w.
    const tip = w * Math.hypot(hr, head) / hr, flare = hr * (head + w + tip) / head;
    return [
        part([[0, -reach], [hr, -neck]], [[0, -reach - tip], [flare, -neck + w]]),
        part([[sr, -neck], [sr, -hub]], [[sr + w, -neck], [sr + w, -hub]]),
        part(
            [[br - bevel, -hub], [br, -hub + bevel], [br, hub - bevel], [br - bevel, hub]],
            [[br - bevel + w, -hub - w], [br + w, -hub + bevel], [br + w, hub - bevel], [br - bevel + w, hub + w]],
            true,
        ),
        part([[sr, hub], [sr, neck]], [[sr + w, hub], [sr + w, neck]]),
        part([[hr, neck], [0, reach]], [[flare, neck - w], [0, reach + tip]]),
    ];
}

/**
 * Each part's place in a back-to-front drawing (0 is drawn first) seen from `eyeZ`, the eye's
 * coordinate along the axis (an infinite one for an orthographic view). The part whose span the eye is
 * level with is nearest, and those either side of it are further the further along the axis they are; a
 * line of sight only ever goes one way along the axis, so two parts either side of the eye never overlap.
 */
export function handleDrawOrder(parts: readonly Pick<HandlePart, "z0" | "z1">[], eyeZ: number): number[] {
    let level = parts.findIndex((p) => eyeZ <= p.z1);
    if (level < 0) level = parts.length - 1;
    return parts.map((_, i) => parts.length - 1 - Math.abs(i - level));
}

/** How a camera sees the handle at `base`: world units to a CSS pixel there, and the eye's coordinate
 *  along `n` in those pixels. Null when `base` is behind the camera. */
export function handleView(
    camera: {view: ArrayLike<number>; proj: ArrayLike<number>; height: number}, base: V3, n: V3,
): {scale: number; eyeZ: number} | null {
    const {view: v, proj: q, height} = camera;
    const e = [0, 1, 2].map((r) => v[r] * base[0] + v[4 + r] * base[1] + v[8 + r] * base[2] + v[12 + r]);
    const w = q[3] * e[0] + q[7] * e[1] + q[11] * e[2] + q[15];
    if (!(w > 1e-9) || !(height > 0)) return null;
    const scale = (2 * w) / (Math.abs(q[5]) * height);
    if (!Number.isFinite(scale) || scale <= 0) return null;
    // The axis in the camera's own frame, where the eye is the origin and looks along -z.
    const a = [0, 1, 2].map((r) => v[r] * n[0] + v[4 + r] * n[1] + v[8 + r] * n[2]);
    const orthographic = Math.abs(q[11]) < 1e-9;
    const eyeZ = orthographic ? (a[2] >= 0 ? Infinity : -Infinity) : -(a[0] * e[0] + a[1] * e[1] + a[2] * e[2]) / scale;
    return {scale, eyeZ};
}

/** Unit-square line segments for the plane's border (placed by `planeMatrix`). */
const UNIT_OUTLINE = new Float32Array([
    -0.5, -0.5, 0, 0.5, -0.5, 0,
    0.5, -0.5, 0, 0.5, 0.5, 0,
    0.5, 0.5, 0, -0.5, 0.5, 0,
    -0.5, 0.5, 0, -0.5, -0.5, 0,
]);
const UNIT_OUTLINE_IDX = new Uint32Array([0, 1, 2, 3, 4, 5, 6, 7]);

/** Unit-square fallback triangle quad (used only when the WASM build lacks `addQuad`). */
const UNIT_QUAD_POS = new Float32Array([
    -0.5, -0.5, 0,
    0.5, -0.5, 0,
    0.5, 0.5, 0,
    -0.5, 0.5, 0,
]);
const UNIT_QUAD_IDX = new Uint32Array([0, 1, 2, 0, 2, 3]);

/** Among the on-top annotations: the handle's outline, then its parts. */
const HALO_ORDER = 200;
const PART_ORDER = 201;

/** How far along the arrow (in world units) a pointer move of (dx, dy) pixels is, for an arrow that
 *  spans `base` to `tip` on screen and `length` in the world. */
export function dragAlongArrow(dx: number, dy: number, base: {x: number; y: number}, tip: {x: number; y: number}, length: number): number {
    const ax = tip.x - base.x, ay = tip.y - base.y;
    const squared = ax * ax + ay * ay;
    // An arrow seen end-on has no direction on screen to drag along.
    return squared < 1 ? 0 : ((dx * ax + dy * ay) / squared) * length;
}

type Px = {x: number; y: number};

/**
 * The plane whose border on screen is nearest to `p`, if one is within `maxPx`: what a click there makes
 * active. Each plane's corners go round its border; a null corner (behind the camera) leaves out the
 * two sides that meet at it.
 */
export function nearestPlaneBorder(p: Px, planes: readonly {id: string; corners: readonly (Px | null)[]}[], maxPx: number): string | null {
    let best: string | null = null;
    let bestDistance = maxPx;
    for (const {id, corners} of planes) {
        for (let i = 0; i < corners.length; i++) {
            const a = corners[i], b = corners[(i + 1) % corners.length];
            if (!a || !b) continue;
            const d = distanceToSegment(p, a, b);
            if (d <= bestDistance) {
                bestDistance = d;
                best = id;
            }
        }
    }
    return best;
}

function distanceToSegment(p: {x: number; y: number}, a: {x: number; y: number}, b: {x: number; y: number}): number {
    const abx = b.x - a.x, aby = b.y - a.y;
    const t = Math.max(0, Math.min(1, ((p.x - a.x) * abx + (p.y - a.y) * aby) / (abx * abx + aby * aby || 1)));
    return Math.hypot(p.x - (a.x + abx * t), p.y - (a.y + aby * t));
}

interface PlaneVisual {
    active: boolean;
    quad: number | null;
    fillFallback: NativeResultLayer | null;
    border: NativeResultLayer;
}

interface HandleVisual {
    parts: NativeResultLayer[];
    halos: NativeResultLayer[];
}

/** Show and drive the section plane visuals and the drag handle on `scene` until the returned cleanup runs. */
export function bindSectionGizmo(scene: NativeScene): () => void {
    const handleParts = buildGizmoHandle();
    const visuals = new Map<string, PlaneVisual>();
    let handle: HandleVisual | null = null;
    /** The active plane, and the arrow's length in the world as it is drawn now (0 while out of sight). */
    let shown: {plane: SectionPlane; geometry: GizmoGeometry; length: number} | null = null;
    let hovered = false;
    /** The inactive plane whose border the pointer is on, which a click makes active. */
    let pickable: string | null = null;
    /** Where each drawn plane's border is, for finding the one under the pointer. */
    const borders = new Map<string, GizmoGeometry>();
    let dragging = false;
    /** A frame that sets the cursor again after other tools have set theirs for a move. */
    let reassert = 0;
    let epoch = scene.sceneEpoch;
    let prevCursor = "";
    let cursorApplied = false;

    const input = scene.elements?.input ?? null;

    const setCursor = (value: "" | "grab" | "grabbing" | "pointer"): void => {
        if (!input) return;
        if (value) {
            if (!cursorApplied) {
                prevCursor = input.style.cursor;
                cursorApplied = true;
            }
            input.style.cursor = value;
        } else if (cursorApplied) {
            input.style.cursor = prevCursor;
            cursorApplied = false;
        }
    };

    const dropVisual = (v: PlaneVisual, releaseQuad: boolean): void => {
        if (releaseQuad && v.quad !== null) {
            try { scene.removeQuad(v.quad); } catch { /* renderer cleared or disposed */ }
        }
        v.quad = null;
        v.fillFallback?.remove();
        v.fillFallback = null;
        v.border.remove();
    };

    const dropAll = (releaseQuads: boolean): void => {
        for (const v of visuals.values()) dropVisual(v, releaseQuads);
        visuals.clear();
        borders.clear();
        pickable = null;
        if (handle) {
            for (const layer of [...handle.parts, ...handle.halos]) layer.remove();
            handle = null;
        }
        shown = null;
    };

    const ensureHandle = (): HandleVisual => {
        handle ??= {
            halos: handleParts.map((p) => scene.createResultLayer({
                topology: "triangles",
                positions: p.halo.positions,
                indices: p.halo.indices,
                color: HALO,
                overlay: {onTop: true, clipped: false, frontOnly: true, renderOrder: HALO_ORDER},
            })),
            parts: handleParts.map((p) => scene.createResultLayer({
                topology: "triangles",
                positions: p.mesh.positions,
                indices: p.mesh.indices,
                color: HUB,
                overlay: {
                    onTop: true,
                    clipped: false,
                    frontOnly: true,
                    lit: {metalness: 0, roughness: 0.7},
                    normals: p.mesh.normals,
                    renderOrder: PART_ORDER,
                },
            })),
        };
        return handle;
    };

    /** The handle for the camera as it stands: its size on screen, and its parts back to front. */
    const place = (): void => {
        if (!handle) return;
        const view = shown && handleView(scene.screenProjection(), shown.geometry.base, shown.geometry.n);
        const visible = !!(shown && view);
        for (const layer of [...handle.parts, ...handle.halos]) layer.setVisible(visible);
        if (!shown || !view) {
            if (shown) shown.length = 0;
            return;
        }
        shown.length = HANDLE.reach * view.scale;
        const matrix = gizmoHandleMatrix(shown.geometry, view.scale);
        const order = handleDrawOrder(handleParts, view.eyeZ);
        handle.halos.forEach((layer) => layer.setMatrix(matrix));
        handle.parts.forEach((layer, i) => {
            layer.setMatrix(matrix);
            layer.setRenderOrder(PART_ORDER + order[i]);
        });
    };

    const createPlaneVisual = (active: boolean): PlaneVisual => {
        const color = active ? PLANE : PLANE_INACTIVE;
        let quad: number | null = null;
        let fillFallback: NativeResultLayer | null = null;
        if (scene.drawsQuads) {
            quad = scene.addQuad();
        } else {
            fillFallback = scene.createResultLayer({
                topology: "triangles",
                positions: UNIT_QUAD_POS,
                indices: UNIT_QUAD_IDX,
                color,
                opacity: active ? FILL_OPACITY : FILL_OPACITY_INACTIVE,
                overlay: {clipped: false, depthWrite: false, renderOrder: 10},
            });
        }
        // Depth-tested: what the model hides of the border stays hidden, so the plane reads as lying in it.
        const border = scene.createResultLayer({
            topology: "lines",
            positions: UNIT_OUTLINE,
            indices: UNIT_OUTLINE_IDX,
            color,
            sizePx: active ? 1.5 : 1,
            overlay: {clipped: false},
        });
        return {active, quad, fillFallback, border};
    };

    const sync = (): void => {
        if (epoch !== scene.sceneEpoch) {
            // A replacing load emptied the renderer: quads/layers are already gone on GPU.
            epoch = scene.sceneEpoch;
            dropAll(false);
        }
        const {planes, activeId, gizmoVisible} = useSectionStore.getState();
        const box = scene.modelBounds;
        const enabled = gizmoVisible && box ? planes.filter((p) => p.enabled) : [];

        if (!enabled.length || !box) {
            dropAll(true);
            hovered = false;
            if (!dragging) setCursor("");
            return;
        }

        const keepIds = new Set(enabled.map((p) => p.id));
        for (const [id, v] of visuals) {
            if (!keepIds.has(id)) {
                dropVisual(v, true);
                visuals.delete(id);
            }
        }

        shown = null;
        borders.clear();
        if (pickable !== null && (pickable === activeId || !keepIds.has(pickable))) pickable = null;
        const hot = dragging || hovered;
        for (const plane of enabled) {
            const active = plane.id === activeId;
            const g = gizmoGeometry(plane, box);
            let v = visuals.get(plane.id);
            if (!v || v.active !== active) {
                if (v) dropVisual(v, true);
                v = createPlaneVisual(active);
                visuals.set(plane.id, v);
            }

            const picking = plane.id === pickable;
            const color = !active ? (picking ? PLANE_PICK : PLANE_INACTIVE) : dragging ? DRAG : PLANE;
            const opacity = !active ? (picking ? FILL_OPACITY_PICK : FILL_OPACITY_INACTIVE) : hot ? FILL_OPACITY_HOT : FILL_OPACITY;
            if (v.quad !== null) {
                scene.setQuad(v.quad, NO_TEXTURE, g.planeMatrix, opacity, InstanceFlag.DepthOffset, color, active ? 11 : 10);
            } else if (v.fillFallback) {
                v.fillFallback.setMatrix(g.planeMatrix);
                v.fillFallback.setColor(color);
                v.fillFallback.setOpacity(opacity);
            }
            v.border.setMatrix(g.planeMatrix);
            v.border.setColor(color);

            if (active) shown = {plane, geometry: g, length: 0};
            else borders.set(plane.id, g);
        }

        if (shown) {
            const axis = gizmoAxisColors(shown.plane.normal);
            const color = dragging ? DRAG : hovered ? axis.hover : axis.idle;
            ensureHandle().parts.forEach((layer, i) => layer.setColor(handleParts[i].hub ? HUB : color));
        } else {
            hovered = false;
            if (!dragging) setCursor("");
        }
        place();
    };

    /** The arrow on screen when the pointer is on it: its middle and its tip. */
    const hitHandle = (clientX: number, clientY: number): {base: {x: number; y: number}; tip: {x: number; y: number}} | null => {
        if (!shown || !shown.length) return null;
        const {base: at, n} = shown.geometry;
        const base = scene.worldToClient(at);
        const tip = scene.worldToClient(add(at, n, shown.length));
        const tail = scene.worldToClient(add(at, n, -shown.length));
        if (!base || !tip || !tail) return null;
        return distanceToSegment({x: clientX, y: clientY}, tail, tip) <= GRAB_PX ? {base, tip} : null;
    };

    /** The inactive plane whose border is under the pointer, if the handle is not. */
    const hitBorder = (clientX: number, clientY: number): string | null => {
        if (!borders.size) return null;
        const planes = [...borders].map(([id, g]) => ({
            id,
            corners: ([[-1, -1], [1, -1], [1, 1], [-1, 1]] as const).map(([a, b]) =>
                scene.worldToClient(add(add(g.base, g.u, a * g.halfU), g.v, b * g.halfV))),
        }));
        return nearestPlaneBorder({x: clientX, y: clientY}, planes, GRAB_PX);
    };

    const onPointerMove = (e: PointerEvent): void => {
        if (dragging || e.buttons !== 0) return;
        const nextHover = hitHandle(e.clientX, e.clientY) !== null;
        const nextPickable = nextHover ? null : hitBorder(e.clientX, e.clientY);
        if (nextHover !== hovered || nextPickable !== pickable) {
            hovered = nextHover;
            pickable = nextPickable;
            setCursor(hovered ? "grab" : pickable ? "pointer" : "");
            sync();
        }
        // Other tools on the viewport set the cursor on every move too (the cell builder clears it where it
        // has nothing under the pointer), after this listener: put it back once they are done.
        if ((hovered || pickable) && !reassert) {
            reassert = requestAnimationFrame(() => {
                reassert = 0;
                if (!dragging && (hovered || pickable)) setCursor(hovered ? "grab" : "pointer");
            });
        }
    };
    const onPointerLeave = (): void => {
        if (!dragging && (hovered || pickable)) {
            hovered = false;
            pickable = null;
            setCursor("");
            sync();
        }
    };
    const onPointerUp = (): void => {
        if (!dragging) return;
        dragging = false;
        setCursor(hovered ? "grab" : "");
        sync();
    };
    if (input) {
        input.addEventListener("pointermove", onPointerMove);
        input.addEventListener("pointerleave", onPointerLeave);
        input.addEventListener("pointerup", onPointerUp);
        input.addEventListener("pointercancel", onPointerUp);
    }

    // A press on the handle takes the drag; any other press passes through to earlier interceptors or the camera.
    const before = scene.dragInterceptor;
    const intercept = (e: PointerEvent): ((move: PointerEvent) => void) | null => {
        if (e.button !== 0) return before?.(e) ?? null;
        const hit = hitHandle(e.clientX, e.clientY);
        if (!hit || !shown) {
            // A press on another plane's border makes that plane the one the handle is on, and is taken:
            // it does not also pick or turn the view.
            const picked = hitBorder(e.clientX, e.clientY);
            if (!picked) return before?.(e) ?? null;
            pickable = null;
            setCursor("");
            useSectionStore.getState().setActive(picked);
            return () => {};
        }
        const {plane, length} = shown;
        const from = {x: e.clientX, y: e.clientY};
        dragging = true;
        hovered = true;
        setCursor("grabbing");
        sync();
        // The plane keeps what is on its +normal side, at normal . x + constant = 0: moving it along the
        // normal by d lowers the constant by d.
        return (move) =>
            useSectionStore.getState().setConstant(plane.id, plane.constant - dragAlongArrow(move.clientX - from.x, move.clientY - from.y, hit.base, hit.tip, length));
    };
    scene.dragInterceptor = intercept;

    sync();
    const unsubscribe = useSectionStore.subscribe(sync);
    scene.onLoaded.add(sync);
    scene.onBeforeDraw.add(place);
    return () => {
        unsubscribe();
        scene.onLoaded.delete(sync);
        scene.onBeforeDraw.delete(place);
        if (input) {
            input.removeEventListener("pointermove", onPointerMove);
            input.removeEventListener("pointerleave", onPointerLeave);
            input.removeEventListener("pointerup", onPointerUp);
            input.removeEventListener("pointercancel", onPointerUp);
        }
        if (reassert) cancelAnimationFrame(reassert);
        setCursor("");
        if (scene.dragInterceptor === intercept) scene.dragInterceptor = before;
        dropAll(true);
    };
}
