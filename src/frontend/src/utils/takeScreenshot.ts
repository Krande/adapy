import * as THREE from 'three';
import {getViewerRuntime} from "@/state/viewerRuntime";
import {cameraForAspect, captureViewport} from "@/viewport/capture";
import {downloadCanvas} from "@/utils/downloadCanvas";

const SCREENSHOT_WIDTH = 1920;
const SCREENSHOT_HEIGHT = 1080;

const DEFAULT_NAME = 'screenshot.png';

/** The picture from the adacpp WebGPU image, when that renderer is on screen and captures are
 *  handed over to it. Null: three.js takes it. */
function adacppScreenshotCanvas(scene: THREE.Scene, camera: THREE.Camera, width: number, height: number): HTMLCanvasElement | null {
    const viewport = captureViewport();
    if (!viewport) return null;
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;
    getViewerRuntime().updateLight.current?.();
    const cam = cameraForAspect(camera, width / height);
    if (!viewport.captureInto(ctx, scene, cam, width, height)) return null;
    return canvas;
}

/** The view as a canvas of `width` x `height`, from whichever renderer is on screen; null when no
 *  view is up (no renderer, scene or camera yet). */
export function screenshotCanvas(width = SCREENSHOT_WIDTH, height = SCREENSHOT_HEIGHT): HTMLCanvasElement | null {
    const renderer = getViewerRuntime().renderer.current;
    const scene = getViewerRuntime().scene.current;
    const camera = getViewerRuntime().camera.current;
    if (!renderer || !scene || !camera) return null;
    return adacppScreenshotCanvas(scene, camera, width, height) ?? renderHighResCanvas(renderer, scene, camera, false, width, height);
}

/** Save the view as a PNG, as `fileName`. */
export async function takeScreenshot(fileName = DEFAULT_NAME) {
    const canvas = screenshotCanvas();
    if (!canvas) {
        console.error("No view to take a screenshot of (renderer, scene or camera missing)");
        return;
    }
    downloadCanvas(canvas, fileName);
}


export async function takeHighResScreenshot(
    renderer: THREE.WebGLRenderer,
    scene: THREE.Scene,
    camera: THREE.Camera,
    transparentBackground = false, // <-- optional flag
    fileName = DEFAULT_NAME,
) {
    downloadCanvas(renderHighResCanvas(renderer, scene, camera, transparentBackground), fileName);
}

function renderHighResCanvas(
    renderer: THREE.WebGLRenderer,
    scene: THREE.Scene,
    camera: THREE.Camera,
    _transparentBackground = false,
    width = SCREENSHOT_WIDTH,
    height = SCREENSHOT_HEIGHT,
): HTMLCanvasElement {
    const renderTarget = new THREE.WebGLRenderTarget(width, height, {
        type: THREE.UnsignedByteType,
        // As the screen: without it the picture is read back in linear colour, and comes out dark.
        colorSpace: THREE.SRGBColorSpace,
    });

    const originalRenderTarget = renderer.getRenderTarget();
    const originalSize = new THREE.Vector2();
    renderer.getSize(originalSize);

    if (camera instanceof THREE.PerspectiveCamera) {
        camera.aspect = width / height;
        camera.updateProjectionMatrix();
    }
    if (getViewerRuntime().updateLight.current)
        getViewerRuntime().updateLight.current!()
    renderer.setSize(width, height);
    renderer.setRenderTarget(renderTarget);
    renderer.render(scene, camera);

    const pixelBuffer = new Uint8Array(width * height * 4);
    renderer.readRenderTargetPixels(renderTarget, 0, 0, width, height, pixelBuffer);

    const tempCanvas = document.createElement('canvas');
    tempCanvas.width = width;
    tempCanvas.height = height;
    const ctx = tempCanvas.getContext('2d');
    if (!ctx) {
        throw new Error('Failed to get 2D context');
    }

    const imageData = ctx.createImageData(width, height);

    for (let y = 0; y < height; y++) {
        for (let x = 0; x < width; x++) {
            const srcIndex = ((height - y - 1) * width + x) * 4;
            const destIndex = (y * width + x) * 4;
            const r = pixelBuffer[srcIndex];
            const g = pixelBuffer[srcIndex + 1];
            const b = pixelBuffer[srcIndex + 2];
            const a = pixelBuffer[srcIndex + 3];

            if (a > 0) {
                imageData.data[destIndex] = Math.min(255, Math.round(r * 255 / a));
                imageData.data[destIndex + 1] = Math.min(255, Math.round(g * 255 / a));
                imageData.data[destIndex + 2] = Math.min(255, Math.round(b * 255 / a));
            } else {
                imageData.data[destIndex] = 0;
                imageData.data[destIndex + 1] = 0;
                imageData.data[destIndex + 2] = 0;
            }

            imageData.data[destIndex + 3] = a;
        }
    }

    ctx.putImageData(imageData, 0, 0);

    renderer.setRenderTarget(originalRenderTarget);
    renderer.setSize(originalSize.x, originalSize.y);

    if (camera instanceof THREE.PerspectiveCamera) {
        camera.aspect = originalSize.x / originalSize.y;
        camera.updateProjectionMatrix();
    }

    renderTarget.dispose();
    return tempCanvas;
}
