// An export's frames from the three.js viewport (./frameCapture.ts): the render loop is suspended
// and the drawing buffer resized to the export's size for the run (the canvas keeps its CSS size),
// and each frame is rendered with a copy of the view camera at the export's aspect -- posed by the
// capture when it is given a pose -- and copied off the canvas, which keeps the colours, lighting and
// antialiasing on screen.

import * as THREE from "three";

import {requestRender, setRenderSuspended} from "@/state/perfStore";
import {getViewerRuntime} from "@/state/viewerRuntime";
import {drawSelectionOutline} from "@/utils/scene/selectionOutline";

import {cameraForAspect} from "../capture";
import type {BeginFrameCapture} from "./frameCapture";

/** CSS colour behind the canvas, used when the scene itself is transparent. */
function backgroundFill(renderer: THREE.WebGLRenderer, scene: THREE.Scene): string {
    if (scene.background instanceof THREE.Color) return `#${scene.background.getHexString()}`;
    if (renderer.getClearAlpha() > 0) {
        const c = new THREE.Color();
        renderer.getClearColor(c);
        return `#${c.getHexString()}`;
    }
    let el: HTMLElement | null = renderer.domElement.parentElement;
    while (el) {
        const bg = getComputedStyle(el).backgroundColor;
        if (bg && bg !== "transparent" && !bg.startsWith("rgba(0, 0, 0, 0")) return bg;
        el = el.parentElement;
    }
    return "#ffffff";
}

export const beginThreeFrameCapture: BeginFrameCapture = (size) => {
    const runtime = getViewerRuntime();
    const renderer = runtime.renderer.current;
    const scene = runtime.scene.current;
    const camera = runtime.camera.current;
    if (!renderer || !scene || !camera) return null;
    const viewSize = new THREE.Vector2();
    renderer.getSize(viewSize);
    const maxEdge = Math.min(renderer.capabilities.maxTextureSize || 4096, 8192);
    const [w, h] = size({width: viewSize.x, height: viewSize.y, maxEdge});
    const bg = backgroundFill(renderer, scene);
    const originalPixelRatio = renderer.getPixelRatio();
    // Own the renderer: no loop draws, drawing buffer at export size (CSS size kept).
    setRenderSuspended(true);
    renderer.setPixelRatio(1);
    renderer.setSize(w, h, false);
    let ended = false;
    return {
        width: w,
        height: h,
        capture: async (ctx, pose) => {
            // Without its renderer the view is gone from the page, and there is nothing more to draw with.
            if (ended || runtime.renderer.current !== renderer) return false;
            // The view camera as it is now (an animation may have moved it), at the export's aspect.
            const cam = cameraForAspect(runtime.camera.current ?? camera, w / h);
            if (pose) {
                cam.position.set(pose.eye[0], pose.eye[1], pose.eye[2]);
                cam.lookAt(pose.target[0], pose.target[1], pose.target[2]);
                if (cam instanceof THREE.PerspectiveCamera) {
                    cam.fov = pose.fovDeg;
                    cam.updateProjectionMatrix();
                }
                cam.updateMatrixWorld(true);
            }
            runtime.updateLight.current?.();
            ctx.fillStyle = bg;
            ctx.fillRect(0, 0, w, h);
            // A browser may cap the drawing buffer below what was asked for; read back what it
            // actually holds, then render and copy in the same task (the buffer is only guaranteed
            // intact until the browser composites).
            const gl = renderer.getContext();
            const bufW = gl.drawingBufferWidth;
            const bufH = gl.drawingBufferHeight;
            renderer.render(scene, cam);
            // The selection outline, as wide against the frame as against the view on screen.
            drawSelectionOutline(renderer, scene, cam, bufW / Math.max(1, viewSize.x), true);
            ctx.drawImage(renderer.domElement, 0, 0, bufW, bufH, 0, 0, w, h);
            return true;
        },
        end: () => {
            if (ended) return;
            ended = true;
            renderer.setPixelRatio(originalPixelRatio);
            renderer.setSize(viewSize.x, viewSize.y, false);
            setRenderSuspended(false);
            requestRender(); // the next loop draw puts the on-screen size back
        },
    };
};
