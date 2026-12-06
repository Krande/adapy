// Small geometry helpers for what the partition mode draws over the model. Pure.

import type { Vec3 } from "@/topo/ref";

/** The `n - 1` interior division points of a polyline (3 floats per point), by length: where an
 *  edge seed of `n` divisions puts its ticks. */
export function pointsAlong(poly: ArrayLike<number>, n: number): Vec3[] {
  const segs: number[] = [];
  let total = 0;
  for (let i = 0; i + 5 < poly.length; i += 3) {
    const d = Math.hypot(poly[i + 3] - poly[i], poly[i + 4] - poly[i + 1], poly[i + 5] - poly[i + 2]);
    segs.push(d);
    total += d;
  }
  const out: Vec3[] = [];
  for (let k = 1; k < n; k++) {
    let target = (total * k) / n;
    for (let s = 0; s < segs.length; s++) {
      if (target <= segs[s] || s === segs.length - 1) {
        const t = segs[s] > 0 ? Math.min(1, target / segs[s]) : 0;
        const i = s * 3;
        out.push([poly[i] + (poly[i + 3] - poly[i]) * t, poly[i + 1] + (poly[i + 4] - poly[i + 1]) * t, poly[i + 2] + (poly[i + 5] - poly[i + 2]) * t]);
        break;
      }
      target -= segs[s];
    }
  }
  return out;
}
