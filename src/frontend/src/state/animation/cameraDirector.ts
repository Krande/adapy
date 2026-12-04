// The scene cameras (./sceneCameras.ts) in the viewport on screen, whichever one it is: it draws
// each camera's frustum and the selected one's path, lets a click on a camera select it, steps the
// view into a camera and out again, plays the camera's animation through the view on the playback
// clock, turns navigation while looking through a camera into a move of the camera (lock camera to
// view), records the view's camera into keys while the clock plays, and puts the selected camera's
// move / turn gizmo up (plugins/sceneCamera.ts `CameraPlacement`, the gizmo `ctx.scene.placeCamera`
// draws).
//
// It talks to the viewport through the viewport interface only (viewport/api/viewportApi.ts:
// `cameraPose`, `setCameraPose`, `setCameraFov`, `onCameraChange`, `overlays`, `projectToScreen`),
// so the same code runs on the three.js viewport and the three.js-free (WebGPU) one. No three.js.
//
// The camera animation is one track of the playback clock ("core:camera-animation"), there while
// a camera exists: its duration is the animation's length, its samples every camera key, and its
// `show` what puts the looked-through camera's shot on the view.

import {playbackClock, type PlaybackClock, type PlaybackTrackHandle} from "@/state/playbackClock";
import {useSceneFrameStore} from "@/state/sceneFrameStore";
import {linearColor} from "@/utils/scene/sceneColor";
import type {OverlayLayer} from "@/viewport/api/overlayLayer";
import {followActiveViewport, type ViewportApi} from "@/viewport/api/viewportApi";
import {VIEWPORT_INPUT_ATTR} from "@/viewport/input";

import {clampFov, copyShot, keyAt, pathSegments, sameShot, type CameraSample, type CameraShot} from "./cameraKeyframes";
import {frustumDepth, frustumSegments, toScene, toWorld} from "./cameraGizmo";
import {
    addCamera,
    animationLength,
    applyRecording,
    cameraById,
    cameraShotAt,
    copyCameraKeys,
    deleteCameraKeys,
    keyCamera,
    moveCameraKeys,
    pasteCameraKeys,
    selectCamera,
    setCameraShot,
    setEditing,
    setLookThrough,
    setRecording,
    useSceneCameras,
    workingCamera,
    type SceneCamera,
    type SceneCamerasState,
} from "./sceneCameras";
import {registerTimelineTrack, type TimelineTrackHandle} from "./timelineStore";
import type {CopiedKeys} from "./cameraKeyframes";

export const CAMERA_CLOCK_TRACK = "core:camera-animation";
export const CAMERA_TRACK_GROUP = "Cameras";
const OVERLAY_LAYER = "core:scene-cameras";
/** A press this close (CSS px) to a camera's position on screen selects it. */
const PICK_PX = 14;

/** The view of a viewport as a shot in the scene's coordinates. */
export function viewShot(viewport: Pick<ViewportApi, "cameraPose">, offset: readonly number[] | null): CameraShot | null {
    const pose = viewport.cameraPose();
    if (!pose) return null;
    return {position: toScene(pose.eye, offset), target: toScene(pose.target, offset), fovDeg: clampFov(pose.fovDeg)};
}

/** What the director needs of the viewport. */
export type DirectorViewport = Pick<ViewportApi, "cameraPose" | "setCameraPose" | "onCameraChange" | "overlays" | "projectToScreen"> &
    Partial<Pick<ViewportApi, "setCameraFov">>;

export interface DirectorInput {
    addEventListener(type: string, listener: (e: PointerEvent) => void, capture?: boolean): void;
    removeEventListener(type: string, listener: (e: PointerEvent) => void, capture?: boolean): void;
    getBoundingClientRect(): {left: number; top: number};
}

export interface DirectorDeps {
    clock: PlaybackClock;
    offset(): readonly number[] | null;
    onOffsetChange(listener: () => void): () => void;
    /** Attach to whichever viewport is on screen (`followActiveViewport`). */
    follow(attach: (viewport: DirectorViewport) => () => void): () => void;
    /** The element the view's pointer events arrive on; null for none (no click selection). */
    input?(): DirectorInput | null;
    /** The gizmo of the selected camera (plugins/sceneCamera.ts); left out, there is none (tests). */
    gizmo?(viewport: DirectorViewport, options: GizmoOptions): {set(shot: CameraShot): void; end(): void} | null;
}

export interface GizmoOptions {
    shot: CameraShot;
    color: string;
    onChange(position: [number, number, number], target: [number, number, number]): void;
    onEnd(): void;
}

/** Two poses closer than this (relative to the distance to the target) are the same: how a change
 *  the director made itself is told from the user's navigation. */
const SAME_POSE = 1e-4;

export class CameraDirector {
    private viewport: DirectorViewport | null = null;
    private layer: OverlayLayer | null = null;
    private offs: (() => void)[] = [];
    private clockTrack: PlaybackTrackHandle | null = null;
    private timelineTracks = new Map<string, TimelineTrackHandle>();
    /** The free view, kept while looking through a camera, to go back to. */
    private freeView: {eye: [number, number, number]; target: [number, number, number]; fovDeg: number} | null = null;
    /** The last few poses the director put on the view (world), to tell them from navigation. */
    private applied: {eye: number[]; target: number[]}[] = [];
    /** A move of an animated camera that is not keyed: held until the time changes. */
    private held: {cameraId: string; t: number; shot: CameraShot} | null = null;
    private looking: string | null = null;
    private samples: CameraSample[] = [];
    private recordingInto: string | null = null;
    private lastSampleT = -Infinity;
    private wasPlaying = false;
    private gizmo: {cameraId: string; handle: {set(shot: CameraShot): void; end(): void}} | null = null;
    private readonly scratch: CameraShot = {position: [0, 0, 0], target: [0, 0, 0], fovDeg: 50};

    constructor(private readonly deps: DirectorDeps) {}

    /** Start following the cameras, the clock and the viewport on screen. Returns the undo. */
    install(): () => void {
        const stop = useSceneCameras.subscribe((s, prev) => this.onStore(s, prev));
        const unclock = this.deps.clock.subscribe(() => this.onClock());
        const unoffset = this.deps.onOffsetChange(() => this.redraw());
        const unfollow = this.deps.follow((viewport) => this.attach(viewport));
        this.offs.push(stop, unclock, unoffset, unfollow);
        this.sync();
        return () => this.uninstall();
    }

    uninstall(): void {
        for (const off of this.offs.splice(0)) off();
        this.clockTrack?.remove();
        this.clockTrack = null;
        for (const t of this.timelineTracks.values()) t.remove();
        this.timelineTracks.clear();
    }

    // ── The clock and the timeline ─────────────────────────────────────────

    /** The clock track and the timeline rows, to match the cameras. */
    private sync(): void {
        const {doc, selectedId} = useSceneCameras.getState();
        if (doc.cameras.length) {
            const samples = doc.cameras.flatMap((c) => c.keys.map((k) => k.t));
            const duration = animationLength(doc);
            if (!this.clockTrack) {
                this.clockTrack = this.deps.clock.addTrack({
                    id: CAMERA_CLOCK_TRACK,
                    label: "Camera animation",
                    duration,
                    samples,
                    show: (t) => this.show(t),
                });
            } else {
                this.clockTrack.setDuration(duration);
                this.clockTrack.setSamples(samples.length ? samples : null);
            }
        } else if (this.clockTrack) {
            this.clockTrack.remove();
            this.clockTrack = null;
        }
        const live = new Set<string>();
        doc.cameras.forEach((camera, i) => {
            live.add(camera.id);
            const spec = this.trackSpec(camera, i, camera.id === selectedId);
            const held = this.timelineTracks.get(camera.id);
            if (held) held.update(spec);
            else this.timelineTracks.set(camera.id, registerTimelineTrack({id: `camera:${camera.id}`, ...spec}));
        });
        for (const [id, handle] of this.timelineTracks) {
            if (live.has(id)) continue;
            handle.remove();
            this.timelineTracks.delete(id);
        }
    }

    private trackSpec(camera: SceneCamera, order: number, active: boolean) {
        const id = camera.id;
        return {
            label: camera.name,
            group: CAMERA_TRACK_GROUP,
            color: camera.color,
            order: -1000 + order,
            active,
            clockTrack: CAMERA_CLOCK_TRACK,
            keys: camera.keys.map((k) => ({id: k.id, t: k.t, label: `${camera.name} · ${k.interp}`})),
            moveKeys: (moves: ReadonlyMap<string, number>) => moveCameraKeys(id, moves, `retime:${id}`),
            deleteKeys: (ids: readonly string[]) => deleteCameraKeys(id, ids),
            insertKey: (t: number) => this.keyAt(id, t),
            copyKeys: (ids: readonly string[]) => copyCameraKeys(id, ids),
            pasteKeys: (data: unknown, at: number) => pasteCameraKeys(id, data as CopiedKeys, at),
            selectTrack: () => selectCamera(id),
        };
    }

    private onStore(s: SceneCamerasState, prev: SceneCamerasState): void {
        if (s.doc !== prev.doc || s.selectedId !== prev.selectedId) this.sync();
        if (s.activeId !== prev.activeId) this.lookThrough(s.activeId);
        if (s.recording !== prev.recording) this.onRecording(s.recording);
        if (s.doc !== prev.doc && this.looking && !s.recording) this.held = null;
        if (s.doc !== prev.doc || s.selectedId !== prev.selectedId || s.activeId !== prev.activeId || s.editing !== prev.editing) {
            this.redraw();
            this.syncGizmo();
            if (this.looking && s.doc !== prev.doc && !this.deps.clock.running) this.showLooked(this.deps.clock.time());
        }
    }

    private onClock(): void {
        const playing = this.deps.clock.state().playing;
        // A take ends when the clock stops.
        if (this.wasPlaying && !playing && this.recordingInto) setRecording(false);
        this.wasPlaying = playing;
    }

    /** The clock shows `t`: the looked-through camera's shot goes on the view, a recording samples
     *  the view, and the drawn cameras move with their animation. */
    private show(t: number): void {
        const s = useSceneCameras.getState();
        if (this.recordingInto && this.deps.clock.running) {
            this.sample(t, s.recordHz);
        } else if (this.looking) {
            if (this.held && Math.abs(this.held.t - t) > 1e-9) this.held = null;
            this.showLooked(t);
        }
        this.moveDrawn(t);
        if (this.gizmo) {
            const camera = cameraById(this.gizmo.cameraId);
            if (camera?.keys.length) this.gizmo.handle.set(cameraShotAt(camera, t));
        }
    }

    // ── Looking through a camera ───────────────────────────────────────────

    private lookThrough(id: string | null): void {
        const viewport = this.viewport;
        if (id && !viewport) {
            // No view yet: stepped into when one attaches.
            this.looking = id;
            return;
        }
        if (id && viewport) {
            if (!this.looking) {
                const pose = viewport.cameraPose();
                if (pose) this.freeView = {eye: [...pose.eye], target: [...pose.target], fovDeg: pose.fovDeg};
            }
            this.looking = id;
            this.held = null;
            this.showLooked(this.deps.clock.time());
        } else {
            const was = this.looking;
            this.looking = id;
            this.held = null;
            if (was && !id && viewport && this.freeView && !this.leftByNavigation) {
                const v = this.freeView;
                viewport.setCameraPose(v.eye, v.target, 0);
                viewport.setCameraFov?.(v.fovDeg);
                this.remember(v.eye, v.target);
            }
            if (!id) this.freeView = null;
            this.leftByNavigation = false;
        }
        this.redraw();
    }

    private leftByNavigation = false;

    private showLooked(t: number): void {
        const camera = cameraById(this.looking);
        const viewport = this.viewport;
        if (!camera || !viewport) return;
        const shot = this.held?.cameraId === camera.id ? this.held.shot : cameraShotAt(camera, t, this.scratch);
        const offset = this.deps.offset();
        const eye = toWorld(shot.position, offset), target = toWorld(shot.target, offset);
        this.remember(eye, target);
        viewport.setCameraPose(eye, target, 0);
        viewport.setCameraFov?.(shot.fovDeg);
    }

    private remember(eye: readonly number[], target: readonly number[]): void {
        this.applied.push({eye: [...eye], target: [...target]});
        if (this.applied.length > 6) this.applied.shift();
    }

    /** Whether the view's pose now is one the director put there. */
    private isOwnPose(eye: readonly number[], target: readonly number[]): boolean {
        const scale = Math.max(1, Math.hypot(eye[0] - target[0], eye[1] - target[1], eye[2] - target[2]));
        const near = (a: readonly number[], b: readonly number[]) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) <= SAME_POSE * scale;
        return this.applied.some((p) => near(p.eye, eye) && near(p.target, target));
    }

    /** The view's camera moved. Navigation while looking through a camera moves the camera when
     *  it is locked to the view; otherwise it steps out of the camera. */
    private onViewMoved(): void {
        const viewport = this.viewport;
        const id = this.looking;
        if (!viewport || !id) return;
        const pose = viewport.cameraPose();
        if (!pose || this.isOwnPose(pose.eye, pose.target)) return;
        // While the clock plays the view follows the camera; while recording the view is what is recorded.
        if (this.deps.clock.running) return;
        const s = useSceneCameras.getState();
        const camera = cameraById(id);
        if (!camera) return;
        this.remember(pose.eye, pose.target);
        const shot = viewShot(viewport, this.deps.offset());
        if (!shot) return;
        if (!s.lockToView) {
            this.leftByNavigation = true;
            setLookThrough(null);
            return;
        }
        this.moveCamera(camera, shot, `navigate:${id}`);
    }

    /** A user's move of a camera, by navigation or by its gizmo: a camera without keys moves; one
     *  with a key at the playhead (or with auto-key on) is keyed there; else the move is held until
     *  the time changes, as in other animation tools, and K keys it. */
    private moveCamera(camera: SceneCamera, shot: CameraShot, coalesce: string): void {
        const t = this.deps.clock.time();
        if (!camera.keys.length) {
            this.held = null;
            setCameraShot(camera.id, shot, coalesce);
        } else if (useSceneCameras.getState().autoKey || keyAt(camera.keys, t)) {
            this.held = null;
            keyCamera(camera.id, t, shot, coalesce);
        } else {
            this.held = {cameraId: camera.id, t, shot: copyShot(shot)};
            this.redraw();
        }
    }

    /** Whether a camera has a move held that is not keyed. */
    hasHeldMove(cameraId: string): boolean {
        return this.held?.cameraId === cameraId;
    }

    /** Key the camera at `t`: with a held move, that; looking through it, the view; else its shot there. */
    keyAt(cameraId: string, t: number): void {
        const camera = cameraById(cameraId);
        if (!camera) return;
        let shot: CameraShot | undefined;
        if (this.held?.cameraId === cameraId) shot = this.held.shot;
        else if (this.looking === cameraId && this.viewport) shot = viewShot(this.viewport, this.deps.offset()) ?? undefined;
        this.held = null;
        keyCamera(cameraId, t, shot);
    }

    // ── Recording ──────────────────────────────────────────────────────────

    private onRecording(on: boolean): void {
        if (on) {
            this.samples = [];
            this.lastSampleT = -Infinity;
            this.recordingInto = workingCamera()?.id ?? null;
            if (!this.recordingInto && this.viewport) {
                const shot = viewShot(this.viewport, this.deps.offset());
                if (shot) this.recordingInto = addCamera(shot);
            }
            if (!this.recordingInto) return void setRecording(false);
            return;
        }
        const into = this.recordingInto;
        const samples = this.samples;
        this.recordingInto = null;
        this.samples = [];
        if (into && samples.length) applyRecording(into, samples);
    }

    /** The camera recordings go into, or null when not recording. */
    recordingCamera(): string | null {
        return this.recordingInto;
    }

    private sample(t: number, hz: number): void {
        const viewport = this.viewport;
        if (!viewport || t - this.lastSampleT < 1 / Math.max(1, hz) - 1e-9) return;
        const shot = viewShot(viewport, this.deps.offset());
        if (!shot) return;
        // A loop starts the time over: a take is one pass.
        if (t < this.lastSampleT) return void setRecording(false);
        this.lastSampleT = t;
        const last = this.samples[this.samples.length - 1];
        if (last && last.t === t && sameShot(last.shot, shot)) return;
        this.samples.push({t, shot});
    }

    /** What has been recorded in the take so far (tests, a progress readout). */
    recordedSamples(): readonly CameraSample[] {
        return this.samples;
    }

    // ── The viewport ───────────────────────────────────────────────────────

    private attach(viewport: DirectorViewport): () => void {
        this.viewport = viewport;
        this.layer = viewport.overlays(OVERLAY_LAYER);
        const offCamera = viewport.onCameraChange(() => this.onViewMoved());
        const input = this.deps.input?.() ?? null;
        const onDown = (e: PointerEvent) => this.onPointerDown(e, input!);
        input?.addEventListener("pointerdown", onDown, true);
        this.redraw();
        this.syncGizmo();
        const active = useSceneCameras.getState().activeId;
        if (active) this.lookThrough(active);
        return () => {
            offCamera();
            input?.removeEventListener("pointerdown", onDown, true);
            this.endGizmo();
            this.layer?.dispose();
            this.layer = null;
            this.viewport = null;
        };
    }

    private onPointerDown(e: PointerEvent, input: DirectorInput): void {
        if (e.button !== 0 || !this.viewport) return;
        const rect = input.getBoundingClientRect();
        const id = this.cameraAtScreen(e.clientX - rect.left, e.clientY - rect.top);
        if (!id || id === useSceneCameras.getState().selectedId) return;
        selectCamera(id);
        e.preventDefault();
        e.stopPropagation();
    }

    /** The visible camera drawn nearest to a point of the view (CSS px), within reach; null for none. */
    cameraAtScreen(x: number, y: number): string | null {
        const viewport = this.viewport;
        if (!viewport) return null;
        const {doc, activeId} = useSceneCameras.getState();
        const shown = doc.cameras.filter((c) => c.visible && c.id !== activeId);
        if (!shown.length) return null;
        const offset = this.deps.offset();
        const t = this.deps.clock.time();
        const world = new Float32Array(shown.length * 3);
        shown.forEach((c, i) => world.set(toWorld(cameraShotAt(c, t).position, offset), i * 3));
        const out = new Float32Array(shown.length * 3);
        viewport.projectToScreen(world, shown.length, out);
        let best: string | null = null;
        let bestD = PICK_PX;
        shown.forEach((c, i) => {
            const d = Math.hypot(out[i * 3] - x, out[i * 3 + 1] - y);
            if (Number.isFinite(d) && d <= bestD) {
                bestD = d;
                best = c.id;
            }
        });
        return best;
    }

    private drawn = new Map<string, {frustum: number; path: number}>();

    /** What the director draws in the view now: the cameras whose frustum is drawn, those whose
     *  path is, and the one with a move gizmo up (for a check that nothing was left behind). */
    drawing(): {cameras: string[]; paths: string[]; gizmo: string | null} {
        return {
            cameras: [...this.drawn.keys()],
            paths: [...this.drawn].filter(([, h]) => h.path >= 0).map(([id]) => id),
            gizmo: this.gizmo?.cameraId ?? null,
        };
    }

    /** Draw every visible camera but the one looked through, and the selected one's path. */
    private redraw(): void {
        const layer = this.layer;
        if (!layer) return;
        layer.clear();
        this.drawn.clear();
        const {doc, selectedId, activeId} = useSceneCameras.getState();
        const offset = this.deps.offset();
        const matrix = offset && (offset[0] || offset[1] || offset[2]) ? [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, offset[0], offset[1], offset[2], 1] : null;
        const look = {matrix, fitted: false, clipped: false, onTop: true};
        const t = this.deps.clock.time();
        for (const camera of doc.cameras) {
            const selected = camera.id === selectedId;
            if (camera.id === activeId) continue;
            let path = -1;
            if (selected && camera.keys.length > 1) {
                path = layer.addLines({segments: pathSegments(camera.keys), color: linearColor(camera.color), widthPx: 1, opacity: 0.8, ...look});
            }
            if (!camera.visible) continue;
            const shot = this.held?.cameraId === camera.id ? this.held.shot : cameraShotAt(camera, t);
            const frustum = layer.addLines({segments: frustumSegments(shot, frustumDepth(shot)), color: linearColor(selected ? "#ffffff" : camera.color), widthPx: selected ? 3 : 2, ...look});
            this.drawn.set(camera.id, {frustum, path});
        }
    }

    /** Move the drawn animated cameras to time `t`. */
    private moveDrawn(t: number): void {
        const layer = this.layer;
        if (!layer || !this.drawn.size) return;
        for (const [id, handles] of this.drawn) {
            const camera = cameraById(id);
            if (!camera || camera.keys.length < 2) continue;
            const shot = cameraShotAt(camera, t, this.scratch);
            layer.setPositions(handles.frustum, frustumSegments(shot, frustumDepth(shot)));
        }
    }

    // ── The selected camera's gizmo ────────────────────────────────────────

    private syncGizmo(): void {
        const {editing, selectedId, activeId} = useSceneCameras.getState();
        const camera = editing && selectedId !== activeId ? cameraById(selectedId) : null;
        if (!camera || !this.viewport || !this.deps.gizmo) return this.endGizmo();
        if (this.gizmo?.cameraId === camera.id) {
            this.gizmo.handle.set(this.held?.cameraId === camera.id ? this.held.shot : cameraShotAt(camera, this.deps.clock.time()));
            return;
        }
        this.endGizmo();
        const id = camera.id;
        const handle = this.deps.gizmo(this.viewport, {
            shot: cameraShotAt(camera, this.deps.clock.time()),
            color: camera.color,
            onChange: (position, target) => {
                const now = cameraById(id);
                if (!now) return;
                const fovDeg = cameraShotAt(now, this.deps.clock.time()).fovDeg;
                this.moveCamera(now, {position, target, fovDeg}, `gizmo:${id}`);
            },
            onEnd: () => {
                this.gizmo = null;
                setEditing(false);
            },
        });
        if (handle) this.gizmo = {cameraId: id, handle};
    }

    private endGizmo(): void {
        const g = this.gizmo;
        this.gizmo = null;
        g?.handle.end();
    }
}

// ── The viewer's director ─────────────────────────────────────────────────────

let installed: {director: CameraDirector; uninstall: () => void} | null = null;

/** The viewer's camera director, installed on first use (the Timeline panel, the camera commands). */
export function cameraDirector(): CameraDirector {
    if (installed) return installed.director;
    const director = new CameraDirector({
        clock: playbackClock,
        offset: () => useSceneFrameStore.getState().offset,
        onOffsetChange: (listener) => useSceneFrameStore.subscribe(listener),
        follow: (attach) => followActiveViewport(attach),
        input: () => {
            if (typeof document === "undefined") return null;
            return document.querySelector(`[${VIEWPORT_INPUT_ATTR}]`) as unknown as DirectorInput | null;
        },
        gizmo: (viewport, options) => {
            // Loaded on use: the gizmo module draws through the same viewport interface.
            let placed: {set(shot: CameraShot): void; end(): void} | null = null;
            let ended = false;
            let pending: CameraShot | null = null;
            void import("./cameraDirectorGizmo").then((m) => {
                if (ended) return;
                placed = m.placeSceneCameraGizmo(viewport as ViewportApi, options);
                if (pending) placed.set(pending);
            });
            return {
                set: (shot) => (placed ? placed.set(shot) : void (pending = shot)),
                end: () => {
                    ended = true;
                    placed?.end();
                },
            };
        },
    });
    installed = {director, uninstall: director.install()};
    return director;
}

/** Install the director (idempotent). */
export function installCameraDirector(): void {
    cameraDirector();
}
