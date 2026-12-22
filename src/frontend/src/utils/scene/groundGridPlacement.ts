// Where the ground grid lies: under the body of what is loaded (no three.js, no DOM).
//
// The scene frame puts the FIRST model near the origin and every later one beside it, so the plane
// through the origin is under the first model only: the rest of a project can reach far below it. The
// grid therefore follows the models. It lies under their body as the scene-extents detector finds it
// (utils/scene/sceneExtents), so geometry stray from the model does not pull it away; extents the user
// has set by hand are taken instead. During a bulk load it stays where it is and is placed once, when
// the load is over.
import {useBulkLoadStore} from "@/state/bulkLoadStore";
import {useGroundGridStore} from "@/state/groundGridStore";
import {useSceneExtentsStore} from "@/state/sceneExtentsStore";
import {GROUND_GRID} from "@/viewport/api/groundGrid";
import {GROUND_CLEARANCE, type Vec3} from "@/viewport/api/sceneFrame";

import {boxesTouch, detectExtents, type Box6} from "./sceneExtents";

/** The part of the objects inside `extents`: the union of those that touch it, cut to it. */
function bodyWithin(boxes: ArrayLike<number>, extents: Box6): Box6 | null {
    const b = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
    for (let o = 0; o + 5 < boxes.length; o += 6) {
        if (!(boxes[o] <= boxes[o + 3]) || !boxesTouch(boxes, o, extents, 0)) continue;
        for (let a = 0; a < 3; a++) {
            b[a] = Math.min(b[a], Math.max(boxes[o + a], extents[a]));
            b[a + 3] = Math.max(b[a + 3], Math.min(boxes[o + 3 + a], extents[a + 3]));
        }
    }
    return b[0] <= b[3] ? [b[0], b[1], b[2], b[3], b[4], b[5]] : null;
}

export interface GridUnder {
    /** Six numbers per object (min xyz, max xyz), in the scene. */
    boxes: ArrayLike<number>;
    /** The box of everything loaded, for content that has no objects (a result mesh); null for none. */
    bounds: Box6 | null;
    /** Extents the user set by hand; null to detect the body. */
    extents: Box6 | null;
    zIsUp: boolean;
}

/** The grid's centre: under the middle of the body, on a whole cell so its lines stay on whole
 *  coordinates, and below its bottom by the gap the scene frame leaves under a model. The origin
 *  when nothing is loaded. */
export function groundGridCentre({boxes, bounds, extents, zIsUp}: GridUnder): Vec3 {
    const body = (extents ? bodyWithin(boxes, extents) : null) ?? detectExtents(boxes).body ?? bounds;
    if (!body) return [0, 0, 0];
    const cell = GROUND_GRID.size / GROUND_GRID.divisions;
    const up = zIsUp ? 2 : 1;
    const at: Vec3 = [0, 0, 0];
    // `+ 0`: never a negative zero.
    for (let a = 0; a < 3; a++) at[a] = Math.round((body[a] + body[a + 3]) / 2 / cell) * cell + 0;
    at[up] = body[up] - (body[up + 3] - body[up]) * GROUND_CLEARANCE;
    return at;
}

/** A viewport's side of it. */
export interface GroundGridHost {
    objectBoxes(): ArrayLike<number>;
    bounds(): Box6 | null;
    zIsUp: boolean;
    place(centre: Vec3): void;
    /** Calls `listener` whenever models came or went; returns the unsubscribe. */
    onModels(listener: () => void): () => void;
}

/** Keep the ground grid under the models of `host`. Returns the release. */
export function bindGroundGrid(host: GroundGridHost): () => void {
    let frame = 0;
    // What it was last placed for is out of date: placed when shown, and once a bulk load is over.
    let stale = true;
    const run = (): void => {
        frame = 0;
        if (!stale || useBulkLoadStore.getState().active || !useGroundGridStore.getState().visible) return;
        stale = false;
        const e = useSceneExtentsStore.getState();
        host.place(
            groundGridCentre({boxes: host.objectBoxes(), bounds: host.bounds(), extents: e.enabled && !e.auto ? e.box : null, zIsUp: host.zIsUp}),
        );
    };
    // One pass per animation frame, however many models came in it.
    const schedule = (): void => {
        if (!frame) frame = requestAnimationFrame(run);
    };
    const changed = (): void => {
        stale = true;
        schedule();
    };
    const releases = [
        host.onModels(changed),
        useBulkLoadStore.subscribe((s, p) => {
            if (p.active && !s.active) schedule();
        }),
        useGroundGridStore.subscribe((s, p) => {
            if (s.visible && !p.visible) schedule();
        }),
        useSceneExtentsStore.subscribe((s, p) => {
            const own = s.enabled && !s.auto ? s.box : null;
            const before = p.enabled && !p.auto ? p.box : null;
            if (own !== before) changed();
        }),
    ];
    schedule();
    return () => {
        for (const release of releases) release();
        if (frame) cancelAnimationFrame(frame);
        frame = 0;
    };
}
