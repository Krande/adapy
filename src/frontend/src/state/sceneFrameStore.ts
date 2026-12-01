// THE SCENE FRAME: where the models' own coordinates are in the world, as plain numbers.
// world = model + offset. This store owns the offset for both viewports (three.js and the
// three.js-free one) and for every kind of work. `state/modelState`'s `translation` is only a mirror
// of it, kept for three.js code that reads a Vector3. No three.js here.
//
// Why an offset at all: a model built in project coordinates sits hundreds of kilometres from the
// origin, and 32-bit positions that far out draw with visible precision artefacts. The first content
// placed is moved near the origin (viewport/api/sceneFrame's rule), and what is placed after it joins
// it there, so the models stay aligned with each other.
//
// LIFECYCLE
//   - ESTABLISHED by the first content placed into an empty frame (`placeInSceneFrame`): the offset
//     that recentres its box, or [0, 0, 0] when the user locked the translation.
//   - REUSED by every later placement that joins the frame: an overlay, a search hit's load, a
//     plugin's load, a compile result replacing its own source.
//   - RELEASED when the last content that depends on it leaves, by any route: models unloaded one by
//     one until none is left (`noteSceneContent(false)`, driven by the loaded sources), or the scene
//     cleared (`releaseSceneFrame`: Remove all, a replace's teardown, a scope switch). The next
//     content establishes a fresh frame for itself.
//   - PINNED by work that needs the frame to outlive its content (`pinSceneFrame`, with a reason):
//     the cell builder, which places its cells by the offset while a model is open, loaded geometry
//     or not; the bulk-load view, which places the camera before the first model arrives; a renderer
//     switch and a load replacing what is on screen in place (a compile result, an FEA result), each
//     across its own teardown. While a pin is held the offset is never released, and every placement
//     joins it.
//
// READOUTS. Whatever is shown or kept in the models' own coordinates (a picked point, a measurement,
// a section plane, a box, an export, a loading view) converts through this one offset
// (`sceneToModel` / `modelToScene`), on either viewport.
import {create} from "zustand";

import {placeModel, type Box6, type Vec3} from "@/viewport/api/sceneFrame";

export type SceneOffset = readonly [number, number, number];

interface Pin {
    reason: string;
    /** Released by itself once content is placed (the bulk-load view: the camera was placed for the
     *  models about to land, and from the first one on they hold the frame themselves). */
    untilContent: boolean;
}

interface SceneFrameState {
    /** The offset in use; null while there is no frame (nothing placed, or all of it gone). */
    offset: SceneOffset | null;
    /** Content placed in the frame is on screen. */
    hasContent: boolean;
    /** What holds the frame regardless of content, by pin id. */
    pins: ReadonlyMap<number, Pin>;
}

export const useSceneFrameStore = create<SceneFrameState>(() => ({offset: null, hasContent: false, pins: new Map()}));

const copy = (o: SceneOffset): SceneOffset => [o[0], o[1], o[2]];

/** The offset in use, or null when there is no frame. */
export function sceneOffset(): SceneOffset | null {
    return useSceneFrameStore.getState().offset;
}

/** Set the offset outright, outside the lifecycle: the mirror in `state/modelState` written by older
 *  code, a test. Each call is a change to whoever subscribes, the same numbers included. Work places
 *  content with `placeInSceneFrame` and holds the frame with `pinSceneFrame` instead. */
export function setSceneOffset(offset: SceneOffset | null): void {
    useSceneFrameStore.setState({offset: offset ? copy(offset) : null});
}

/** Why the frame is held, one reason per pin. */
export function sceneFramePinReasons(): string[] {
    return [...useSceneFrameStore.getState().pins.values()].map((p) => p.reason);
}

export interface PlaceOptions {
    zIsUp: boolean;
    /** The user locked the translation: content is drawn where its file puts it. */
    locked: boolean;
    /** Join the frame in use rather than establish one from this content's box. A pinned frame is
     *  joined whatever this says. */
    reuse: boolean;
}

/** Place content whose box (in its own coordinates; null when unknown) is `box`, and answer the
 *  offset to draw it by. The one placement every viewport and every loader goes through. */
export function placeInSceneFrame(box: Box6 | null, opts: PlaceOptions): Vec3 {
    const s = useSceneFrameStore.getState();
    const reuse = opts.reuse || s.pins.size > 0;
    let offset: SceneOffset;
    if (reuse && s.offset) offset = s.offset;
    else if (!box || !(box[0] <= box[3])) offset = [0, 0, 0];
    else offset = placeModel(box, {zIsUp: opts.zIsUp, locked: opts.locked, current: null, reuseCurrent: false}).translation ?? [0, 0, 0];
    // Pins that only waited for the first content are done.
    const pins = [...s.pins.values()].some((p) => p.untilContent) ? new Map([...s.pins].filter(([, p]) => !p.untilContent)) : s.pins;
    useSceneFrameStore.setState({offset: offset === s.offset ? s.offset : copy(offset), hasContent: true, pins});
    return [offset[0], offset[1], offset[2]];
}

/** The content on screen came or went (the loaded sources, as `state/modelState` counts them). When it
 *  went, the frame goes too unless pinned. */
export function noteSceneContent(present: boolean): void {
    const s = useSceneFrameStore.getState();
    if (present) {
        if (!s.hasContent) useSceneFrameStore.setState({hasContent: true});
        return;
    }
    if (s.pins.size > 0) {
        if (s.hasContent) useSceneFrameStore.setState({hasContent: false});
        return;
    }
    if (s.hasContent || s.offset) useSceneFrameStore.setState({hasContent: false, offset: null});
}

/** The scene was cleared (Remove all, a replace's teardown, a scope switch): its content is gone, and
 *  the frame with it unless a pin holds it. `reason` is for a reader of the call. */
export function releaseSceneFrame(reason: string): void {
    void reason;
    noteSceneContent(false);
}

let nextPin = 0;

/** Hold the frame for `reason` until the returned release is called (once; later calls do nothing).
 *  With `offset`, the frame is set to it (the cell builder centring its cells, a saved loading view).
 *  `untilContent`: released by itself once content is placed. When the last pin goes with no content
 *  on screen, the frame goes too. */
export function pinSceneFrame(reason: string, opts: {offset?: SceneOffset | null; untilContent?: boolean} = {}): () => void {
    const id = ++nextPin;
    const pins = new Map(useSceneFrameStore.getState().pins);
    pins.set(id, {reason, untilContent: !!opts.untilContent});
    useSceneFrameStore.setState(opts.offset ? {pins, offset: copy(opts.offset)} : {pins});
    let released = false;
    return () => {
        if (released) return;
        released = true;
        const now = useSceneFrameStore.getState();
        if (!now.pins.has(id)) return;
        const rest = new Map(now.pins);
        rest.delete(id);
        useSceneFrameStore.setState(rest.size === 0 && !now.hasContent ? {pins: rest, offset: null} : {pins: rest});
    };
}

/** A point as the viewport draws and picks it, in the models' own coordinates. */
export function sceneToModel(p: readonly number[], offset: SceneOffset | null = sceneOffset()): Vec3 {
    return offset ? [p[0] - offset[0], p[1] - offset[1], p[2] - offset[2]] : [p[0], p[1], p[2]];
}

/** A point in the models' own coordinates, where the viewport draws it. */
export function modelToScene(p: readonly number[], offset: SceneOffset | null = sceneOffset()): Vec3 {
    return offset ? [p[0] + offset[0], p[1] + offset[1], p[2] + offset[2]] : [p[0], p[1], p[2]];
}

/** Forget the frame and every pin (tests). */
export function resetSceneFrame(): void {
    useSceneFrameStore.setState({offset: null, hasContent: false, pins: new Map()});
}
