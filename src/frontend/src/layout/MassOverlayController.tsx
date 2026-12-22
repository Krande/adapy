// Headless: hosts the mass-and-COG overview's two pieces of scene chrome for whichever viewport
// is on screen --
//
//   * the top-right HUD panel (`./MassOverlay`), registered once through the SAME registry a shell
//     or a plugin's own HUD goes through (`registerViewportOverlay`) -- unconditionally, like
//     `ColorByLegend`: it draws nothing of its own while the overlay is off;
//   * a COG marker (a white dot plus a short red/green/blue axis cross, the same look
//     `cogOverlay.ts`'s cellbuilder marker has) at the take-off's own COG, through the
//     renderer-neutral overlay layer (`viewport/api/overlayManager`) so it draws on either
//     viewport -- never through three.js directly, unlike the cellbuilder's own marker, which is
//     three.js-only because the whole cellbuilder is.
//
// Mounted once in CanvasWrapper, beside FemConceptsController -- the same lifetime, the same
// "draws through whichever viewport is on screen" contract.

import React from "react";

import {useFemConceptsStore} from "@/state/femConceptsStore";
import {useLineageStore} from "@/state/lineageStore";
import {massTakeoffNow, useMassOverlayStore} from "@/state/massStore";
import {modelToScene, useSceneFrameStore} from "@/state/sceneFrameStore";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {register, type OverlayHandle} from "@/viewport/api/overlayManager";
import {type ViewportApi} from "@/viewport/api/viewportApi";
import {registerViewportOverlay, unregisterViewportOverlay} from "./viewportOverlays";
import {MassOverlay} from "./MassOverlay";

const MARKER_COLOR: readonly [number, number, number] = [1, 1, 1];
const AXIS_COLORS: readonly [[number, number, number], [number, number, number], [number, number, number]] = [
    [1, 0.33, 0.33],
    [0.33, 1, 0.33],
    [0.33, 0.6, 1],
];

/** Exported for its own test: builds and rebuilds the COG marker on whatever `OverlayHandle` it is
 *  given, without the rest of the controller's React lifecycle. */
export function initCogMarker(viewport: ViewportApi, h: OverlayHandle): (() => void) | void {
    const layer = h.lines("__mass_cog__");
    if (!layer) return;

    const rebuild = () => {
        layer.clear();
        if (!useMassOverlayStore.getState().enabled) return;
        const cog = massTakeoffNow().totalCog;
        if (!cog) return;
        const offset = useSceneFrameStore.getState().offset;
        const p = modelToScene(cog, offset);
        const box = viewport.modelBounds();
        const diag = box ? Math.hypot(box[3] - box[0], box[4] - box[1], box[5] - box[2]) : 1;
        const axisLen = Math.max(0.05, Math.min(1, diag * 0.01));

        layer.addPoints({
            positions: new Float32Array(p),
            color: MARKER_COLOR,
            sizePx: 14,
            onTop: true,
            depthWrite: false,
            fitted: false,
        });

        const axisVec: readonly [number, number, number][] = [
            [axisLen, 0, 0],
            [0, axisLen, 0],
            [0, 0, axisLen],
        ];
        const segments = new Float32Array(18);
        const colors = new Float32Array(18);
        for (let a = 0; a < 3; a++) {
            const [dx, dy, dz] = axisVec[a];
            const c = AXIS_COLORS[a];
            const base = a * 6;
            segments.set([p[0] - dx, p[1] - dy, p[2] - dz, p[0] + dx, p[1] + dy, p[2] + dz], base);
            colors.set([c[0], c[1], c[2], c[0], c[1], c[2]], base);
        }
        layer.addLines({segments, colors, widthPx: 2, onTop: true, depthWrite: false, fitted: false});
    };

    rebuild();
    const offs = [
        useMassOverlayStore.subscribe(rebuild),
        useSelectedObjectStore.subscribe(rebuild),
        useLineageStore.subscribe(rebuild),
        useFemConceptsStore.subscribe(rebuild),
        useSceneFrameStore.subscribe(rebuild),
    ];
    return () => {
        for (const off of offs) off();
    };
}

const MASS_OVERLAY_ID = "core:mass-overlay";

const MassOverlayController: React.FC = () => {
    React.useEffect(() => {
        registerViewportOverlay({id: MASS_OVERLAY_ID, anchor: "top-right", order: 1, render: () => <MassOverlay />}, "core:mass");
        const view = register({
            owner: "core:mass",
            id: "cog-marker",
            lifetime: {kind: "view"},
            draw: (h) => initCogMarker(h.viewport!, h),
        });
        return () => {
            unregisterViewportOverlay(MASS_OVERLAY_ID);
            view.remove();
        };
    }, []);
    return null;
};

export default MassOverlayController;
