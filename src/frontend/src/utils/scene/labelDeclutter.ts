// Pure maths for `sceneAnnotations.ts`'s own labels (grid lines/spacing, and anything else a
// plugin registers through `registerSceneAnnotations`): how big a label's sprite should be at a
// given camera distance, and which labels to hide when their screen-space boxes overlap. No
// three.js here on purpose -- the same discipline `viewport/api/billboards.ts` keeps -- so the
// maths is node-testable without a renderer, and `sceneAnnotations.ts` is the one place that
// turns a real camera and real sprites into the plain numbers these functions take.

/** The label's world-space HEIGHT at `distance` from the camera: proportional to distance (so,
 *  with the sprite's own `sizeAttenuation` on, its SCREEN size stays roughly constant across the
 *  "normal" viewing range `[min, max]` covers), clamped at both ends --
 *
 *  - below `min`: a close-up label never shrinks to an unreadably small world size.
 *  - above `max`: once the proportional size would exceed it, the world size is capped, so a
 *    camera that keeps pulling back makes the label's SCREEN size keep shrinking too -- it does
 *    not hold a constant pixel size forever the way the previous `sizeAttenuation: false` sprite
 *    did (the cause of G5's "labels overlap when we zoom out": a constant pixel size covers more
 *    and more of the shrinking screen gap between neighbours as the camera pulls back). "Even if
 *    they get very small when zoomed out a lot" is the accepted trade-off for that.
 */
export function labelWorldHeight(distance: number, opts: {factor: number; min: number; max: number}): number {
    const proportional = Math.max(0, distance) * opts.factor;
    return Math.min(opts.max, Math.max(opts.min, proportional));
}

/** The defaults `sceneAnnotations.ts` draws grid/dimension labels with -- tuned for a structure
 *  sized tens of metres, a label a few tenths of a metre tall at a normal viewing distance. */
export const DEFAULT_LABEL_HEIGHT_OPTS: {factor: number; min: number; max: number} = {
    factor: 0.022,
    min: 0.12,
    max: 1.6,
};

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
