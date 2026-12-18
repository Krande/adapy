// The settings a frame recording keeps (frameRecorder.ts `SettingsSource`): every Performance setting (the
// stats panel's knobs among them) and the camera's glide -- as they were when it started, and each change
// while it ran, so toggling knobs during one recording is an A/B the report measures per stretch.
// No three.js here.
import {usePerfStore} from "@/state/perfStore";
import {useCameraControlsStore} from "@/state/cameraControlsStore";
import type {Settings, SettingsSource} from "./frameRecorder";

export function currentSettings(): Settings {
    const out: Settings = {};
    for (const [key, value] of Object.entries(usePerfStore.getState())) {
        if (typeof value === "boolean" || typeof value === "number" || typeof value === "string") out[key] = value;
    }
    out.cameraDamping = useCameraControlsStore.getState().mapping.damping;
    out.devicePixelRatio = typeof window === "undefined" ? null : window.devicePixelRatio;
    return out;
}

export const recordedSettings: SettingsSource = {
    read: currentSettings,
    subscribe(onChange) {
        const offPerf = usePerfStore.subscribe(onChange);
        const offCamera = useCameraControlsStore.subscribe(onChange);
        // A window dragged to another monitor changes what a frame costs as much as any knob.
        const onResize = () => onChange();
        if (typeof window !== "undefined") window.addEventListener("resize", onResize);
        return () => {
            offPerf();
            offCamera();
            if (typeof window !== "undefined") window.removeEventListener("resize", onResize);
        };
    },
};
