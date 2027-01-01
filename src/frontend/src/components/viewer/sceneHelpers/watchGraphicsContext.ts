/** How long the browser gets to restore a lost WebGL context, in ms, before the user is offered a reload. */
export const RESTORE_WITHIN_MS = 5000;

/** "lost": the browser took the WebGL context away and may bring it back. "overdue": it has not, for a while. */
export type GraphicsState = "running" | "lost" | "overdue";

/** Follow the WebGL context of `canvas`: `onState` hears of each change, until the returned function is called. A
 *  viewport that lets go of its context on purpose stops watching first. (three.js itself asks the browser to restore
 *  the context, and uploads the scene again when it is back.) */
export function watchGraphicsContext(
    canvas: Pick<HTMLCanvasElement, "addEventListener" | "removeEventListener">,
    onState: (state: GraphicsState) => void,
): () => void {
    let overdue: ReturnType<typeof setTimeout> | undefined;
    const lost = () => {
        clearTimeout(overdue);
        overdue = setTimeout(() => onState("overdue"), RESTORE_WITHIN_MS);
        onState("lost");
    };
    const restored = () => {
        clearTimeout(overdue);
        onState("running");
    };
    canvas.addEventListener("webglcontextlost", lost);
    canvas.addEventListener("webglcontextrestored", restored);
    return () => {
        clearTimeout(overdue);
        canvas.removeEventListener("webglcontextlost", lost);
        canvas.removeEventListener("webglcontextrestored", restored);
    };
}
