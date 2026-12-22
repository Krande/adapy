// Pure maths for `sceneAnnotations.ts`'s own labels (grid lines/spacing, and anything else a
// plugin registers through `registerSceneAnnotations`): which labels to hide when their
// screen-space boxes overlap, and which principal axis (if any) the camera is currently looking
// along. No three.js here on purpose -- the same discipline `viewport/api/billboards.ts` keeps
// -- so the maths is node-testable without a renderer.
//
// Label SIZING itself is deliberately NOT here any more. An earlier round gave `sceneAnnotations
// .ts` its own hand-rolled `THREE.Sprite` + canvas-texture + distance-compensated world-height
// formula (`labelWorldHeight`, clamped at both ends) -- and it read differently from different
// distances and directions regardless: "zoom out a bit they get smaller, zoom out more they get
// larger" is exactly what clamping a distance-proportional size produces (constant mid-range,
// but either clamp flattens back to a FIXED world size, which shrinks or grows with distance
// like anything else in the scene), and "the Y labels are huge, the Z labels tiny" from the same
// Left view is the same formula read at two genuinely different distances (the two axes' own
// lines sit at different points, `gridOverlay.ts`'s own per-axis margins). adapy already HAS a
// label manager that gets this right, used for load markers and FEA number labels alike: the
// viewport's own billboard layer (`viewport/api/billboards.ts`'s `BillboardLayer`, reached
// through `ViewportApi.billboards(name)` / `SceneHandle.addLabels`) draws a `Billboard` with
// `sizing: "screen"` at a FIXED pixel height, on either renderer (three.js or the three.js-free
// one), clipped by section planes like any other overlay -- a genuinely constant screen size,
// not a world size compensated to read as one. `sceneAnnotations.ts` now draws every label
// through it instead of its own sprite; this module keeps only the two things the manager does
// NOT already do for a GROUP of labels: decide which of several overlapping ones to show
// (`declutterLabels`, by priority) and which principal axis the camera is close enough to be
// looking along (`detectViewAxis`, with hysteresis) -- `gridOverlay.ts`'s own view-plane mode.

/** The pixel height `sceneAnnotations.ts` draws a label with when its own `SceneAnnotationLine`
 *  never set one (an older plugin, or a direct call in a test) -- legible at a glance on both
 *  standard and high-DPI screens. `gridOverlay.ts` asks for its own two sizes directly (12 px
 *  lines, 11 px spacing figures) rather than taking this default. */
export const DEFAULT_LABEL_PIXEL_HEIGHT = 20;

/** A plain, frame-agnostic 3D vector -- `detectViewAxis`'s own input, never a `THREE.Vector3`:
 *  the one place that owns a real camera (`sceneAnnotations.ts`) hands in its forward direction
 *  as three numbers, same discipline as `DeclutterBox` below. */
export interface Vec3 {
    x: number;
    y: number;
    z: number;
}

export type ViewAxis = "x" | "y" | "z";

const AXIS_UNIT: Readonly<Record<ViewAxis, Vec3>> = {
    x: {x: 1, y: 0, z: 0},
    y: {x: 0, y: 1, z: 0},
    z: {x: 0, y: 0, z: 1},
};

function dot(a: Vec3, b: Vec3): number {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}

function length(v: Vec3): number {
    return Math.hypot(v.x, v.y, v.z);
}

/** The angle (degrees) a camera's own forward direction may drift from an axis it has not
 *  entered yet before `detectViewAxis` picks it up at all -- "within about 15 degrees" read as
 *  "comfortably inside 15", so a camera parked at exactly a standard view (0 degrees) is never
 *  on the edge of its own threshold. */
export const VIEW_AXIS_ENTER_DEG = 12;
/** The angle (degrees) a camera's own forward direction must drift PAST the axis it already
 *  reads as before `detectViewAxis` leaves it -- wider than `VIEW_AXIS_ENTER_DEG` on purpose
 *  (hysteresis): a camera orbiting right at the edge of the enter threshold would otherwise
 *  flip in and out of plane mode every frame ("must not flicker"), never settling on either
 *  side of a single boundary. */
export const VIEW_AXIS_LEAVE_DEG = 18;

/** Which principal axis (if any) a camera's own `forward` direction (the way it is looking,
 *  unit length or not -- normalised here) is currently close enough to be treated as looking
 *  ALONG, for `gridOverlay.ts`'s own view-plane mode: null in a genuinely oblique view (the
 *  existing on-the-structure-edges behaviour there).
 *
 *  Hysteresis, not a single threshold: `previous` (the axis the LAST call returned, or null) is
 *  kept as long as `forward` stays within `leaveDeg` of it; only once it drifts further than
 *  that does this look for a NEW axis to enter, and only commits to one within `enterDeg` of it
 *  (`enterDeg` < `leaveDeg`, so the two thresholds never fight over the same orbit position --
 *  "enter at 12, leave at 18" is this exact pair). A camera looking squarely down +Z or -Z reads
 *  the same ("z": this only ever asks "which axis", a structure's own near/far face is a
 *  SEPARATE, position-based question `gridOverlay.ts` answers for itself).
 *
 *  A degenerate `forward` (length ~0 -- a camera with no orientation yet) changes nothing:
 *  `previous` is returned unchanged, same as "nothing new to go on this frame". */
export function detectViewAxis(
    forward: Vec3,
    previous: ViewAxis | null,
    enterDeg: number = VIEW_AXIS_ENTER_DEG,
    leaveDeg: number = VIEW_AXIS_LEAVE_DEG,
): ViewAxis | null {
    const len = length(forward);
    if (!(len > 1e-9)) return previous;
    const f: Vec3 = {x: forward.x / len, y: forward.y / len, z: forward.z / len};
    const enterCos = Math.cos((enterDeg * Math.PI) / 180);
    const leaveCos = Math.cos((leaveDeg * Math.PI) / 180);
    if (previous) {
        const d = Math.abs(dot(f, AXIS_UNIT[previous]));
        if (d >= leaveCos) return previous;
    }
    let best: {axis: ViewAxis; d: number} | null = null;
    for (const axis of ["x", "y", "z"] as const) {
        const d = Math.abs(dot(f, AXIS_UNIT[axis]));
        if (!best || d > best.d) best = {axis, d};
    }
    return best && best.d >= enterCos ? best.axis : null;
}

/** One label's screen-space footprint for the declutter pass: `x`/`y` its projected centre and
 *  `halfW`/`halfH` its projected half-extents, in any consistent unit (`sceneAnnotations.ts`
 *  uses NDC); `priority` says which to keep when two clash (higher wins). */
export interface DeclutterBox {
    id: string;
    x: number;
    y: number;
    halfW: number;
    halfH: number;
    priority: number;
}

function overlaps(a: DeclutterBox, b: DeclutterBox): boolean {
    return Math.abs(a.x - b.x) < a.halfW + b.halfW && Math.abs(a.y - b.y) < a.halfH + b.halfH;
}

/** The default run of this many same-priority, mutually-overlapping labels keeps one in every
 *  three (a dense row of grid-spacing figures, say) instead of collapsing to a single survivor. */
export const DEFAULT_KEEP_EVERY_NTH = 3;

/**
 * Which of `boxes` to HIDE so that no two visible ones overlap on screen, preferring to keep the
 * higher-priority one of any clashing pair (grid line names over spacing figures: spacing passes
 * a lower `priority`, so it is the one dropped where the two would cover the same spot) -- and,
 * among same-priority labels that still clash with EACH OTHER once that is settled (a long,
 * evenly spaced row along one axis), keeping every `keepEveryNth` one rather than hiding the
 * whole run down to its first survivor.
 *
 * `boxes` is read in the order given for the "every Nth" count within a tier -- callers already
 * hand it in a sensible reading order (along the axis a grid's own lines run). Stable: a box that
 * does not clash with anything already kept is always kept.
 */
export function declutterLabels(boxes: readonly DeclutterBox[], keepEveryNth: number = DEFAULT_KEEP_EVERY_NTH): ReadonlySet<string> {
    const hidden = new Set<string>();
    const order = boxes.map((b, i) => ({b, i})).sort((p, q) => q.b.priority - p.b.priority || p.i - q.i);
    const kept: DeclutterBox[] = [];
    let tierStart = 0;
    for (let k = 0; k < order.length; k++) {
        const {b} = order[k];
        if (k === 0 || order[k].b.priority !== order[k - 1].b.priority) tierStart = k;
        if (kept.some((o) => o.priority > b.priority && overlaps(o, b))) {
            hidden.add(b.id);
            continue;
        }
        const clashesOwnTier = kept.some((o) => o.priority === b.priority && overlaps(o, b));
        if (clashesOwnTier && (k - tierStart) % keepEveryNth !== 0) {
            hidden.add(b.id);
            continue;
        }
        kept.push(b);
    }
    return hidden;
}
