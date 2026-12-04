// Copy what the page logs into the Console panel's store (state/consoleLogStore): every
// `console.debug/log/info/warn/error` call -- still passed on to the real console, which is wrapped,
// not replaced -- and uncaught errors and unhandled promise rejections, which never reach `console`
// on their own.
//
// Installed once, first thing in the entry (index.tsx), so the panel shows the start-up too. Entries
// are flushed in batches on the next animation frame (a short timer where there are no frames, and
// a timer backstop where frames are paused, as in a hidden tab): a burst of logging is one store
// update, and a logging call made while the store updates (a React warning) cannot recurse into it.
// What waits for a flush is capped like the store, so a hidden tab logging in a loop stays bounded.
//
// A logged value is turned into text at once (the caller may mutate it after), but with a budget:
// a depth, a number of keys and items, and a length, so logging a mesh or a scene graph in a hot
// path costs a few hundred characters, not a walk of the whole object.

import { appendConsoleEntries, CONSOLE_LOG_MAX, type ConsoleEntry, type ConsoleLevel } from "@/state/consoleLogStore";

/** Where frames are paused (a hidden tab), a batch still lands after this long. */
const FLUSH_BACKSTOP_MS = 250;
/** One entry's text is cut at this many characters (a dumped mesh would fill the panel). */
export const CONSOLE_MAX_TEXT = 4000;
/** An object is shown this many levels deep. */
const MAX_DEPTH = 3;
/** At most this many keys of an object, or items of an array, are shown. */
const MAX_KEYS = 30;

let installed = false;
let nextId = 1;
let pending: ConsoleEntry[] = [];
let scheduled = false;

/** Hand what is waiting to the store. Exported for tests; the capture calls it itself. */
export function flushConsoleCapture(): void {
  scheduled = false;
  const batch = pending;
  pending = [];
  appendConsoleEntries(batch);
}

function schedule(): void {
  if (scheduled) return;
  scheduled = true;
  const raf = typeof requestAnimationFrame === "function" ? requestAnimationFrame : null;
  // Both: whichever comes first flushes, the other then finds nothing (or the next batch) waiting.
  if (raf) raf(() => scheduled && flushConsoleCapture());
  setTimeout(() => scheduled && flushConsoleCapture(), raf ? FLUSH_BACKSTOP_MS : 50);
}

const cut = (text: string) => (text.length > CONSOLE_MAX_TEXT ? `${text.slice(0, CONSOLE_MAX_TEXT)}…` : text);

/** Record one entry (what the wrappers and the error listeners call). Exported for tests. */
export function recordConsoleEntry(level: ConsoleLevel, text: string, stack?: string): void {
  pending.push({ id: nextId++, t: Date.now(), level, text: cut(text), ...(stack ? { stack: cut(stack) } : {}) });
  // A hidden tab that keeps logging must not grow without bound before it flushes.
  if (pending.length > CONSOLE_LOG_MAX) pending.splice(0, pending.length - CONSOLE_LOG_MAX);
  schedule();
}

function describe(v: unknown, depth: number, seen: WeakSet<object>, budget: { left: number }): string {
  if (budget.left <= 0) return "…";
  let out: string;
  if (v === null) out = "null";
  else if (v === undefined) out = "undefined";
  else if (typeof v === "string") out = depth === 0 ? v : JSON.stringify(v.length > 200 ? `${v.slice(0, 200)}…` : v);
  else if (typeof v === "bigint") out = `${v}n`;
  else if (typeof v === "symbol") out = v.toString();
  else if (typeof v === "function") out = `[function ${v.name || "anonymous"}]`;
  else if (typeof v !== "object") out = String(v);
  else if (v instanceof Error) out = `${v.name}: ${v.message}`;
  else if (seen.has(v)) out = "[circular]";
  else if (ArrayBuffer.isView(v)) {
    const n = (v as unknown as { length?: number }).length ?? (v as ArrayBufferView).byteLength;
    out = `${v.constructor?.name ?? "TypedArray"}(${n})`;
  } else if (typeof Node !== "undefined" && v instanceof Node) out = `[${v.nodeName}]`;
  else if (depth >= MAX_DEPTH) out = Array.isArray(v) ? `[Array(${v.length})]` : "{…}";
  else {
    seen.add(v);
    const parts: string[] = [];
    if (Array.isArray(v)) {
      for (let i = 0; i < Math.min(v.length, MAX_KEYS) && budget.left > 0; i++) parts.push(describe(v[i], depth + 1, seen, budget));
      if (v.length > MAX_KEYS) parts.push(`… ${v.length - MAX_KEYS} more`);
      out = `[${parts.join(", ")}]`;
    } else {
      const entries = v instanceof Map ? [...v.entries()].map(([k, x]) => [String(k), x] as const) : Object.entries(v as object);
      for (const [k, x] of entries.slice(0, MAX_KEYS)) {
        if (budget.left <= 0) break;
        parts.push(`${JSON.stringify(k)}:${describe(x, depth + 1, seen, budget)}`);
      }
      if (entries.length > MAX_KEYS) parts.push(`… ${entries.length - MAX_KEYS} more`);
      out = `{${parts.join(",")}}`;
    }
  }
  budget.left -= out.length;
  return out;
}

/**
 * A console argument as text: strings as they are, errors as `Name: message`, objects as JSON-like
 * text with cycles marked, cut at a depth, a key count and a length. Never throws.
 */
export function formatConsoleArg(arg: unknown): string {
  try {
    return cut(describe(arg, 0, new WeakSet(), { left: CONSOLE_MAX_TEXT }));
  } catch {
    try {
      return String(arg);
    } catch {
      return "[unprintable]";
    }
  }
}

/** The stack of the first error among a call's arguments, shown when its entry is expanded. */
function stackOf(args: readonly unknown[]): string | undefined {
  for (const a of args) if (a instanceof Error && a.stack) return a.stack;
  return undefined;
}

type Wrappable = Pick<Console, ConsoleLevel>;

/**
 * Start copying console output into the Console panel's store. Idempotent. `target` and `events`
 * default to the page's own `console` and `window`; tests pass their own.
 */
export function installConsoleCapture(
  target: Wrappable = typeof console !== "undefined" ? console : (undefined as never),
  events: Pick<EventTarget, "addEventListener"> | undefined = typeof window !== "undefined" ? window : undefined,
): void {
  if (installed || !target || !events) return;
  installed = true;
  for (const level of ["debug", "log", "info", "warn", "error"] as const) {
    const original = target[level];
    target[level] = function (this: unknown, ...args: unknown[]) {
      original.apply(this ?? target, args);
      try {
        recordConsoleEntry(level, args.map(formatConsoleArg).join(" "), stackOf(args));
      } catch {
        // Capturing must never break the caller's logging.
      }
    };
  }
  events.addEventListener("error", (ev) => {
    const e = ev as ErrorEvent;
    const where = e.filename ? ` (${e.filename}:${e.lineno}:${e.colno})` : "";
    recordConsoleEntry("error", `Uncaught ${e.error ? formatConsoleArg(e.error) : e.message}${where}`, e.error instanceof Error ? e.error.stack : undefined);
  });
  events.addEventListener("unhandledrejection", (ev) => {
    const reason = (ev as PromiseRejectionEvent).reason;
    recordConsoleEntry("error", `Unhandled rejection: ${formatConsoleArg(reason)}`, reason instanceof Error ? reason.stack : undefined);
  });
}

/** Undo `installed` so a test can install again on its own console. Tests only. */
export function resetConsoleCaptureForTests(): void {
  installed = false;
  pending = [];
  scheduled = false;
}
