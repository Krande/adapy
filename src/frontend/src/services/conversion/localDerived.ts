// Derived products this browser made and has not (yet) stored on the server.
//
// A browser conversion opened for viewing no longer waits for its upload: the pipeline leaves the
// GLB here under the derived key the server will store it at, the viewer's storage load
// (components/viewer/sceneHelpers/loadModel.ts) takes it from here instead of the network, and the
// upload runs in the background after the model is shown (./derivedCache.ts). An entry goes once
// the server holds the product; one the server would not take (no write access, too large, ...)
// stays so this session can still show it (a viewport switch reloads it), the oldest dropped first.
//
// No imports: loadModel reads this on every storage load and must not pull the conversion stack.

const KEEP_UNSTORED = 4;

interface Entry {
    bytes: Uint8Array;
    /** Resolved once a load has shown the model (noteDerivedShown). */
    shown: Promise<void>;
    markShown: () => void;
    /** The server would not take it: kept for this session only. */
    unstored: boolean;
}

const entries = new Map<string, Entry>();

function id(scope: string, key: string): string {
    return `${scope}::${key}`;
}

/** Leave `bytes` for the next storage load of (scope, key). Replaces an earlier entry. */
export function putLocalDerived(scope: string, key: string, bytes: Uint8Array): void {
    let markShown!: () => void;
    const shown = new Promise<void>((resolve) => {
        markShown = resolve;
    });
    entries.set(id(scope, key), {bytes, shown, markShown, unstored: false});
}

/** The bytes this browser made for (scope, key), if the server may not have them yet. */
export function localDerivedBytes(scope: string, key: string): Uint8Array | null {
    return entries.get(id(scope, key))?.bytes ?? null;
}

/** A load has shown (scope, key) from local bytes: its background upload may start. */
export function noteDerivedShown(scope: string, key: string): void {
    entries.get(id(scope, key))?.markShown();
}

/** Resolves when (scope, key) has been shown, or at once when nothing is waiting for it. */
export function derivedShown(scope: string, key: string): Promise<void> {
    return entries.get(id(scope, key))?.shown ?? Promise.resolve();
}

/** The server holds (scope, key) now: storage loads read it from there. */
export function dropLocalDerived(scope: string, key: string): void {
    entries.delete(id(scope, key));
}

/** The server would not take (scope, key): keep it for this session, the oldest few only. */
export function keepLocalDerivedUnstored(scope: string, key: string): void {
    const entry = entries.get(id(scope, key));
    if (!entry) return;
    entry.unstored = true;
    const unstored = [...entries.entries()].filter(([, e]) => e.unstored);
    for (const [k] of unstored.slice(0, Math.max(0, unstored.length - KEEP_UNSTORED))) entries.delete(k);
}

/** Tests only. */
export function clearLocalDerived(): void {
    entries.clear();
}
