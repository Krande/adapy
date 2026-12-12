// The section plane's visual and 3D drag handle on the three.js-free WebGPU viewport:
// translucent tinted section plane fill fitted to the model bounds, crisp CAD border and corner
// brackets, and a shaded 3D shaft + cone arrowhead + beveled base grip collar with hover/drag
// feedback. The planes themselves live in state/sectionStore (shared with the three.js viewport).
// No three.js here.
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

/** Linear RGB palette (chosen for clear legibility on both dark and light backgrounds). */
const PLANE_FILL_ACTIVE: V3 = [0.12, 0.44, 0.96];
const PLANE_FILL_HOVER: V3 = [0.22, 0.56, 1.0];
const PLANE_FILL_DRAG: V3 = [0.95, 0.66, 0.10];
const PLANE_FILL_INACTIVE: V3 = [0.18, 0.44, 0.88];

const BORDER_ACTIVE: V3 = [0.18, 0.50, 0.98];
const BORDER_HOVER: V3 = [0.34, 0.66, 1.0];
const BORDER_DRAG: V3 = [0.96, 0.72, 0.14];
const BORDER_INACTIVE: V3 = [0.24, 0.48, 0.82];

const BRACKET_ACTIVE: V3 = [0.36, 0.72, 1.0];
const BRACKET_HOVER: V3 = [0.56, 0.84, 1.0];
const BRACKET_DRAG: V3 = [1.0, 0.84, 0.28];

const COLLAR_IDLE: V3 = [0.84, 0.88, 0.93];
const COLLAR_HOVER: V3 = [0.96, 0.98, 1.0];
const COLLAR_DRAG: V3 = [1.0, 0.90, 0.45];

const HANDLE_DRAG: V3 = [1.0, 0.72, 0.08];

const FILL_OPACITY_ACTIVE = 0.14;
const FILL_OPACITY_HOVER = 0.21;
const FILL_OPACITY_DRAG = 0.22;
const FILL_OPACITY_INACTIVE = 0.07;

/** A pointer this close to the handle shaft/collar, in CSS pixels, highlights or grabs the drag. */
const GRAB_PX = 18;

/** Axis-coded linear RGB for the 3D drag handle: X red, Y green, Z blue, oblique cyan. */
export function gizmoAxisColors(normal: readonly [number, number, number]): {idle: V3; hover: V3} {
    const n = unit([normal[0], normal[1], normal[2]]);
    if (Math.abs(n[0]) > 0.85) return {idle: [0.88, 0.14, 0.14], hover: [1.0, 0.34, 0.24]};
    if (Math.abs(n[1]) > 0.85) return {idle: [0.10, 0.68, 0.26], hover: [0.24, 0.88, 0.40]};
    if (Math.abs(n[2]) > 0.85) return {idle: [0.12, 0.44, 0.96], hover: [0.28, 0.62, 1.0]};
    return {idle: [0.06, 0.62, 0.78], hover: [0.20, 0.82, 0.96]};
}

export interface GizmoGeometry {
    outline: Float32Array;
    brackets: Float32Array;
    arrow: Float32Array;
    base: V3;
    tip: V3;
    length: number;
    halfU: number;
    halfV: number;
    u: V3;
    v: V3;
    n: V3;
    /** Column-major 4x4 placing the unit square [-0.5, 0.5]^2 x {0} onto the fitted section plane. */
    planeMatrix: Float32Array;
    /** Column-major 4x4 placing the unit local +Z handle at `base` along `n` scaled by `length`. */
    handleMatrix: Float32Array;
}

export interface GizmoMesh {
    positions: Float32Array;
    normals: Float32Array;
    indices: Uint32Array;
}

/** What the gizmo draws for `plane` around a model box: tightly fitted plane frame, corner brackets,
 *  placement matrices for the translucent quad and 3D drag handle, and the drag segment ends. */
export function gizmoGeometry(plane: Pick<SectionPlane, "normal" | "constant">, box: readonly number[]): GizmoGeometry {
    const n = unit([plane.normal[0], plane.normal[1], plane.normal[2]]);
    const centre: V3 = [(box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2];
    const extents: V3 = [(box[3] - box[0]) / 2, (box[4] - box[1]) / 2, (box[5] - box[2]) / 2];
    const diagonal = Math.hypot(box[3] - box[0], box[4] - box[1], box[5] - box[2]) || 1;
    // The model's centre, projected onto the plane.
    const base = add(centre, n, -(dot(n, centre) + plane.constant));
    const u = unit(cross(n, Math.abs(n[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0]));
    const v = cross(n, u);

    // Project the AABB onto (u, v) and add a sleek proportional margin so the section plane hugs the
    // model cleanly without inflating scene bounds.
    const projU = Math.abs(u[0]) * extents[0] + Math.abs(u[1]) * extents[1] + Math.abs(u[2]) * extents[2];
    const projV = Math.abs(v[0]) * extents[0] + Math.abs(v[1]) * extents[1] + Math.abs(v[2]) * extents[2];
    const pad = Math.max(diagonal * 0.06, 0.05);
    const minHalf = Math.max(diagonal * 0.12, 0.1);
    const halfU = Math.max(projU + pad, minHalf);
    const halfV = Math.max(projV + pad, minHalf);

    const corners: V3[] = [
        add(add(base, u, -halfU), v, -halfV),
        add(add(base, u, halfU), v, -halfV),
        add(add(base, u, halfU), v, halfV),
        add(add(base, u, -halfU), v, halfV),
    ];
    const outline = new Float32Array(corners.flatMap((c, i) => [...c, ...corners[(i + 1) % 4]]));

    // Crisp L-shaped CAD corner brackets at all four corners.
    const arm = Math.min(halfU, halfV) * 0.18;
    const bracketPts: number[] = [];
    const cornerSigns: readonly [number, number][] = [[-1, -1], [1, -1], [1, 1], [-1, 1]];
    for (let i = 0; i < 4; i++) {
        const [su, sv] = cornerSigns[i];
        const c = corners[i];
        const alongU = add(c, u, -su * arm);
        const alongV = add(c, v, -sv * arm);
        bracketPts.push(...c, ...alongU, ...c, ...alongV);
    }
    const brackets = new Float32Array(bracketPts);

    const length = diagonal * 0.18;
    const tip = add(base, n, length);
    const head = length * 0.22;
    const barbs = [u, [-u[0], -u[1], -u[2]] as V3].map((side) => add(add(tip, n, -head), side, head * 0.5));
    const arrow = new Float32Array([...base, ...tip, ...tip, ...barbs[0], ...tip, ...barbs[1]]);

    const planeMatrix = new Float32Array([
        u[0] * (2 * halfU), u[1] * (2 * halfU), u[2] * (2 * halfU), 0,
        v[0] * (2 * halfV), v[1] * (2 * halfV), v[2] * (2 * halfV), 0,
        n[0], n[1], n[2], 0,
        base[0], base[1], base[2], 1,
    ]);
    const handleMatrix = new Float32Array([
        u[0] * length, u[1] * length, u[2] * length, 0,
        v[0] * length, v[1] * length, v[2] * length, 0,
        n[0] * length, n[1] * length, n[2] * length, 0,
        base[0], base[1], base[2], 1,
    ]);
    return {outline, brackets, arrow, base, tip, length, halfU, halfV, u, v, n, planeMatrix, handleMatrix};
}

/** Build a shaded 3D CAD drag handle in local space (axis along +Z, origin at the section plane, tip at z = 1):
 *  `arrow` is the axis-colored cylindrical shaft, conical arrowhead (with closed base), and short rear anchor
 *  nub; `collar` is the brushed-metal beveled grip flange seated on the plane for dark/light contrast. */
export function buildGizmoHandleMesh(radialSegments = 20): {arrow: GizmoMesh; collar: GizmoMesh} {
    const segs = Math.max(8, Math.floor(radialSegments));

    const makeBuilder = () => {
        const pos: number[] = [];
        const norm: number[] = [];
        const idx: number[] = [];
        const pushVert = (x: number, y: number, z: number, nx: number, ny: number, nz: number): number => {
            const id = pos.length / 3;
            pos.push(x, y, z);
            const l = Math.hypot(nx, ny, nz) || 1;
            norm.push(nx / l, ny / l, nz / l);
            return id;
        };
        /** Add a revolved frustum band from (r0, z0) to (r1, z1) with outward smooth normals. */
        const addBand = (r0: number, z0: number, r1: number, z1: number): void => {
            const dz = z1 - z0;
            const dr = r0 - r1;
            const slopeLen = Math.hypot(dz, dr) || 1;
            const nr = dz / slopeLen;
            const nz = dr / slopeLen;
            const start = pos.length / 3;
            for (let i = 0; i <= segs; i++) {
                const a = (i / segs) * Math.PI * 2;
                const c = Math.cos(a), s = Math.sin(a);
                pushVert(c * r0, s * r0, z0, c * nr, s * nr, nz);
                pushVert(c * r1, s * r1, z1, c * nr, s * nr, nz);
            }
            for (let i = 0; i < segs; i++) {
                const a = start + i * 2;
                const b = a + 1;
                const c = a + 2;
                const d = a + 3;
                idx.push(a, c, b, b, c, d);
            }
        };
        /** Add a flat cap disc at z facing +Z (`sign > 0`) or -Z (`sign < 0`). */
        const addDisc = (r: number, z: number, sign: 1 | -1): void => {
            const center = pushVert(0, 0, z, 0, 0, sign);
            const ringStart = pos.length / 3;
            for (let i = 0; i <= segs; i++) {
                const a = (i / segs) * Math.PI * 2;
                pushVert(Math.cos(a) * r, Math.sin(a) * r, z, 0, 0, sign);
            }
            for (let i = 0; i < segs; i++) {
                if (sign > 0) idx.push(center, ringStart + i, ringStart + i + 1);
                else idx.push(center, ringStart + i + 1, ringStart + i);
            }
        };
        /** Add an annular ring at z between rInner and rOuter facing +Z or -Z. */
        const addAnnulus = (rInner: number, rOuter: number, z: number, sign: 1 | -1): void => {
            const start = pos.length / 3;
            for (let i = 0; i <= segs; i++) {
                const a = (i / segs) * Math.PI * 2;
                const c = Math.cos(a), s = Math.sin(a);
                pushVert(c * rInner, s * rInner, z, 0, 0, sign);
                pushVert(c * rOuter, s * rOuter, z, 0, 0, sign);
            }
            for (let i = 0; i < segs; i++) {
                const a = start + i * 2;
                const b = a + 1;
                const c = a + 2;
                const d = a + 3;
                if (sign > 0) idx.push(a, b, c, b, d, c);
                else idx.push(a, c, b, b, c, d);
            }
        };
        /** Add a cone from base (rBase, zBase) to apex (0, zTip) with smooth conical normals. */
        const addCone = (rBase: number, zBase: number, zTip: number): void => {
            const h = zTip - zBase;
            const l = Math.hypot(rBase, h) || 1;
            const nr = h / l;
            const nz = rBase / l;
            const start = pos.length / 3;
            for (let i = 0; i < segs; i++) {
                const a0 = (i / segs) * Math.PI * 2;
                const a1 = ((i + 1) / segs) * Math.PI * 2;
                const am = (a0 + a1) * 0.5;
                const c0 = Math.cos(a0), s0 = Math.sin(a0);
                const c1 = Math.cos(a1), s1 = Math.sin(a1);
                const cm = Math.cos(am), sm = Math.sin(am);
                const v0 = pushVert(c0 * rBase, s0 * rBase, zBase, c0 * nr, s0 * nr, nz);
                const v1 = pushVert(c1 * rBase, s1 * rBase, zBase, c1 * nr, s1 * nr, nz);
                const vt = pushVert(0, 0, zTip, cm * nr, sm * nr, nz);
                idx.push(v0, v1, vt);
            }
            void start;
        };
        const build = (): GizmoMesh => ({
            positions: new Float32Array(pos),
            normals: new Float32Array(norm),
            indices: new Uint32Array(idx),
        });
        return {addBand, addDisc, addAnnulus, addCone, build};
    };

    // Main axis-colored arrow: rear anchor nub (-0.12..0), shaft (0.05..0.64), cone head (0.64..1.0).
    const arrow = makeBuilder();
    arrow.addDisc(0.036, -0.12, -1);
    arrow.addBand(0.036, -0.12, 0.036, -0.02);
    arrow.addBand(0.048, 0.05, 0.048, 0.64);
    arrow.addAnnulus(0.048, 0.135, 0.64, -1);
    arrow.addCone(0.135, 0.64, 1.0);

    // High-contrast beveled base collar seated on z = 0 (-0.025..0.055).
    const collar = makeBuilder();
    collar.addDisc(0.105, -0.025, -1);
    collar.addBand(0.105, -0.025, 0.12, -0.005);
    collar.addBand(0.12, -0.005, 0.12, 0.035);
    collar.addBand(0.12, 0.035, 0.095, 0.055);
    collar.addDisc(0.095, 0.055, 1);

    return {arrow: arrow.build(), collar: collar.build()};
}

/** Unit-square local-space line segments for the plane outline (mapped by `planeMatrix`). */
const UNIT_OUTLINE = new Float32Array([
    -0.5, -0.5, 0, 0.5, -0.5, 0,
    0.5, -0.5, 0, 0.5, 0.5, 0,
    0.5, 0.5, 0, -0.5, 0.5, 0,
    -0.5, 0.5, 0, -0.5, -0.5, 0,
]);
const UNIT_OUTLINE_IDX = new Uint32Array([0, 1, 2, 3, 4, 5, 6, 7]);
const BRACKET_IDX = new Uint32Array([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]);

/** Unit-square fallback triangle quad (used only when the WASM build lacks `addQuad`). */
const UNIT_QUAD_POS = new Float32Array([
    -0.5, -0.5, 0,
    0.5, -0.5, 0,
    0.5, 0.5, 0,
    -0.5, 0.5, 0,
]);
const UNIT_QUAD_IDX = new Uint32Array([0, 1, 2, 0, 2, 3]);

/** Local-space L-shaped corner brackets whose world arm lengths stay equal along U and V. */
function localCornerBrackets(halfU: number, halfV: number): Float32Array {
    const arm = Math.min(halfU, halfV) * 0.18;
    const du = Math.min(0.45, arm / (2 * halfU));
    const dv = Math.min(0.45, arm / (2 * halfV));
    const pts: number[] = [];
    for (const [sx, sy] of [[-1, -1], [1, -1], [1, 1], [-1, 1]] as const) {
        const cx = sx * 0.5, cy = sy * 0.5;
        pts.push(cx, cy, 0, cx - sx * du, cy, 0);
        pts.push(cx, cy, 0, cx, cy - sy * dv, 0);
    }
    return new Float32Array(pts);
}

/** How far along the arrow (in world units) a pointer move of (dx, dy) pixels is, for an arrow that
 *  spans `base` to `tip` on screen and `length` in the world. */
export function dragAlongArrow(dx: number, dy: number, base: {x: number; y: number}, tip: {x: number; y: number}, length: number): number {
    const ax = tip.x - base.x, ay = tip.y - base.y;
    const squared = ax * ax + ay * ay;
    // An arrow seen end-on has no direction on screen to drag along.
    return squared < 1 ? 0 : ((dx * ax + dy * ay) / squared) * length;
}

function distanceToSegment(p: {x: number; y: number}, a: {x: number; y: number}, b: {x: number; y: number}): number {
    const abx = b.x - a.x, aby = b.y - a.y;
    const t = Math.max(0, Math.min(1, ((p.x - a.x) * abx + (p.y - a.y) * aby) / (abx * abx + aby * aby || 1)));
    return Math.hypot(p.x - (a.x + abx * t), p.y - (a.y + aby * t));
}

interface PlaneVisual {
    id: string;
    active: boolean;
    quad: number | null;
    fillFallback: NativeResultLayer | null;
    border: NativeResultLayer;
    brackets: NativeResultLayer | null;
    aspectKey: string;
}

interface HandleVisual {
    arrow: NativeResultLayer;
    collar: NativeResultLayer;
}

/** Show and drive the section plane visuals and 3D drag gizmo on `scene` until the returned cleanup runs. */
export function bindSectionGizmo(scene: NativeScene): () => void {
    const handleMeshes = buildGizmoHandleMesh(20);
    const visuals = new Map<string, PlaneVisual>();
    let handle: HandleVisual | null = null;
    let shown: {plane: SectionPlane; base: V3; tip: V3; length: number} | null = null;
    let hovered = false;
    let dragging = false;
    let epoch = scene.sceneEpoch;
    let prevCursor = "";
    let cursorApplied = false;

    const input = scene.elements?.input ?? null;

    const setCursor = (value: "" | "grab" | "grabbing"): void => {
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
        v.brackets?.remove();
        v.brackets = null;
    };

    const dropAll = (releaseQuads: boolean): void => {
        for (const v of visuals.values()) dropVisual(v, releaseQuads);
        visuals.clear();
        if (handle) {
            handle.arrow.remove();
            handle.collar.remove();
            handle = null;
        }
        shown = null;
    };

    const ensureHandle = (): HandleVisual => {
        if (handle) return handle;
        const arrow = scene.createResultLayer({
            topology: "triangles",
            positions: handleMeshes.arrow.positions,
            indices: handleMeshes.arrow.indices,
            color: [1, 0, 0],
            overlay: {
                onTop: true,
                clipped: false,
                lit: {metalness: 0.15, roughness: 0.32},
                normals: handleMeshes.arrow.normals,
                renderOrder: 201,
            },
        });
        const collar = scene.createResultLayer({
            topology: "triangles",
            positions: handleMeshes.collar.positions,
            indices: handleMeshes.collar.indices,
            color: COLLAR_IDLE,
            overlay: {
                onTop: true,
                clipped: false,
                lit: {metalness: 0.25, roughness: 0.35},
                normals: handleMeshes.collar.normals,
                renderOrder: 200,
            },
        });
        handle = {arrow, collar};
        return handle;
    };

    const createPlaneVisual = (id: string, active: boolean, g: GizmoGeometry): PlaneVisual => {
        let quad: number | null = null;
        let fillFallback: NativeResultLayer | null = null;
        if (scene.drawsQuads) {
            quad = scene.addQuad();
        } else {
            fillFallback = scene.createResultLayer({
                topology: "triangles",
                positions: UNIT_QUAD_POS,
                indices: UNIT_QUAD_IDX,
                color: active ? PLANE_FILL_ACTIVE : PLANE_FILL_INACTIVE,
                opacity: active ? FILL_OPACITY_ACTIVE : FILL_OPACITY_INACTIVE,
                overlay: {clipped: false, depthWrite: false, renderOrder: 10},
            });
        }
        const border = scene.createResultLayer({
            topology: "lines",
            positions: UNIT_OUTLINE,
            indices: UNIT_OUTLINE_IDX,
            color: active ? BORDER_ACTIVE : BORDER_INACTIVE,
            sizePx: active ? 1.5 : 1,
            overlay: {onTop: true, clipped: false, renderOrder: 110},
        });
        const brackets = active
            ? scene.createResultLayer({
                topology: "lines",
                positions: localCornerBrackets(g.halfU, g.halfV),
                indices: BRACKET_IDX,
                color: BRACKET_ACTIVE,
                sizePx: 2.5,
                overlay: {onTop: true, clipped: false, renderOrder: 111},
            })
            : null;
        return {
            id,
            active,
            quad,
            fillFallback,
            border,
            brackets,
            aspectKey: `${g.halfU.toFixed(3)}:${g.halfV.toFixed(3)}`,
        };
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

        let activeShown: {plane: SectionPlane; base: V3; tip: V3; length: number} | null = null;
        let activeGeom: GizmoGeometry | null = null;

        for (const plane of enabled) {
            const active = plane.id === activeId;
            const g = gizmoGeometry(plane, box);
            const aspectKey = `${g.halfU.toFixed(3)}:${g.halfV.toFixed(3)}`;
            let v = visuals.get(plane.id);
            if (!v || v.active !== active || (active && v.aspectKey !== aspectKey)) {
                if (v) dropVisual(v, true);
                v = createPlaneVisual(plane.id, active, g);
                visuals.set(plane.id, v);
            }

            const fillColor = active
                ? (dragging ? PLANE_FILL_DRAG : hovered ? PLANE_FILL_HOVER : PLANE_FILL_ACTIVE)
                : PLANE_FILL_INACTIVE;
            const fillOpacity = active
                ? (dragging ? FILL_OPACITY_DRAG : hovered ? FILL_OPACITY_HOVER : FILL_OPACITY_ACTIVE)
                : FILL_OPACITY_INACTIVE;
            const borderColor = active
                ? (dragging ? BORDER_DRAG : hovered ? BORDER_HOVER : BORDER_ACTIVE)
                : BORDER_INACTIVE;
            const bracketColor = dragging ? BRACKET_DRAG : hovered ? BRACKET_HOVER : BRACKET_ACTIVE;

            if (v.quad !== null) {
                scene.setQuad(v.quad, NO_TEXTURE, g.planeMatrix, fillOpacity, InstanceFlag.DepthOffset, fillColor, active ? 11 : 10);
            } else if (v.fillFallback) {
                v.fillFallback.setMatrix(g.planeMatrix);
                v.fillFallback.setColor(fillColor);
                v.fillFallback.setOpacity(fillOpacity);
            }
            v.border.setMatrix(g.planeMatrix);
            v.border.setColor(borderColor);
            if (v.brackets) {
                v.brackets.setMatrix(g.planeMatrix);
                v.brackets.setColor(bracketColor);
            }

            if (active) {
                activeShown = {plane, base: g.base, tip: g.tip, length: g.length};
                activeGeom = g;
            }
        }

        shown = activeShown;
        if (activeShown && activeGeom) {
            const h = ensureHandle();
            const axisColors = gizmoAxisColors(activeShown.plane.normal);
            h.arrow.setMatrix(activeGeom.handleMatrix);
            h.arrow.setColor(dragging ? HANDLE_DRAG : hovered ? axisColors.hover : axisColors.idle);
            h.arrow.setVisible(true);
            h.collar.setMatrix(activeGeom.handleMatrix);
            h.collar.setColor(dragging ? COLLAR_DRAG : hovered ? COLLAR_HOVER : COLLAR_IDLE);
            h.collar.setVisible(true);
        } else if (handle) {
            handle.arrow.setVisible(false);
            handle.collar.setVisible(false);
            hovered = false;
            if (!dragging) setCursor("");
        }
    };

    const hitHandle = (clientX: number, clientY: number): {base: {x: number; y: number}; tip: {x: number; y: number}} | null => {
        if (!shown) return null;
        const base = scene.worldToClient(shown.base);
        const tip = scene.worldToClient(shown.tip);
        if (!base || !tip) return null;
        const p = {x: clientX, y: clientY};
        const distSeg = distanceToSegment(p, base, tip);
        const distBase = Math.hypot(p.x - base.x, p.y - base.y);
        return Math.min(distSeg, distBase) <= GRAB_PX ? {base, tip} : null;
    };

    const onPointerMove = (e: PointerEvent): void => {
        if (dragging || e.buttons !== 0) return;
        const nextHover = hitHandle(e.clientX, e.clientY) !== null;
        if (nextHover !== hovered) {
            hovered = nextHover;
            setCursor(hovered ? "grab" : "");
            sync();
        }
    };
    const onPointerLeave = (): void => {
        if (!dragging && hovered) {
            hovered = false;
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
        if (!shown || e.button !== 0) return before?.(e) ?? null;
        const hit = hitHandle(e.clientX, e.clientY);
        if (!hit) return before?.(e) ?? null;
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
    return () => {
        unsubscribe();
        scene.onLoaded.delete(sync);
        if (input) {
            input.removeEventListener("pointermove", onPointerMove);
            input.removeEventListener("pointerleave", onPointerLeave);
            input.removeEventListener("pointerup", onPointerUp);
            input.removeEventListener("pointercancel", onPointerUp);
        }
        setCursor("");
        if (scene.dragInterceptor === intercept) scene.dragInterceptor = before;
        dropAll(true);
    };
}
