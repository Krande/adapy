import {showNotice} from "@/state/noticeToast";
import {RENDER_BACKEND_NAMES} from "@/state/perfStore";

/** The graphics card went away under the WebGPU viewport, and the three.js one takes its place (CanvasWrapper). */
export function tellDeviceLost(): void {
    const {three, "adacpp-native": webgpu} = RENDER_BACKEND_NAMES;
    showNotice(
        `The graphics card stopped responding. The model is now shown with ${three}. Reload the page to use ${webgpu} again.`,
        {stay: true},
    );
}
