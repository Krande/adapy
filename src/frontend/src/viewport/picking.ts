// Picking on the three.js viewport: "what is under this pixel", answered by GpuMeshPicker /
// GpuPointPicker (WebGL id targets). Async because the pickers are loaded on first use: they pull in
// their WebGL picker workers. (The three.js-free viewport picks through its own renderer,
// viewport/native/nativeScene.ts.)
import type {GpuMeshPickResult} from "@/utils/mesh_select/GpuMeshPicker";
import type {GpuPickResult} from "@/utils/mesh_select/GpuPointPicker";

/** The model mesh + draw range (and face, with gpuFacePicking) under a client position. */
export async function pickMeshAt(clientX: number, clientY: number): Promise<GpuMeshPickResult> {
    const {gpuMeshPicker} = await import("@/utils/mesh_select/GpuMeshPicker");
    return gpuMeshPicker.pickAt(clientX, clientY);
}

/** The point (of a points object) under a client position. */
export async function pickPointAt(clientX: number, clientY: number): Promise<GpuPickResult> {
    const {gpuPointPicker} = await import("@/utils/mesh_select/GpuPointPicker");
    return gpuPointPicker.pickAt(clientX, clientY);
}
