// Scene extents on the three.js-free viewport: hides the objects outside the extents box (and keeps
// them out of fit-to-view), and puts the regular box gizmo (plugins/sceneBox `placeBox`) on the box
// so any face can be dragged (S), the box moved (G), with the X / Y / Z locks, Enter / Escape ending.
//
// Hiding is by `utils/scene/sceneExtents.extentsDiff`: only what this helper hid is shown again, so
// what the user hid stays hidden. Models are merged GLBs, so "unloaded" can only mean hidden.
import {useOptionsStore} from "@/state/optionsStore";
import {setSceneExtentsHost, useSceneExtentsStore} from "@/state/sceneExtentsStore";
import {placeBox, type PlacedBox, type PlacedBoxPose} from "@/plugins/sceneBox";
import {detectExtents, extentsDiff, type Box6} from "@/utils/scene/sceneExtents";
import type {NativeScene} from "./nativeScene";

const OWNER = "core:scene-extents";

/** A drag step for a box this big: a power of ten near a hundredth of its longest side. */
export function extentsSnapStep(box: Box6): number {
    const size = Math.max(box[3] - box[0], box[4] - box[1], box[5] - box[2]);
    return size > 0 ? Math.pow(10, Math.floor(Math.log10(size / 100))) : 0.1;
}

export function bindSceneExtents(scene: NativeScene): () => void {
    const store = useSceneExtentsStore;
    const mine = new Set<string>();
    let frame = 0;
    let wantDetect = false;
    let wantFit = false;
    let placed: PlacedBox | null = null;
    let own = false;

    const release = (): void => {
        if (mine.size) {
            scene.setHiddenMany([...mine], false);
            mine.clear();
        }
        scene.setExtentsBounds(null);
        store.getState().setCounts(0, 0);
    };

    const apply = (): void => {
        const s = store.getState();
        if (!s.enabled) return release();
        const {keys, boxes} = scene.objectBoxes();
        if (wantDetect && s.auto) {
            wantDetect = false;
            const found = detectExtents(boxes);
            if (found.box && (!s.box || found.box.some((v, i) => v !== s.box![i]))) {
                wantFit = true;
                own = true;
                s.setBox(found.box, true);
                own = false;
            }
            if (!found.box) return release();
        }
        const box = store.getState().box;
        if (!box) return release();
        const diff = extentsDiff(keys, boxes, box, mine, (k) => scene.isHidden(k));
        if (diff.hide.length) scene.setHiddenMany(diff.hide, true);
        if (diff.show.length) scene.setHiddenMany(diff.show, false);
        scene.setExtentsBounds(box);
        store.getState().setCounts(diff.outside, keys.length);
        if (wantFit) {
            wantFit = false;
            if (useOptionsStore.getState().autoFit) scene.fit(0);
        }
    };

    // One pass per animation frame, however often the box changes while it is dragged.
    const schedule = (): void => {
        if (frame) return;
        frame = requestAnimationFrame(() => {
            frame = 0;
            apply();
        });
    };

    const detect = (): void => {
        const found = detectExtents(scene.objectBoxes().boxes);
        if (!found.box) return;
        store.setState({enabled: true, box: found.box, auto: true});
        wantFit = true;
        schedule();
    };

    const stopEditing = (): void => {
        const p = placed;
        placed = null;
        p?.end();
        store.getState().setEditing(false);
    };

    const pose = (box: Box6): {position: [number, number, number]; box: number[]} => {
        const o = scene.sceneOffset;
        const c = [0, 1, 2].map((a) => (box[a] + box[a + 3]) / 2);
        return {
            position: [c[0] - o[0], c[1] - o[1], c[2] - o[2]],
            box: [box[0] - c[0], box[1] - c[1], box[2] - c[2], box[3] - c[0], box[4] - c[1], box[5] - c[2]],
        };
    };

    const edit = (): void => {
        if (!store.getState().box) detect();
        const box = store.getState().box;
        if (!box) return;
        store.getState().setEnabled(true);
        stopEditing();
        const start = pose(box);
        const step = extentsSnapStep(box);
        placed = placeBox(OWNER, {
            box: start.box,
            position: start.position,
            constrain: {translate: "xyz", rotate: "none"},
            snap: {translate: step, rotateDeg: 0},
            mode: "resize",
            resize: {minSize: step},
            color: "#ffb020",
            onChange: (p: PlacedBoxPose) => {
                const o = scene.sceneOffset;
                const local = p.box ?? start.box;
                const next: Box6 = [
                    p.position[0] + local[0] + o[0], p.position[1] + local[1] + o[1], p.position[2] + local[2] + o[2],
                    p.position[0] + local[3] + o[0], p.position[1] + local[4] + o[1], p.position[2] + local[5] + o[2],
                ];
                own = true;
                store.getState().setBox(next, false);
                own = false;
            },
            onEnd: () => {
                placed = null;
                store.getState().setEditing(false);
            },
        });
        store.getState().setEditing(true);
    };

    // A box set from outside (Detect while editing) moves the gizmo's box too.
    const unsubscribe = store.subscribe((s, p) => {
        if (s.enabled !== p.enabled || s.box !== p.box) schedule();
        if (!s.enabled && placed) stopEditing();
        if (!own && placed && s.box && s.box !== p.box) {
            const next = pose(s.box);
            placed.set({position: next.position, box: next.box});
        }
    });
    const onModels = (): void => {
        if (!store.getState().enabled) return;
        wantDetect = true;
        schedule();
    };
    scene.onModelsChanged.add(onModels);
    setSceneExtentsHost({detect, edit, stopEditing});

    return () => {
        setSceneExtentsHost(null);
        scene.onModelsChanged.delete(onModels);
        unsubscribe();
        if (frame) cancelAnimationFrame(frame);
        stopEditing();
        mine.clear();
    };
}
