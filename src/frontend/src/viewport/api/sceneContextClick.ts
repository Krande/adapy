// A right-click on an object in the 3D view, announced by the viewport that picked it and answered by
// whoever owns the Scene's menu. The viewport's chunk does not import the trees the menu reads, so
// the two meet here: the menu's host registers, the viewport offers.

export interface SceneContextClick {
    /** The object under the cursor (already part of the selection when this is offered). */
    readonly model: string;
    readonly id: string;
    /** Where the menu opens, in client pixels. */
    readonly x: number;
    readonly y: number;
}

let handler: ((click: SceneContextClick) => void) | null = null;

/** Registers the one handler; returns its removal. */
export function onSceneContextClick(fn: (click: SceneContextClick) => void): () => void {
    handler = fn;
    return () => {
        if (handler === fn) handler = null;
    };
}

/** Whether somebody took it. */
export function offerSceneContextClick(click: SceneContextClick): boolean {
    if (!handler) return false;
    handler(click);
    return true;
}