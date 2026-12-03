// Waiting for a moment of the playback clock to be on screen. Most tracks show a moment at once
// (`show(t)` is synchronous), but some put back state that takes a while -- an animated sequence
// loading a compiled result from storage. Such a track registers a settler: what resolves once
// everything it was asked to show is shown. An export (utils/scene/fea/animationExport) seeks the
// clock, then awaits `settlePlayback()` before it captures the frame. Dependency-free.

const settlers = new Set<() => Promise<void>>();

/** Add a settler; returns the function that removes it. */
export function registerPlaybackSettler(settle: () => Promise<void>): () => void {
    settlers.add(settle);
    return () => void settlers.delete(settle);
}

/** Resolves once every track has shown the moment last asked for. */
export async function settlePlayback(): Promise<void> {
    // A settler may start more work while another finishes: settle until all are quiet at once.
    for (let round = 0; round < 8; round++) {
        const pending = [...settlers].map((s) => s().catch(() => undefined));
        if (!pending.length) return;
        await Promise.all(pending);
    }
}
