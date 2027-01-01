// Measuring what the WebGPU viewport's frames cost (viewport/api/viewMeasurer.ts). Loaded when a measurement
// starts. No three.js here.
import {usePerfStore} from "@/state/perfStore";
import type {ViewMeasurer, ViewVariant} from "@/viewport/api/viewMeasurer";
import {useNativeViewport} from "./nativeModel";
import type {NativeScene} from "./nativeScene";

/** One step of turning, in pixels of a drag. */
const TURN_STEP_PX = 6;
const FRAME_SECONDS = 0.016;
/** How far a part is moved to leave the picture: its frames cost what not seeing it costs. */
const FAR_AWAY = 1e8;

export function createNativeMeasurer(scene: NativeScene): ViewMeasurer {
    const {renderer, module, canvas} = scene.drawingParts();
    const eye = scene.cameraSample();
    const setMatrix = (instance: number, matrix: Float32Array) => {
        const p = module._malloc(64);
        module.HEAPF32.set(matrix, p >>> 2);
        renderer.setInstanceMatrix(instance, p);
        module._free(p);
    };
    const away = (instances: readonly number[]) => {
        const were = instances.map((id) => [id, Float32Array.from(renderer.instanceMatrix(id))] as const);
        for (const [id, matrix] of were) {
            const moved = matrix.slice();
            moved[12] += FAR_AWAY;
            setMatrix(id, moved);
        }
        return () => were.forEach(([id, matrix]) => setMatrix(id, matrix));
    };
    const undos = new Set<() => void>();
    let facesShown = true;
    const facesAway = (instances: readonly number[]) => {
        const back = away(instances);
        facesShown = false;
        return () => {
            facesShown = true;
            back();
        };
    };
    /** Drawn beside the renderer, which doesn't count it. */
    let outline = {draws: 0, triangles: 0};
    const pausedBefore = scene.paused;
    let held = false;

    const measurer: ViewMeasurer = {
        container: scene.elements.view,
        modelTriangles: () => scene.modelTriangles,
        size: () => [canvas.width, canvas.height],
        samples: () => {
            if (!renderer.setSampleCount) return {moving: 4, resting: 4};
            const choice = usePerfStore.getState().nativeMsaa;
            return {moving: choice === "always" ? 4 : 1, resting: choice === "off" ? 1 : 4};
        },
        hold: () => {
            if (held) return;
            held = true;
            scene.paused = true;
            renderer.setSampleCount?.(measurer.samples().moving);
        },
        release: () => {
            if (!held) return;
            held = false;
            // What the viewport itself last asked the renderer for, as it goes on from there: asked now, since a
            // picture taken meanwhile can have changed it.
            renderer.setSampleCount?.(scene.drawingParts().samples);
            scene.paused = pausedBefore;
            scene.invalidate();
        },
        frame: () => {
            renderer.cameraOrbit(TURN_STEP_PX, 0);
            renderer.cameraUpdate(FRAME_SECONDS);
            renderer.render();
            outline = scene.drawMeasuredOutline(facesShown);
        },
        counts: () => {
            const s = renderer.stats();
            const triangles = s.gpuCulled ? s.trianglesTotal : s.trianglesDrawn;
            return {draws: s.drawCalls + outline.draws, triangles: triangles + outline.triangles, culling: s.gpuCulled ? "gpu" : "cpu"};
        },
        cardDone: async () => void (await scene.submittedWorkDone()),
        back: () => scene.applyCameraSample(eye),
        variants: ["no-edges", "no-faces", "no-grid", "background", "half-size", ...(renderer.setSampleCount ? (["four-samples"] as const) : [])],
        apply: (variant: ViewVariant) => {
            const {edges, faces, grid} = scene.drawingParts();
            let put: () => void;
            if (variant === "no-edges") put = away(edges);
            else if (variant === "no-faces") put = facesAway(faces);
            else if (variant === "no-grid") put = away(grid);
            else if (variant === "background") put = facesAway([...edges, ...faces, ...grid]);
            else if (variant === "half-size") {
                const {width, height} = canvas;
                const resize = (w: number, h: number) => {
                    canvas.width = w;
                    canvas.height = h;
                    renderer.resize(w, h);
                };
                resize(Math.max(1, width >> 1), Math.max(1, height >> 1));
                put = () => resize(width, height);
            } else {
                renderer.setSampleCount?.(4);
                put = () => renderer.setSampleCount?.(measurer.samples().moving);
            }
            const undo = () => void (undos.delete(undo) && put());
            undos.add(undo);
            return undo;
        },
        turn: () => {
            renderer.cameraOrbit(TURN_STEP_PX, 0);
            scene.invalidate();
        },
        zoom: (factor) => {
            renderer.cameraZoom(factor);
            scene.invalidate();
        },
        drawn: () => scene.frameCounters.drawn,
        lostBySwitch: () => scene.lostByReload(),
        coloredObjects: () => scene.coloredObjects(),
        colorObjects: (objects) => scene.colorObjects(objects),
        onLost: (listener) =>
            useNativeViewport.subscribe((s, before) => void (s.state === "failed" && before.state !== "failed" && listener())),
        dispose: () => {
            // A lost renderer has nothing to put back, and says so by throwing.
            try {
                for (const undo of [...undos]) undo();
                measurer.release();
                measurer.back();
            } catch (err) {
                console.warn("[adacpp-native] after measuring:", err);
            }
        },
    };
    return measurer;
}
