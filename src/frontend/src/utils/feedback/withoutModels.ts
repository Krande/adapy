// Taking models out of what a feedback item captured: the recorded trace, the action trail and the
// console lines. Pure.

import {hider, namesOf} from "./hideModels";
import type {ModelRef} from "./modelChoice";
import type {TraceDoc, TraceEvent} from "./traceBuilder";

/** Replaces the names of `hidden`, and of `more`, in a text. */
export const hiderFor = (hidden: readonly ModelRef[], more: readonly string[] = []) => hider(namesOf([...hidden.map((m) => m.path), ...more]));

const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

/** Every model a trace names. */
export function recordedNames(trace: TraceDoc | null): string[] {
    if (!trace) return [];
    const {models, sources, source, builder} = (trace.scene ?? {}) as {models?: ModelRef[]; sources?: unknown; source?: unknown; builder?: {name?: unknown} | null};
    return [
        ...trace.events.flatMap((e) => (e.kind === "model" ? e.sources : [])),
        ...(models ?? []).map((m) => m.path),
        ...strings(sources),
        ...strings([source, builder?.name]),
    ];
}

/** Every string in `value` through `hide`: for what this version does not know. */
function clean<T>(value: T, hide: (text: string) => string): T {
    if (typeof value === "string") return hide(value) as T;
    if (Array.isArray(value)) return value.map((v) => clean(v, hide)) as T;
    if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, clean(v, hide)])) as T;
    return value;
}

type Kind = TraceEvent["kind"];
type EventOf<K extends Kind> = Extract<TraceEvent, {kind: K}>;
/** The fields of an event that hold a string, or a list of them, beside its kind. */
type Worded<K extends Kind> = {[F in Exclude<keyof EventOf<K>, "kind">]-?: NonNullable<EventOf<K>[F]> extends string | readonly string[] ? F : never}[Exclude<keyof EventOf<K>, "kind">];

/** Which of those are free text, and can name a model. The others are words of the format. A new kind
 *  of event, or a new field of one, does not compile until it is here. */
const FREE_TEXT: {[K in Kind]: {[F in Worded<K>]: boolean}} = {
    action: {label: true, state: false},
    camera: {},
    selection: {},
    model: {sources: true},
    console: {level: false, message: true},
    note: {text: true},
};

function cleanEvent(e: TraceEvent, hide: (text: string) => string): TraceEvent {
    // (a draft may hold the recording of another version)
    const free = Object.hasOwn(FREE_TEXT, e.kind) ? (FREE_TEXT[e.kind] as Record<string, boolean>) : null;
    return Object.fromEntries(Object.entries(e).map(([f, v]) => [f, f === "kind" || (free && !free[f]) ? v : clean(v, hide)])) as unknown as TraceEvent;
}

type Builder = {name?: string; modelId?: string} & Record<string, unknown>;

/** The scene of a trace without the models in `gone`. What is left is among the models the item refers to,
 *  so it stays as it is, but for the builder's title. */
function sceneWithout(scene: Record<string, unknown>, gone: ReadonlySet<string>, hide: (text: string) => string): Record<string, unknown> {
    // (kind, scope, source and sources: a trace recorded before each model had its own scope)
    const {models, sources, builder, kind, scope: _scope, source: _source, ...rest} = scene as {models?: ModelRef[]; builder?: Builder | null} & Record<string, unknown>;
    return {
        ...clean(rest, hide),
        ...(kind === undefined ? {} : {kind}),
        ...(models ? {models: models.filter((m) => !gone.has(m.path))} : {}),
        ...(sources ? {sources: strings(sources).filter((s) => !gone.has(s))} : {}),
        builder: !builder || gone.has(builder.name || builder.modelId || "") ? null : {...builder, ...(builder.name ? {name: hide(builder.name)} : {})},
    };
}

/** `trace` without `hidden`: not among its models and named in none of its texts. With `all`, without any
 *  model and without where the camera was. The versions, the renderer, the card and the window stay, as in
 *  every report: they name no model. */
export function traceWithout(trace: TraceDoc, hidden: readonly ModelRef[], all: boolean, hide: (text: string) => string): TraceDoc {
    if (!hidden.length && !all) return trace;
    const gone = new Set(hidden.map((m) => m.path));
    const events = trace.events.flatMap((e): TraceEvent[] => {
        if (all && (e.kind === "model" || e.kind === "camera")) return [];
        return [cleanEvent(e.kind === "model" ? {...e, sources: e.sources.filter((s) => !gone.has(s))} : e, hide)];
    });
    return {...trace, scene: all || !trace.scene ? null : sceneWithout(trace.scene, gone, hide), events};
}
