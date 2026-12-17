// The Feedback panel's recording, as data: a replayable diagnostic trace rather than a video.
//
// While "Record" is on, the viewer notes what the user does -- the actions of its undo history, the
// camera (sampled, kept only when it moved), selection and model changes, console lines -- each with
// its time since the start. The trace names the models by their scope and storage keys (they are
// already on the server: nothing is uploaded again) and carries the versions and the device, so an
// admin can open the same models, put the camera where it was and step through what was done.
//
// Format `ada.viewer/feedback-trace@1` (checked and scrubbed again by the server,
// `ada.comms.rest.feedback.validate_trace`):
//
//   {format, started_at, duration_ms, truncated, scene, env, device, events: [{t, kind, ...}]}
//
// kinds: action {label, state}, camera {position, target, up}, selection {count}, model {sources},
// console {level, message}, note {text}.
//
// Pure (no stores, no DOM): `./recording` wires it to the viewer.

import {scrubText} from "./feedbackModel";

export const TRACE_FORMAT = "ada.viewer/feedback-trace@1";
export const TRACE_EVENTS_MAX = 5000;
/** A recording stops on its own after this long. */
export const RECORDING_MAX_MS = 10 * 60 * 1000;

export type Vec3 = readonly [number, number, number];

export interface CameraPose {
    position: Vec3;
    target: Vec3;
    up?: Vec3;
}

export type TraceEvent =
    | {t: number; kind: "action"; label: string; state: "done" | "undone"}
    | {t: number; kind: "camera"; position: Vec3; target: Vec3; up?: Vec3}
    | {t: number; kind: "selection"; count: number}
    | {t: number; kind: "model"; sources: string[]}
    | {t: number; kind: "console"; level: string; message: string}
    | {t: number; kind: "note"; text: string};

type Payload<K extends TraceEvent["kind"]> = Omit<Extract<TraceEvent, {kind: K}>, "t" | "kind">;

export interface TraceDoc {
    format: typeof TRACE_FORMAT;
    started_at: string;
    duration_ms: number;
    truncated: boolean;
    scene: Record<string, unknown> | null;
    env: Record<string, unknown>;
    device: Record<string, unknown>;
    events: TraceEvent[];
}

const round = (v: number) => Math.round(v * 1000) / 1000;
const vec = (v: Vec3): Vec3 => [round(v[0]), round(v[1]), round(v[2])];

/** Did the camera move enough to note (relative to its distance to the target)? */
export function cameraMoved(a: CameraPose | null, b: CameraPose, rel = 1e-3): boolean {
    if (!a) return true;
    const d = Math.hypot(b.position[0] - b.target[0], b.position[1] - b.target[1], b.position[2] - b.target[2]) || 1;
    const far = (p: Vec3, q: Vec3) => Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]) > rel * d;
    return far(a.position, b.position) || far(a.target, b.target);
}

export class TraceBuilder {
    readonly events: TraceEvent[] = [];
    truncated = false;
    private lastCamera: CameraPose | null = null;
    private lastSelection = -1;
    private readonly t0: number;
    private readonly startedAt: string;

    constructor(
        private readonly now: () => number = () => Date.now(),
        readonly max = TRACE_EVENTS_MAX,
    ) {
        this.t0 = now();
        this.startedAt = new Date(this.t0).toISOString();
    }

    elapsed(): number {
        return Math.max(0, this.now() - this.t0);
    }

    add<K extends TraceEvent["kind"]>(kind: K, payload: Payload<K>): void {
        if (this.events.length >= this.max) {
            this.truncated = true;
            return;
        }
        this.events.push({t: this.elapsed(), kind, ...payload} as unknown as TraceEvent);
    }

    action(label: string, state: "done" | "undone" = "done"): void {
        const l = label.trim();
        if (l) this.add("action", {label: scrubText(l, 300), state});
    }

    camera(pose: CameraPose | null): void {
        if (!pose || !cameraMoved(this.lastCamera, pose)) return;
        this.lastCamera = pose;
        this.add("camera", {position: vec(pose.position), target: vec(pose.target), ...(pose.up ? {up: vec(pose.up)} : {})});
    }

    selection(count: number): void {
        if (count === this.lastSelection) return;
        this.lastSelection = count;
        this.add("selection", {count});
    }

    model(sources: readonly string[]): void {
        this.add("model", {sources: sources.slice(0, 200).map((s) => scrubText(s, 400))});
    }

    console(level: string, message: string): void {
        this.add("console", {level, message: scrubText(message)});
    }

    note(text: string): void {
        this.add("note", {text: scrubText(text, 500)});
    }

    finish(context: {scene: Record<string, unknown> | null; env: Record<string, unknown>; device: Record<string, unknown>}): TraceDoc {
        return {
            format: TRACE_FORMAT,
            started_at: this.startedAt,
            duration_ms: this.elapsed(),
            truncated: this.truncated,
            scene: context.scene,
            env: context.env,
            device: context.device,
            events: [...this.events],
        };
    }
}

/** One line per kind for the panel: "12 actions, 30 camera moves, 2 console errors". */
export function traceSummary(doc: Pick<TraceDoc, "events" | "duration_ms">): string {
    const n = (k: TraceEvent["kind"]) => doc.events.filter((e) => e.kind === k).length;
    const errors = doc.events.filter((e) => e.kind === "console" && (e.level === "error" || e.level === "warn")).length;
    const parts = [
        `${n("action")} action${n("action") === 1 ? "" : "s"}`,
        `${n("camera")} camera move${n("camera") === 1 ? "" : "s"}`,
        `${errors} warning${errors === 1 ? "" : "s"}/error${errors === 1 ? "" : "s"}`,
    ];
    return `${(doc.duration_ms / 1000).toFixed(1)} s: ${parts.join(", ")}`;
}
