import type * as THREE from "three";

import {dropSelectionOutline} from "@/utils/scene/selectionOutline";
import {leaveWorkBehind} from "@/viewport/api/workLeftBehind";

/** Milliseconds between two looks at whether the queued frames are drawn. */
const LOOK_MS = 50;

const releases = new WeakMap<THREE.WebGLRenderer, Promise<void>>();
/** The renderers whose frames are waited for, each with what calls its release off. */
const waiting = new Map<THREE.WebGLRenderer, () => void>();

/** Take `renderer` off the page and give back what it holds of the graphics card, its WebGL context with it.
 *  `dispose()` alone leaves the context and its memory alive until the canvas is garbage collected, and losing the
 *  context makes the page wait for every frame still queued in it. So nothing is drawn with it from here on, and
 *  the context goes once those frames are done: then the promise resolves. A renderer is released once, unless it is
 *  taken back meanwhile. */
export function releaseThreeRenderer(renderer: THREE.WebGLRenderer): Promise<void> {
    let done = releases.get(renderer);
    if (!done) {
        done = release(renderer);
        releases.set(renderer, done);
        leaveWorkBehind(done);
    }
    return done;
}

/** The renderer released last whose context is still there, to go on with; null when there is none. A second context
 *  made beside it would wait for all its frames, and the page with it. The caller gives it its size and its place. */
export function takeBackThreeRenderer(): THREE.WebGLRenderer | null {
    const renderer = [...waiting.keys()].pop();
    if (!renderer) return null;
    waiting.get(renderer)!();
    return renderer.getContext().isContextLost() ? takeBackThreeRenderer() : renderer;
}

function release(renderer: THREE.WebGLRenderer): Promise<void> {
    const canvas = renderer.domElement;
    const gl = renderer.getContext() as WebGL2RenderingContext;
    const {render} = renderer;
    renderer.render = () => {};
    dropSelectionOutline(renderer);
    canvas.remove();
    return new Promise((resolve, reject) => {
        let timer: ReturnType<typeof setTimeout> | undefined;
        const stopWaiting = () => {
            clearTimeout(timer);
            canvas.removeEventListener("webglcontextlost", onLost, true);
            waiting.delete(renderer);
        };
        const finish = () => {
            stopWaiting();
            try {
                // Before the context goes: three.js then no longer listens for a lost one, and reports nothing.
                // What it lets go of is this renderer's own, also when another one draws the scene by now.
                renderer.dispose();
                if (!gl.isContextLost()) renderer.forceContextLoss();
                resolve();
            } catch (err) {
                reject(err);
            }
        };
        // Lost by itself meanwhile: kept from three.js, which would report it and have the browser restore it.
        const onLost = (event: Event) => {
            event.stopImmediatePropagation();
            finish();
        };
        canvas.addEventListener("webglcontextlost", onLost, true);
        const fence = gl.isContextLost() ? null : gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0);
        if (!fence) return finish();
        gl.flush();
        waiting.set(renderer, () => {
            stopWaiting();
            gl.deleteSync(fence);
            renderer.render = render;
            releases.delete(renderer);
            resolve(); // its frames are the view's own again
        });
        const look = () => {
            // Asks and does not wait; the answer only changes between two tasks of the page.
            if (gl.isContextLost() || gl.getSyncParameter(fence, gl.SYNC_STATUS) === gl.SIGNALED) finish();
            else timer = setTimeout(look, LOOK_MS);
        };
        timer = setTimeout(look, 0);
    });
}
