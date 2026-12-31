// The two centres of gravity of the section mass panel, drawn in the scene on whichever viewport is on
// screen: a point with a label each. On the scene only while the numbers are on. No three.js.

import {requestRender} from "@/state/perfStore";
import {modelToScene} from "@/state/sceneFrameStore";
import {useSectionMassStore} from "@/state/sectionMassStore";
import {markerText} from "@/utils/scene/sectionMassText";
import type {Billboard} from "@/viewport/api/billboards";
import {register, textLabelImage, type OverlayHandle} from "@/viewport/api/overlayManager";

export const SECTION_MASS_LAYER = "core:section-mass";

/** Linear rgb, one per side. */
const COLORS = {above: [1, 0.55, 0.05], below: [0.1, 0.5, 1]} as const;

const SIDES = ["above", "below"] as const;

/** Not clipped and on top: the centre on the side cut away is as much an answer as the other.
 *  Draw the two centres as they are now, and move them whenever the numbers change. The labels name the side
 *  only: a drag then moves two points and two images it has, and makes no image per step. */
export function drawSectionMassMarkers(h: OverlayHandle): (() => void) | void {
    const points = h.lines(SECTION_MASS_LAYER), labels = h.labels(SECTION_MASS_LAYER);
    if (!points || !labels) return;
    const drawn: Partial<Record<(typeof SIDES)[number], {point: number; label: number}>> = {};
    const remove = (side: (typeof SIDES)[number]) => {
        const had = drawn[side];
        if (!had) return;
        points.remove(had.point);
        labels.remove(had.label);
        delete drawn[side];
    };
    const draw = () => {
        const result = useSectionMassStore.getState().result;
        for (const side of SIDES) {
            const cog = result?.sides[side].totalCog;
            const had = drawn[side];
            if (!result || !cog) {
                remove(side);
                continue;
            }
            const at = modelToScene(cog);
            const positions = Float32Array.from(at);
            const label: Billboard = {
                position: at,
                image: textLabelImage(markerText(result, side)),
                height: 18,
                sizing: "screen",
                anchor: [0.5, -0.5],
                order: 14,
            };
            if (had) {
                points.setPositions(had.point, positions);
                labels.update(had.label, label);
            } else {
                drawn[side] = {
                    point: points.addPoints({positions, color: COLORS[side], sizePx: 13, onTop: true, depthWrite: false, fitted: false}),
                    label: labels.add(label),
                };
            }
        }
        requestRender();
    };
    draw();
    const off = useSectionMassStore.subscribe((s, was) => void (s.result !== was.result && draw()));
    return () => {
        off();
        // Drawn again on the same layers when a model is closed: what is there now would stay beside it.
        SIDES.forEach(remove);
    };
}

/** Have the markers on the scene until the function it returns is called. */
export function showSectionMassMarkers(): () => void {
    const entry = register({owner: SECTION_MASS_LAYER, id: "centres", lifetime: {kind: "view"}, draw: drawSectionMassMarkers});
    return () => entry.remove();
}
