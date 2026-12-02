/**
 * Mirror PREVIEW — what the open Mirror panel shows before Apply: the plane's computed position
 * and where each targeted item (the explicit selection plus a mirrored space's own equipment and
 * openings, `mirrorSlice.ts`'s `mirrorSelection`) would land. Built from the same pure geometry
 * (`utils/cellbuilder/mirror.ts`) `applyMirror` itself uses, so the preview never drifts from
 * what Apply actually does. Pure -- no store, no scene; `CellBuilderMirrorPanel.tsx` is the only
 * caller today, as a live numeric readout (a 3D ghost would need this data too, unchanged).
 */

import type {BuilderCell} from "@/state/cellbuilder/types";
import type {MirrorDraft} from "@/state/cellbuilder/mirrorSlice";
import {mirrorBox, mirrorPlanePosition, unionBounds} from "@/utils/cellbuilder/mirror";
import type {Vec3} from "@/utils/cellbuilder/snap";

export interface MirrorPreviewItem {
  id: string;
  name: string;
  kind: BuilderCell["kind"];
  origin: Vec3;
  size: Vec3;
}

export interface MirrorPreview {
  axis: 0 | 1 | 2;
  planePosition: number;
  items: MirrorPreviewItem[];
}

/** The mirror plane's position and every targeted item's mirrored box, for `draft` over
 * `selected` (already expanded with its riders) -- `null` for nothing to mirror. */
export function mirrorPreview(selected: readonly BuilderCell[], draft: MirrorDraft, gridStep: number): MirrorPreview | null {
  if (!selected.length) return null;
  const bounds = unionBounds(selected);
  const planePosition = mirrorPlanePosition(bounds, draft.axis, draft.planeMode, draft.offset, gridStep);
  const items = selected.map((c) => {
    const box = mirrorBox(c, draft.axis, planePosition);
    return {id: c.id, name: c.name, kind: c.kind, origin: box.origin, size: box.size};
  });
  return {axis: draft.axis, planePosition, items};
}
