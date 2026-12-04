// What a saved animated sequence (./animatedSequence.ts, `@2`) keeps of a step whose value is not a
// keyframe: the changes from the step before it, as a list of operations on JSON values. A recorded
// model changes a little at a time (a row, a name, a space), so a step's changes are a small part of
// its whole document.
//
//   {op: "set",  path, value}   the value at `path` is `value` (a key or an index; an index one past
//                               the end appends). An empty path is the whole value.
//   {op: "del",  path}          the object key at `path` is gone.
//   {op: "trim", path, length}  the array at `path` keeps its first `length` items.
//
// Applying a patch copies only the objects and arrays on the paths it changes: the rest is shared with
// the value before, so a sequence read back holds each unchanged part of its model once.
//
// No React, no three.js.

export type PathKey = string | number;

export type PatchOp =
    | {op: "set"; path: PathKey[]; value: unknown}
    | {op: "del"; path: PathKey[]}
    | {op: "trim"; path: PathKey[]; length: number};

const isObject = (v: unknown): v is Record<string, unknown> => v !== null && typeof v === "object" && !Array.isArray(v);

/** `value` as JSON has it: undefined members dropped, undefined items null (what a save writes). */
export const asJson = (value: unknown): unknown => (value === undefined ? null : JSON.parse(JSON.stringify(value)));

/** Whether two JSON values are equal. */
export function jsonEqual(a: unknown, b: unknown): boolean {
    if (a === b) return true;
    if (Array.isArray(a)) {
        if (!Array.isArray(b) || a.length !== b.length) return false;
        for (let i = 0; i < a.length; i++) if (!jsonEqual(a[i], b[i])) return false;
        return true;
    }
    if (isObject(a)) {
        if (!isObject(b)) return false;
        const ka = Object.keys(a);
        if (ka.length !== Object.keys(b).length) return false;
        for (const k of ka) if (!Object.prototype.hasOwnProperty.call(b, k) || !jsonEqual(a[k], b[k])) return false;
        return true;
    }
    return false;
}

/** The operations that make `from` into `to` (both JSON values, `asJson`). */
export function diffJson(from: unknown, to: unknown, path: PathKey[] = [], ops: PatchOp[] = []): PatchOp[] {
    if (jsonEqual(from, to)) return ops;
    if (Array.isArray(from) && Array.isArray(to)) {
        const common = Math.min(from.length, to.length);
        for (let i = 0; i < common; i++) diffJson(from[i], to[i], [...path, i], ops);
        if (to.length < from.length) ops.push({op: "trim", path, length: to.length});
        for (let i = from.length; i < to.length; i++) ops.push({op: "set", path: [...path, i], value: to[i]});
        return ops;
    }
    if (isObject(from) && isObject(to)) {
        for (const k of Object.keys(from)) if (!Object.prototype.hasOwnProperty.call(to, k)) ops.push({op: "del", path: [...path, k]});
        for (const [k, v] of Object.entries(to)) {
            if (Object.prototype.hasOwnProperty.call(from, k)) diffJson(from[k], v, [...path, k], ops);
            else ops.push({op: "set", path: [...path, k], value: v});
        }
        return ops;
    }
    ops.push({op: "set", path, value: to});
    return ops;
}

// A path read from a file is checked: a key like `__proto__` would reach past the value into the
// objects every value is made from.
const UNSAFE_KEYS = new Set(["__proto__", "constructor", "prototype"]);

function checkKey(container: unknown, key: PathKey): void {
    if (Array.isArray(container)) {
        if (typeof key !== "number" || !Number.isInteger(key) || key < 0 || key > container.length) throw new Error(`Bad array index ${String(key)} in a sequence step`);
    } else if (isObject(container)) {
        if (typeof key !== "string" || UNSAFE_KEYS.has(key)) throw new Error(`Bad key ${String(key)} in a sequence step`);
    } else {
        throw new Error("A sequence step changes inside a value that is not an object or an array");
    }
}

/** `base` with `ops` applied; `base` is left as it was (what changes is copied, the rest shared). */
export function applyPatch(base: unknown, ops: readonly PatchOp[]): unknown {
    const fresh = new Set<unknown>();
    const own = <T>(node: T): T => {
        if (node === null || typeof node !== "object" || fresh.has(node)) return node;
        const copy = (Array.isArray(node) ? node.slice() : {...(node as object)}) as T;
        fresh.add(copy);
        return copy;
    };
    let root = base;
    for (const op of ops) {
        if (!op || !Array.isArray(op.path)) throw new Error("A sequence step has a change with no path");
        const path = op.path;
        if (op.op === "set" && path.length === 0) {
            root = op.value;
            continue;
        }
        // The containers down to the one changed, each its own copy.
        root = own(root);
        let parent = root as Record<PathKey, unknown>;
        const last = op.op === "trim" ? path.length : path.length - 1;
        for (let i = 0; i < last; i++) {
            checkKey(parent, path[i]);
            const child = own(parent[path[i]]);
            parent[path[i]] = child;
            parent = child as Record<PathKey, unknown>;
        }
        if (op.op === "trim") {
            if (!Array.isArray(parent) || !Number.isInteger(op.length) || op.length < 0 || op.length > parent.length) throw new Error("A sequence step trims what is not an array");
            parent.length = op.length;
        } else if (op.op === "set") {
            checkKey(parent, path[last]);
            parent[path[last]] = op.value;
        } else if (op.op === "del") {
            checkKey(parent, path[last]);
            if (Array.isArray(parent)) throw new Error("A sequence step deletes an array item (trim it)");
            delete parent[path[last]];
        } else {
            throw new Error(`Unknown change "${(op as {op: unknown}).op}" in a sequence step`);
        }
    }
    return root;
}
