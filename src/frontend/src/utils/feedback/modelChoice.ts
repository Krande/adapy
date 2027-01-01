// Which models a feedback item refers to: what is open, until the user changes it in the form. Pure.

/** One model: a stored file, a file from the user's own computer, published or generated geometry
 *  ("other"), or the procedural model open in the builder. */
export interface ModelRef {
    kind: "stored" | "local" | "other" | "builder";
    /** The key of a stored file; the name of anything else. */
    path: string;
    /** The scope a stored file is in, as the routes take it. */
    scope?: string;
    /** What the browser knows of the version it opened. */
    claimed?: {size?: number; last_modified?: string};
}

/** What the user changed; null while the item follows what is open. */
export interface ModelChoice {
    /** Instead of what is open. */
    models: readonly ModelRef[];
    /** Taken out, or changed for another: named nowhere in what is sent. */
    out: readonly ModelRef[];
    /** Neither a model nor how the view looks is sent. */
    leaveOut: boolean;
}

/** As many as the server takes (`report_model.MODELS_MAX`). */
export const MODELS_MAX = 50;

export const sameModel = (a: ModelRef, b: ModelRef) => a.kind === b.kind && a.path === b.path && a.scope === b.scope;
const without = (list: readonly ModelRef[], refs: readonly ModelRef[]) => list.filter((m) => !refs.some((r) => sameModel(r, m)));

/** The models the item refers to. */
export function referredModels(choice: ModelChoice | null, open: readonly ModelRef[]): readonly ModelRef[] {
    return choice ? (choice.leaveOut ? [] : choice.models) : open;
}

/** What must not be named in what is sent. */
export function hiddenModels(choice: ModelChoice | null, open: readonly ModelRef[]): readonly ModelRef[] {
    if (!choice) return [];
    const all = [...choice.out, ...open, ...(choice.leaveOut ? choice.models : [])];
    return without(all, referredModels(choice, open)).filter((m, i, list) => list.findIndex((x) => sameModel(x, m)) === i);
}

export function takeOut(choice: ModelChoice | null, open: readonly ModelRef[], ref: ModelRef): ModelChoice {
    return {models: without(referredModels(choice, open), [ref]), out: [...without(choice?.out ?? [], [ref]), ref], leaveOut: false};
}

/** `by` in place of `ref`, or beside the others without one. */
export function putModel(choice: ModelChoice | null, open: readonly ModelRef[], ref: ModelRef | null, by: ModelRef): ModelChoice {
    const now = referredModels(choice, open);
    const at = ref ? now.findIndex((m) => sameModel(m, ref)) : -1;
    const models = at < 0 ? [...without(now, [by]), by] : [...without(now.slice(0, at), [by]), by, ...without(now.slice(at + 1), [by])];
    const out = without(ref && !sameModel(ref, by) ? [...(choice?.out ?? []), ref] : (choice?.out ?? []), [by]);
    return {models, out, leaveOut: false};
}

export function leaveOut(choice: ModelChoice | null, open: readonly ModelRef[]): ModelChoice {
    return {models: referredModels(choice, open), out: choice?.out ?? [], leaveOut: true};
}

const isRecord = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);

function readRef(v: unknown): ModelRef | null {
    if (!isRecord(v) || typeof v.path !== "string" || !v.path) return null;
    if (!["stored", "local", "other", "builder"].includes(v.kind as string)) return null;
    if (v.kind === "stored" ? typeof v.scope !== "string" : v.scope !== undefined) return null;
    return v as unknown as ModelRef;
}

/** The models to share, kept in the browser; none when they are none this version knows. */
export function readShared(v: unknown): ModelRef[] {
    const refs = Array.isArray(v) ? v.map(readRef) : [];
    return refs.includes(null) ? [] : (refs as ModelRef[]);
}

/** A choice kept in the browser, or null when it is none this version knows. */
export function readChoice(v: unknown): ModelChoice | null {
    if (!isRecord(v) || !Array.isArray(v.models) || !Array.isArray(v.out) || typeof v.leaveOut !== "boolean") return null;
    const [models, out] = [v.models.map(readRef), v.out.map(readRef)];
    return models.includes(null) || out.includes(null) ? null : {models: models as ModelRef[], out: out as ModelRef[], leaveOut: v.leaveOut};
}

/** The name shown for a model: a path's last part. */
export const modelName = (ref: Pick<ModelRef, "path">) => ref.path.split("/").filter(Boolean).pop() ?? ref.path;

/** Why how the view looks isn't sent, or null when it is: it is a view of the models referred to only
 *  while one of them is open. The one place that decides it, for the form and for what is sent. */
export function whyNoView(choice: ModelChoice | null, open: readonly ModelRef[]): string | null {
    if (choice?.leaveOut) return "it is left out";
    const refs = referredModels(choice, open).slice(0, MODELS_MAX);
    if (refs.some((r) => open.some((o) => sameModel(o, r)))) return null;
    if (!refs.length) return open.length ? "no model is chosen" : "no model is open";
    return refs.length === 1 ? "this file isn't open" : "none of these files is open";
}

/** The form's one line. */
export function modelLine(choice: ModelChoice | null, open: readonly ModelRef[]): string {
    if (choice?.leaveOut) return "Model and view left out";
    const refs = referredModels(choice, open);
    const view = whyNoView(choice, open) ? "" : ", with the view";
    if (!refs.length) return choice ? "No model" : "No model open";
    const more = refs.length > 1 ? ` and ${refs.length - 1} more` : "";
    return `Model: ${modelName(refs[0])}${more}${view}`;
}
