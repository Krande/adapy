// The part of the WebGPU API that passes drawn on the renderer's own device use
// (viewport/native/nativeSelectionOutline.ts), as types.ts has the part that starts it.

/** GPUBufferUsage, GPUTextureUsage and GPUShaderStage, as the specification numbers them. */
export const BufferUsage = {CopyDst: 0x8, Index: 0x10, Vertex: 0x20, Uniform: 0x40} as const;
export const TextureUsage = {TextureBinding: 0x4, RenderAttachment: 0x10} as const;
export const ShaderStage = {Vertex: 0x1, Fragment: 0x2} as const;

export interface GpuBuffer {
    destroy(): void;
}
export interface GpuTexture {
    createView(): object;
    destroy(): void;
}
/** Objects only handed back to the API; the brand keeps one kind from being passed for another. */
export interface GpuPipeline {
    readonly __pipeline?: never;
}
export interface GpuBindGroup {
    readonly __bindGroup?: never;
}
export interface GpuBindGroupLayout {
    readonly __bindGroupLayout?: never;
}

export interface GpuRenderPass {
    setPipeline(pipeline: GpuPipeline): void;
    setBindGroup(index: number, group: GpuBindGroup): void;
    setVertexBuffer(slot: number, buffer: GpuBuffer): void;
    setIndexBuffer(buffer: GpuBuffer, format: "uint16" | "uint32"): void;
    draw(vertexCount: number): void;
    drawIndexed(indexCount: number): void;
    end(): void;
}

export interface GpuCommandEncoder {
    beginRenderPass(desc: {
        colorAttachments: {view: object; loadOp: "clear" | "load"; clearValue?: number[]; storeOp: "store" | "discard"}[];
    }): GpuRenderPass;
    finish(): object;
}

/** A device to draw with. */
export interface GpuDrawDevice {
    readonly limits: {readonly maxBufferSize: number};
    readonly queue: {
        writeBuffer(buffer: GpuBuffer, offset: number, data: ArrayBufferView): void;
        submit(commands: object[]): void;
    };
    createShaderModule(desc: {label?: string; code: string}): object;
    createBindGroupLayout(desc: {entries: {binding: number; visibility: number; buffer?: object; texture?: object}[]}): GpuBindGroupLayout;
    createPipelineLayout(desc: {bindGroupLayouts: GpuBindGroupLayout[]}): object;
    createBindGroup(desc: {layout: GpuBindGroupLayout; entries: {binding: number; resource: object}[]}): GpuBindGroup;
    createRenderPipeline(desc: {
        label?: string;
        layout: object;
        vertex: {module: object; entryPoint: string; buffers?: object[]};
        fragment: {module: object; entryPoint: string; targets: {format: string}[]};
        primitive: {topology: "triangle-list"; cullMode: "none"};
    }): GpuPipeline;
    createBuffer(desc: {size: number; usage: number}): GpuBuffer;
    createTexture(desc: {size: [number, number]; format: string; usage: number}): GpuTexture;
    createCommandEncoder(): GpuCommandEncoder;
}

export interface GpuCanvasContext {
    configure(desc: {device: GpuDrawDevice; format: string; alphaMode: "opaque" | "premultiplied"}): void;
    unconfigure(): void;
    getCurrentTexture(): GpuTexture;
}
