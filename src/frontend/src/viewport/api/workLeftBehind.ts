// What a viewport that has left the page still has to draw: the frames it handed over before are drawn all the
// same, and slow down what is drawn meanwhile. A viewport says so here as it goes. No three.js in this module.

const left = new Set<Promise<unknown>>();

/** A viewport is gone from the page, and `done` settles when the last frame it asked for is drawn. */
export function leaveWorkBehind(done: Promise<unknown>): void {
    left.add(done);
    const settle = () => void left.delete(done);
    done.then(settle, settle);
}

/** Whether a viewport that is gone is still being drawn for. */
export const workLeftBehind = (): boolean => left.size > 0;
