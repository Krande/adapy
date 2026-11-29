// The preliminary manifests of a browser FEA bake, handed on as the worker bake's poll does.
//
// A bake ships its manifest mesh first and again as each field lands (adapy's
// ``partial_manifests``); the Pyodide worker posts each one it uploads to the page. This
// turns that stream into calls of the same ``onPartial`` the worker bake's manifest poll
// feeds (services/feaManifestPoll.ts), with the same guarantees:
//
// * only PRELIMINARY manifests are passed on -- the final one is what the caller reads
//   from storage when the bake resolves;
// * one call at a time, in order: a load of the model is not started over one still
//   running. Manifests that arrive meanwhile collapse to the latest (each one lists every
//   field the previous did, so nothing is lost by skipping one);
// * a failing call is logged and the bake goes on; ``drain()`` waits for the last call.

export interface PreliminaryManifestFeed {
    /** One uploaded manifest's bytes (the worker's "fea-manifest" message). */
    push: (bytes: Uint8Array) => void;
    /** Resolves once every call started has finished. */
    drain: () => Promise<void>;
}

export function preliminaryManifestFeed<T extends {preliminary?: boolean}>(
    onPartial: (manifest: T) => void | Promise<void>,
    warn: (msg: string, err?: unknown) => void = (m, e) => console.warn(m, e ?? ""),
): PreliminaryManifestFeed {
    let pending: T | null = null;
    let running: Promise<void> | null = null;

    const run = async (): Promise<void> => {
        while (pending) {
            const next = pending;
            pending = null;
            try {
                await onPartial(next);
            } catch (err) {
                if ((err as {name?: string} | null)?.name === "AbortError") {
                    pending = null;
                    return;
                }
                warn("[fea] preliminary manifest not shown", err);
            }
        }
    };

    const kick = (): void => {
        if (running) return;
        running = run().finally(() => {
            running = null;
            // One pushed while the loop was winding down.
            if (pending) kick();
        });
    };

    return {
        push(bytes) {
            let manifest: T;
            try {
                manifest = JSON.parse(new TextDecoder().decode(bytes)) as T;
            } catch (err) {
                warn("[fea] uploaded manifest unreadable", err);
                return;
            }
            if (!manifest || manifest.preliminary !== true) return;
            pending = manifest;
            kick();
        },
        async drain() {
            while (running) await running;
        },
    };
}

/** Whether ``bytes`` are a finished bake's manifest: a PRELIMINARY one stored is the
 * leftover of a bake that did not finish (a closed tab), not a bake. */
export function isFinishedManifest(bytes: ArrayBuffer | Uint8Array): boolean {
    try {
        const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
        // ``preliminary`` sits right after the stamps at the top of the manifest (bake.py write_partial).
        const head = new TextDecoder().decode(u8.subarray(0, 4096));
        return !/"preliminary"\s*:\s*true/.test(head);
    } catch {
        return false;
    }
}