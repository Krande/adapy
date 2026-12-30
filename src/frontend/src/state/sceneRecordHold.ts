// Leaving the record of the last scene (utils/scene/sceneRestore.ts) as it is for a while. When the models are
// loaded again into another viewport they leave the scene first, and what is hidden, selected and looked at is not
// what the user left: a page that ends just then must restore the scene as it was before.

let holds = 0;
const released = new Set<() => void>();

/** Leave the record alone until the returned release is called. */
export function holdSceneRecord(): () => void {
    holds++;
    let held = true;
    return () => {
        if (!held) return;
        held = false;
        if (--holds === 0) released.forEach((l) => l());
    };
}

export function sceneRecordHeld(): boolean {
    return holds > 0;
}

/** Called when the last hold ends: the record may follow the scene again. Returns the unsubscribe function. */
export function onSceneRecordReleased(listener: () => void): () => void {
    released.add(listener);
    return () => void released.delete(listener);
}
