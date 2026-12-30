// The selection outline on the three.js-free viewport (viewport/api/selectionOutlineCore.ts has how it
// is drawn). Its renderer has no pass for it and hands no target back, so the outline is drawn on a
// canvas of its own laid over the renderer's, transparent where there is no outline -- with WebGPU, on
// the device the renderer draws with: this viewport makes no WebGL context. The mask is drawn from the
// selected objects' triangles (world space, read from the model's file as the viewport reads them for
// measuring), with the renderer's camera matrices and the section planes. No three.js in this module.

import {
    BufferUsage,
    ShaderStage,
    TextureUsage,
    type GpuBindGroup,
    type GpuBindGroupLayout,
    type GpuBuffer,
    type GpuCanvasContext,
    type GpuDrawDevice,
    type GpuPipeline,
    type GpuRenderPass,
    type GpuTexture,
} from "@/viewport/adacpp/gpuTypes";
import {MAX_OUTLINE_REACH, outlineReach, outlineWidthPx, sameKey} from "@/viewport/api/selectionOutlineCore";

/** At most this many section planes cut the mask (the renderer's own limit). */
const MAX_PLANES = 6;

/** Params as 32-bit words: view, proj, planes, colour, then outline width, reach and plane count. */
const PARAM_WORDS = 16 + 16 + MAX_PLANES * 4 + 4 + 4;

/** The passes of selectionOutlineCore, in WGSL. */
const SHADERS = /* wgsl */ `
struct Params {
    view: mat4x4f,
    proj: mat4x4f,
    planes: array<vec4f, ${MAX_PLANES}>,
    color: vec4f,
    width: f32,
    reach: i32,
    planeCount: u32,
};
@group(0) @binding(0) var<uniform> params: Params;
@group(0) @binding(1) var source: texture_2d<f32>; // the mask, or the row distances

struct MaskOut {
    @builtin(position) position: vec4f,
    @location(0) world: vec3f,
};

@vertex
fn mask_vertex(@location(0) position: vec3f) -> MaskOut {
    return MaskOut(params.proj * (params.view * vec4f(position, 1.0)), position);
}

@fragment
fn mask_fragment(in: MaskOut) -> @location(0) vec4f {
    for (var i = 0u; i < params.planeCount; i++) {
        if (dot(params.planes[i].xyz, in.world) + params.planes[i].w < 0.0) { discard; } // the +normal side is kept
    }
    return vec4f(1.0);
}

@vertex
fn screen_vertex(@builtin(vertex_index) i: u32) -> @builtin(position) vec4f {
    return vec4f(f32(i & 1u) * 4.0 - 1.0, f32(i >> 1u) * 4.0 - 1.0, 0.0, 1.0); // one triangle over the view
}

// Per pixel, the distance to the nearest mask pixel on its row as distance / 255; 255 for none in reach.
@fragment
fn rows_fragment(@builtin(position) at: vec4f) -> @location(0) vec4f {
    let p = vec2i(at.xy);
    let width = i32(textureDimensions(source).x);
    var best = 255;
    for (var d = 0; d <= min(params.reach, ${MAX_OUTLINE_REACH}); d++) {
        if ((p.x - d >= 0 && textureLoad(source, vec2i(p.x - d, p.y), 0).r > 0.5) ||
            (p.x + d < width && textureLoad(source, vec2i(p.x + d, p.y), 0).r > 0.5)) {
            best = d;
            break;
        }
    }
    return vec4f(f32(best) / 255.0, 0.0, 0.0, 1.0);
}

fn row_distance(q: vec2i) -> f32 {
    return floor(textureLoad(source, q, 0).r * 255.0 + 0.5);
}

@fragment
fn ring_fragment(@builtin(position) at: vec4f) -> @location(0) vec4f {
    let p = vec2i(at.xy);
    if (row_distance(p) < 0.5) { discard; } // inside the selection: its own fill shows
    let height = i32(textureDimensions(source).y);
    let reach = min(params.reach, ${MAX_OUTLINE_REACH});
    var best = 1e9;
    for (var d = -reach; d <= reach; d++) {
        let y = p.y + d;
        if (y < 0 || y >= height) { continue; }
        let h = row_distance(vec2i(p.x, y));
        if (h > 254.5) { continue; }
        best = min(best, h * h + f32(d * d));
    }
    let alpha = clamp(params.width + 1.0 - sqrt(best), 0.0, 1.0);
    return vec4f(params.color.rgb * alpha, alpha); // premultiplied, as the canvas is composited
}
`;

/** A section plane: `normal . x + constant = 0`, the +normal side kept. */
export interface OutlinePlane {
    normal: readonly [number, number, number];
    constant: number;
}

/** The triangles to outline: xyz per vertex in the world, three indices per triangle. */
export interface OutlineGeometry {
    positions: Float32Array;
    indices: Uint32Array;
}

/** Many objects' triangles as one geometry (indices shifted to their positions). */
export function mergeOutlineGeometry(parts: readonly OutlineGeometry[]): OutlineGeometry {
    let vertices = 0;
    let indices = 0;
    for (const p of parts) {
        vertices += p.positions.length;
        indices += p.indices.length;
    }
    const positions = new Float32Array(vertices);
    const merged = new Uint32Array(indices);
    let v = 0;
    let i = 0;
    for (const p of parts) {
        positions.set(p.positions, v);
        const base = v / 3;
        for (let k = 0; k < p.indices.length; k++) merged[i + k] = p.indices[k] + base;
        v += p.positions.length;
        i += p.indices.length;
    }
    return {positions, indices: merged};
}

interface Targets {
    mask: GpuTexture;
    rows: GpuTexture;
    /** What the row-distance pass reads (the mask), and what the ring pass reads (the row distances). */
    maskInput: GpuBindGroup;
    rowsInput: GpuBindGroup;
}

/** The overlay canvas and its passes, on `device`. */
export class NativeSelectionOutline {
    readonly canvas: HTMLCanvasElement;
    private readonly context: GpuCanvasContext;
    private readonly maskPipeline: GpuPipeline;
    private readonly rowsPipeline: GpuPipeline;
    private readonly ringPipeline: GpuPipeline;
    private readonly sourceLayout: GpuBindGroupLayout;
    private readonly params: GpuBuffer;
    private readonly maskParams: GpuBindGroup;
    private positions: GpuBuffer | null = null;
    private indices: GpuBuffer | null = null;
    private targets: Targets | null = null;
    private targetSize: [number, number] = [0, 0];
    private indexCount = 0;
    private geometryVersion = 0;
    private key: number[] | null = null;
    /** Whether the canvas shows an outline now. */
    private showing = false;
    /** How many mask redraws so far. */
    maskDraws = 0;

    /** `format`: the canvas format the browser prefers. Throws when the canvas gives no WebGPU context. */
    constructor(private readonly device: GpuDrawDevice, format: string) {
        this.canvas = document.createElement("canvas");
        Object.assign(this.canvas.style, {position: "absolute", inset: "0", width: "100%", height: "100%", display: "none", pointerEvents: "none"});
        const context = this.canvas.getContext("webgpu") as GpuCanvasContext | null;
        if (!context) throw new Error("no WebGPU canvas for the selection outline");
        this.context = context;
        context.configure({device, format, alphaMode: "premultiplied"});

        const module = device.createShaderModule({label: "selection outline", code: SHADERS});
        const paramsEntry = {binding: 0, visibility: ShaderStage.Vertex | ShaderStage.Fragment, buffer: {}};
        const maskLayout = device.createBindGroupLayout({entries: [paramsEntry]});
        this.sourceLayout = device.createBindGroupLayout({entries: [paramsEntry, {binding: 1, visibility: ShaderStage.Fragment, texture: {}}]});
        const pipeline = (layout: GpuBindGroupLayout, vertex: string, fragment: string, target: string, buffers: object[] = []) =>
            device.createRenderPipeline({
                label: `selection outline ${fragment}`,
                layout: device.createPipelineLayout({bindGroupLayouts: [layout]}),
                vertex: {module, entryPoint: vertex, buffers},
                fragment: {module, entryPoint: fragment, targets: [{format: target}]},
                primitive: {topology: "triangle-list", cullMode: "none"},
            });
        const corners = {arrayStride: 12, attributes: [{shaderLocation: 0, offset: 0, format: "float32x3"}]};
        this.maskPipeline = pipeline(maskLayout, "mask_vertex", "mask_fragment", "r8unorm", [corners]);
        this.rowsPipeline = pipeline(this.sourceLayout, "screen_vertex", "rows_fragment", "r8unorm");
        this.ringPipeline = pipeline(this.sourceLayout, "screen_vertex", "ring_fragment", format);
        this.params = device.createBuffer({size: PARAM_WORDS * 4, usage: BufferUsage.Uniform | BufferUsage.CopyDst});
        this.maskParams = device.createBindGroup({layout: maskLayout, entries: [{binding: 0, resource: {buffer: this.params}}]});
    }

    /** The triangles to outline from now on; none (or empty, or more than the device's largest buffer
     *  holds) hides the outline. */
    setGeometry(geometry: OutlineGeometry | null): void {
        this.geometryVersion++;
        this.key = null;
        this.freeGeometry();
        const largest = this.device.limits.maxBufferSize;
        if (geometry && Math.max(geometry.positions.byteLength, geometry.indices.byteLength) > largest) {
            console.warn("[adacpp-native] the selection is too large to outline");
            geometry = null;
        }
        if (!geometry?.indices.length) return this.hide();
        this.positions = this.upload(geometry.positions, BufferUsage.Vertex);
        this.indices = this.upload(geometry.indices, BufferUsage.Index);
        this.indexCount = geometry.indices.length;
    }

    /** The vertices from number `first` (of the position array) on are elsewhere now; how many there are, and what
     *  they draw, stay. */
    moveVertices(positions: Float32Array, first: number): void {
        if (!this.positions || !positions.length) return;
        this.geometryVersion++;
        this.device.queue.writeBuffer(this.positions, first * 4, positions);
    }

    private upload(data: Float32Array | Uint32Array, usage: number): GpuBuffer {
        const buffer = this.device.createBuffer({size: data.byteLength, usage: usage | BufferUsage.CopyDst});
        this.device.queue.writeBuffer(buffer, 0, data);
        return buffer;
    }

    /** Whether there is anything to outline. */
    get active(): boolean {
        return this.indexCount > 0;
    }

    /** What drawing it anew takes: the mask, the row distances and the ring, the last two a triangle each. */
    get cost(): {draws: number; triangles: number} {
        return this.active ? {draws: 3, triangles: this.indexCount / 3 + 2} : {draws: 0, triangles: 0};
    }

    /** No outline on screen, and its targets freed. */
    hide(): void {
        if (this.showing) {
            this.canvas.style.display = "none";
            this.showing = false;
        }
        this.freeTargets();
    }

    /**
     * Draw the outline at `width` x `height` drawing-buffer pixels, `pxPerCss` of them per CSS pixel,
     * in `color` (sRGB channels, 0..1), for the camera `view`/`proj` (column-major, clip z 0..1) and the
     * section `planes`. Drawn only when one of those, or the geometry, changed: the canvas keeps its
     * picture until it is drawn again. `force` draws regardless, for a caller that copies the canvas in
     * the same task (a WebGPU canvas can be read only until the task that drew it ends). Returns whether
     * an outline is shown.
     */
    draw(
        view: ArrayLike<number>,
        proj: ArrayLike<number>,
        planes: readonly OutlinePlane[],
        width: number,
        height: number,
        pxPerCss: number,
        color: readonly [number, number, number],
        force = false,
    ): boolean {
        if (!this.indexCount) {
            this.hide();
            return false;
        }
        const widthPx = outlineWidthPx(pxPerCss);
        const reach = outlineReach(widthPx);
        const used = planes.slice(0, MAX_PLANES);
        const key: number[] = [this.geometryVersion, width, height, widthPx, used.length, color[0], color[1], color[2]];
        for (let i = 0; i < 16; i++) key.push(view[i], proj[i]);
        for (const p of used) key.push(p.normal[0], p.normal[1], p.normal[2], p.constant);
        if (!force && this.showing && sameKey(this.key, key)) return true;

        if (this.canvas.width !== width || this.canvas.height !== height) {
            this.canvas.width = width;
            this.canvas.height = height;
        }
        const targets = this.ensureTargets(width, height);
        const words = new Float32Array(PARAM_WORDS);
        words.set(view, 0);
        words.set(proj, 16);
        used.forEach((p, i) => words.set([p.normal[0], p.normal[1], p.normal[2], p.constant], 32 + i * 4));
        const rest = 32 + MAX_PLANES * 4;
        words.set([color[0], color[1], color[2], 1, widthPx], rest);
        new Int32Array(words.buffer).set([reach, used.length], rest + 5);
        this.device.queue.writeBuffer(this.params, 0, words);

        const encoder = this.device.createCommandEncoder();
        const pass = (target: GpuTexture, pipeline: GpuPipeline, input: GpuBindGroup, draw: (p: GpuRenderPass) => void) => {
            const p = encoder.beginRenderPass({colorAttachments: [{view: target.createView(), loadOp: "clear", clearValue: [0, 0, 0, 0], storeOp: "store"}]});
            p.setPipeline(pipeline);
            p.setBindGroup(0, input);
            draw(p);
            p.end();
        };
        pass(targets.mask, this.maskPipeline, this.maskParams, (p) => {
            p.setVertexBuffer(0, this.positions!);
            p.setIndexBuffer(this.indices!, "uint32");
            p.drawIndexed(this.indexCount);
        });
        pass(targets.rows, this.rowsPipeline, targets.maskInput, (p) => p.draw(3));
        pass(this.context.getCurrentTexture(), this.ringPipeline, targets.rowsInput, (p) => p.draw(3));
        this.device.queue.submit([encoder.finish()]);
        this.key = key;
        this.maskDraws++;
        if (!this.showing) {
            this.canvas.style.display = "block";
            this.showing = true;
        }
        return true;
    }

    private ensureTargets(width: number, height: number): Targets {
        if (this.targets && this.targetSize[0] === width && this.targetSize[1] === height) return this.targets;
        this.freeTargets();
        const make = () => this.device.createTexture({
            size: [width, height],
            format: "r8unorm",
            usage: TextureUsage.RenderAttachment | TextureUsage.TextureBinding,
        });
        const mask = make(), rows = make();
        const input = (texture: GpuTexture) => this.device.createBindGroup({
            layout: this.sourceLayout,
            entries: [{binding: 0, resource: {buffer: this.params}}, {binding: 1, resource: texture.createView()}],
        });
        this.targets = {mask, rows, maskInput: input(mask), rowsInput: input(rows)};
        this.targetSize = [width, height];
        return this.targets;
    }

    private freeTargets(): void {
        this.targets?.mask.destroy();
        this.targets?.rows.destroy();
        this.targets = null;
        this.targetSize = [0, 0];
        this.key = null;
    }

    private freeGeometry(): void {
        this.positions?.destroy();
        this.indices?.destroy();
        this.positions = null;
        this.indices = null;
        this.indexCount = 0;
    }

    /** Frees what this made; the device is the renderer's and stays. */
    dispose(): void {
        this.freeTargets();
        this.freeGeometry();
        this.params.destroy();
        this.context.unconfigure();
        this.canvas.remove();
    }
}
