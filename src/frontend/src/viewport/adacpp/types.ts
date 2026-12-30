// The embind surface of adacpp_render.wasm (adacpp src/render/wasm_bindings.cpp). Pointers are byte
// addresses into the module heap; the caller owns and frees them.

export interface AdacppStats {
    geometries: number;
    instances: number;
    clustersTotal: number;
    clustersDrawn: number;
    trianglesTotal: number;
    trianglesDrawn: number;
    /** Clusters dropped by the occlusion test (GPU culling only). */
    clustersOccluded: number;
    /** Culled on the GPU (two-pass occlusion, large scenes): drawn / occluded counts are read back
     *  asynchronously via readCullStats; stats() has them as zero, or a few frames late with GPU timing on. */
    gpuCulled: boolean;
    drawCalls: number;
    cullMs: number;
    /** GPU timing: the frame (a serial) the pass times are from, a few frames back; 0 none yet. */
    gpuTimingFrame?: number;
    /** With GPU culling: the frame the drawn counts (clusters, triangles, occluded) are from; 0 none. */
    gpuCountsFrame?: number;
    /** ms on the GPU of each timed pass of that frame, by name (cull_early, early, hzb_cull_late, late, ...). */
    gpuPassMs?: Record<string, number>;
    /** ms from that frame's first pass start to its last pass end. */
    gpuSpanMs?: number;
    lineChunksDrawn?: number;
    lineChunksFar?: number;
    lineVerticesDrawn?: number;
}

/** loadGlb's options (adacpp glb_scene.h GlbOptions); all optional. Colours are linear RGBA. */
export interface LoadGlbOptions {
    yUp?: boolean;
    lineWidth?: number;
    memberWidth?: number;
    pointSize?: number;
    lineColor?: [number, number, number, number];
    doubleSided?: boolean;
    /** Mark single-sided surfaces as closed solids, so setSectionCaps fills their cut. */
    sectionCaps?: boolean;
    /** Above 0: also draw the viewer's feature edges (boundary + folds over this angle, degrees). */
    featureEdgeAngleDeg?: number;
    /** Return each added geometry's world-space positions. */
    keepPositions?: boolean;
    /** Added to everything loaded, in double precision before positions become 32-bit: the scene's
     *  placement (viewport/api/sceneFrame). */
    offset?: [number, number, number];
    /** Read the file's node animations: a node that moves stays an instance of its own, placed by
     *  `setAnimationTime`. A file without animations loads as without the option. */
    animations?: boolean;
    /** Add the file's visual effects (its scene extras' "ada_effects": point lights, particle
     *  emitters, emissive ramps on its objects); `LoadedGlb.effects` names them. A module without
     *  effects ignores it. */
    effects?: boolean;
    /** With `effects`: also take the file's own post-processing and environment settings, over the
     *  viewer's. */
    effectsLook?: boolean;
}

/** What `loadGlb({effects})` or `applyEffects` added: `removeEffects(set)` takes it off again. */
export interface LoadedEffects {
    set: number;
    lights: number[];
    emitters: number[];
    ramps: number[];
    /** Emissive targets that named no object of the model. */
    unresolved: string[];
    hasPost: boolean;
    hasEnvironment: boolean;
}

/** `setPost`'s settings (adacpp effects.h PostSettings); what is left out is off / the default. */
export interface PostSettings {
    hdr?: boolean;
    toneMapping?: "none" | "neutral" | "aces";
    exposure?: number;
    bloom?: boolean;
    bloomThreshold?: number;
    bloomKnee?: number;
    bloomStrength?: number;
    bloomRadius?: number;
}

/** Image-based lighting (adacpp effects.h EnvironmentDesc). */
export interface EnvironmentSettings {
    enabled?: boolean;
    intensity?: number;
    /** Radians about `up`. */
    rotation?: number;
    up?: [number, number, number];
}

/** One geometry loadGlb added, with its instance. */
export interface LoadedGlbGeometry {
    geometry: number;
    instance: number;
    topology: number;
    vertexCount: number;
    vertexColors: boolean;
    featureEdges: boolean;
    /** The object (an index into `LoadedGlb.objects`) each of its segments draws; -1 for none. */
    segmentObjects: Int32Array;
    /** The animated node (an index into `LoadedGlb.animatedNodes`' nodes) this geometry is the
     *  instance of; -1 when it is merged with the rest. Absent from a module without animations. */
    node?: number;
    positions?: Float32Array;
    /** Its index buffer (into `positions`), with keepPositions. */
    indices?: Uint32Array;
}

export interface LoadedGlb {
    /** min xyz, max xyz of what was loaded. */
    bounds: [number, number, number, number, number, number];
    featureEdges: number;
    geometries: LoadedGlbGeometry[];
    /** The model's objects, parents before children. */
    objects: LoadedGlbObjects;
    /** True when the objects are the GLB's nodes (ids are node indices), not adapy's object ids. */
    nodeObjects: boolean;
    /** The scene's extras and the root `ADA_EXT_data` extension, as the JSON text the GLB holds ("" if absent). */
    extras: string;
    adaExtData: string;
    /** The file's animations as a set the `animation*` calls take; -1 when it has none (or they
     *  were not asked for). Absent from a module without animations. */
    animationSet?: number;
    animations?: {name: string; duration: number}[];
    /** The nodes that are placed by the animations. */
    animatedNodes?: Int32Array;
    /** With `effects`: what the file's effects added (absent from a module without effects). */
    effects?: LoadedEffects;
    /** With `effects`: why the file's effects could not be read, when they could not. */
    effectsError?: string;
}

/** The objects of a loaded GLB as parallel tables, `count` long. */
export interface LoadedGlbObjects {
    count: number;
    ids: string[];
    names: string[];
    /** Index of each object's parent, -1 for a root. */
    parents: Int32Array;
    /** 6 per object: min xyz, max xyz in world space, of the object and everything below it. Inverted
     *  (min > max) when nothing of it is drawn. */
    bounds: Float32Array;
    triangles: Uint32Array;
    /** Object i draws the (instance, segment) pairs `segments[2k], segments[2k + 1]` for k in
     *  `segmentOffsets[i] .. segmentOffsets[i + 1]`. */
    segmentOffsets: Uint32Array;
    segments: Uint32Array;
}

/** The renderer's own camera, as `cameraPose()` reports it. Angles in degrees. */
export interface CameraPoseInfo {
    eye: [number, number, number];
    target: [number, number, number];
    up: [number, number, number];
    fov: number;
    orthographic: boolean;
    orthoHeight: number;
    azimuth: number;
    elevation: number;
    roll: number;
    distance: number;
}

export interface WebRendererApi {
    resize(width: number, height: number): void;
    render(): void;
    /** A GLB through adacpp's own reader (the one the offscreen posters use); its bytes at `bytes`. */
    loadGlb(bytes: number, length: number, opts: LoadGlbOptions): LoadedGlb;
    /** Upload what `module.prepareGlb` answered (its bytes at `blob`, 8-byte aligned): the same
     *  result as `loadGlb` of that file with those options. Throws for bytes that are not a prepared
     *  GLB of this build. Absent on a module that predates it. */
    loadPreparedGlb?(blob: number, length: number, opts: Pick<LoadGlbOptions, "effects" | "effectsLook">): LoadedGlb;
    addGeometry(
        topology: number,
        positions: number,
        vertexCount: number,
        normals: number,
        colors: number,
        morph: number,
        indices: number,
        indexCount: number,
        segments: number,
        segmentCount: number,
        /** Lines: distance along the line per vertex (heap pointer, 0 = none), for dashes. */
        distances: number,
    ): number;
    updateColors(geometry: number, colors: number, count: number): void;
    updateMorph(geometry: number, morph: number, vertexCount: number): void;
    removeGeometry(geometry: number): void;
    segmentCount(geometry: number): number;
    addInstance(geometry: number): number;
    setInstance(
        instance: number,
        matrix: number,
        r: number,
        g: number,
        b: number,
        a: number,
        flags: number,
        morphInfluence: number,
        metalness: number,
        roughness: number,
        specular: boolean,
        /** Lines: width, points: diameter, in device pixels; above 1 they draw as quads. */
        lineWidth: number,
        /** Dashed lines: dash and gap lengths in the geometry's distance units; dash 0 = solid. */
        dash: number,
        gap: number,
    ): void;
    setSegmentStates(instance: number, packed: number, count: number): void;
    removeInstance(instance: number): void;
    /** Place an instance: a column-major 4x4 at `matrix` (heap pointer). Its other state stays. */
    setInstanceMatrix(instance: number, matrix: number): void;
    /** three.js' renderOrder for a transparent or on-top instance; kept by setInstance. Absent on a
     *  module that predates it (it then draws transparent instances in the order they were added). */
    setInstanceRenderOrder?(instance: number, order: number): void;
    /** Faces of a `DepthOffset` instance: how far, in world units, they come towards the camera at least. Kept by
     *  setInstance. Absent from a module built before it. */
    setInstanceDepthReach?(instance: number, reach: number): void;
    instanceMatrix(instance: number): Float32Array;
    // Node animations of a loaded GLB (`LoadGlbOptions.animations`), by the set `loadGlb` returned.
    // `clear()` forgets every set; a call with a set that is gone throws.
    animationCount(set: number): number;
    animationName(set: number, animation: number): string;
    /** Seconds. */
    animationDuration(set: number, animation: number): number;
    /** Put the set's nodes where `animation` has them at `seconds`; animation -1 is the rest pose. */
    setAnimationTime(set: number, animation: number, seconds: number): void;
    /** Where the set's animated nodes are now: 16 numbers per entry of `animatedNodes`. */
    animationNodeMatrices(set: number): Float32Array;
    removeAnimations(set: number): void;
    clear(): void;
    setCamera(view: number, proj: number, orthographic: boolean): void;
    // The renderer's own camera. With setCameraControlled(true), render() and pick() draw from it and
    // setCamera is ignored. Pixels are drawing-buffer pixels (x right, y down); angles are degrees;
    // `seconds` > 0 moves there over that time, driven by cameraUpdate.
    setCameraControlled(on: boolean): void;
    /** Half a turn per viewport height. */
    cameraOrbit(dx: number, dy: number): void;
    /** What is at the target's depth follows the pointer. */
    cameraPan(dx: number, dy: number): void;
    /** Multiplies the distance: below 1 moves in. */
    cameraZoom(factor: number): void;
    /** As cameraZoom, keeping what is under the pixel (at the target's depth) under it. */
    cameraZoomAt(factor: number, x: number, y: number): void;
    cameraRoll(angleDeg: number): void;
    /** Frame a box, keeping the viewing direction. `margin` 0 is the default (1.15). */
    cameraFit(x0: number, y0: number, z0: number, x1: number, y1: number, z1: number, margin: number, seconds: number): void;
    /** front, back, left, right, top, bottom or iso; false for a name it does not know. */
    cameraView(name: string, seconds: number): boolean;
    cameraSetOrientation(azimuthDeg: number, elevationDeg: number, rollDeg: number, seconds: number): void;
    cameraPose(): CameraPoseInfo;
    /** Put the camera at `eye`, looking at `target`, with `up` deciding its roll. `orthoHeight` 0
     *  derives it; `seconds` > 0 moves there over that time. */
    cameraSetPose(
        ex: number, ey: number, ez: number, tx: number, ty: number, tz: number, ux: number, uy: number, uz: number,
        fovDeg: number, orthographic: boolean, orthoHeight: number, seconds: number,
    ): void;
    /** The camera's view and projection (column-major, clip z 0..1) for the canvas' aspect. */
    cameraMatrices(): {view: Float32Array; proj: Float32Array};
    cameraSetOrthographic(on: boolean): void;
    /** Exact near and far planes; (0, 0) goes back to the renderer's own. Absent on a module that
     *  predates it. */
    cameraSetClipRange?(near: number, far: number): void;
    cameraSetUpAxis(axis: "z" | "y"): void;
    /** The share of a drag's speed kept per 1/60 s after it is released; 0 stops dead. */
    cameraSetDamping(inertia: number): void;
    /** Feature-edge chunks under this radius on screen (px) are drawn as plain lines instead of the
     *  depth-exact strips (12 vertices an edge for 2). 0: strips everywhere. Renderer default 48.
     *  Missing on a module before it. */
    setEdgeLod?(farRadiusPx: number): void;
    /** GPU pass timing by timestamp queries (needs the device's timestamp-query feature): 0 off, 1 each pass
     *  (default where the feature is), 2 also the last pass split into triangles / the rest. Missing before it. */
    setGpuTiming?(mode: number): void;
    /** Feature edges whose faces are both under this width on screen (px) are left out. 0: every edge
     *  is drawn. Renderer default 1.5. Missing on a module before it. */
    setEdgeMinFace?(minFacePx: number): void;
    /** Samples per pixel of the scene: 4 (antialiased, the default) or 1. Missing on a module before it. */
    setSampleCount?(samples: number): void;
    /** Advance transitions and glides by `dtSeconds`; true while the camera is still moving. */
    cameraUpdate(dtSeconds: number): boolean;
    cameraMoving(): boolean;
    setBackground(r: number, g: number, b: number): void;
    setLighting(ambient: number, diffuse: number): void;
    setCulling(frustum: boolean, cone: boolean, occlusion: boolean): void;
    /** `count` section planes as (nx, ny, nz, constant) floats at `planes` (heap pointer); at most 6. */
    setClipPlanes(planes: number, count: number): void;
    /** Fill the cut of every `Capped` instance (closed, single-sided solids) on each section plane. */
    setSectionCaps(enabled: boolean): void;
    /** One colour for every cap (linear rgb); `a` 0 goes back to each instance's own colour. */
    setSectionCapColor(r: number, g: number, b: number, a: number): void;
    /** A texture from RGBA8 pixels at `rgba` (heap pointer): top row first, sRGB, straight alpha, as
     *  `getImageData().data`. */
    addTexture(rgba: number, width: number, height: number): number;
    /** As `addTexture`, without a mip chain: for pixels that are replaced often. */
    addPlainTexture(rgba: number, width: number, height: number): number;
    /** New pixels: written in place at the size it has, made again under the same id at another. */
    updateTexture(texture: number, rgba: number, width: number, height: number): void;
    removeTexture(texture: number): void;
    addSprite(): number;
    /** A camera-facing quad as three.js' Sprite: world anchor, `sprite.scale`, `sprite.center`, rotation
     *  (radians), tint (linear rgb, a = opacity), SpriteFlag bits, and three's renderOrder. `texture`
     *  NO_TEXTURE draws the tint alone. */
    setSprite(
        sprite: number, texture: number, x: number, y: number, z: number, scaleX: number, scaleY: number,
        centerX: number, centerY: number, rotation: number, r: number, g: number, b: number, a: number,
        flags: number, renderOrder: number,
    ): void;
    removeSprite(sprite: number): void;
    addQuad(): number;
    /** A textured rectangle in the world: `matrix` (heap pointer, column-major 4x4) places the unit
     *  square (x and y from -0.5 to 0.5, z 0), and the texture's top row lies on its y = +0.5 edge.
     *  Unlit, blended with each pixel's own alpha, seen from both sides, never picked. Tint is linear
     *  rgb, `a` the opacity; `texture` NO_TEXTURE draws the tint alone. Flags read: Hidden, Clipped,
     *  DepthOffset, OnTop and Nearest of InstanceFlag. `clear()` drops every quad. */
    setQuad(quad: number, texture: number, matrix: number, r: number, g: number, b: number, a: number, flags: number, renderOrder: number): void;
    removeQuad(quad: number): void;
    pick(x: number, y: number, width: number, height: number, callback: (r: RawPick) => void): void;
    /** Same as `pick`, skipping the second corner-snap render pass when only surface/id pick is needed. */
    pickFast?(x: number, y: number, width: number, height: number, callback: (r: RawPick) => void): void;
    stats(): AdacppStats;
    readCullStats(callback: (s: AdacppStats) => void): void;
    // Visual effects (adacpp docs/render_effects.md). Absent from a module older than them: check
    // before calling. The object arguments take the keys of the "ada_effects" schema.
    /** HDR target, tone mapping, exposure, bloom. `{}` is everything off: the renderer as before. */
    setPost?(settings: PostSettings): void;
    /** Image-based lighting from the environment (a procedural studio unless an image is given). */
    setEnvironment?(settings: EnvironmentSettings): void;
    /** A Radiance .hdr file (heap pointer, length) as the environment; false when it cannot be read. */
    setEnvironmentHdr?(bytes: number, length: number): boolean;
    resetEnvironmentMap?(): void;
    /** The clock of every effect: flicker, emissive ramps, particles (seconds of the timeline). */
    setTime?(seconds: number): void;
    /** Whether a frame drawn a moment later, at a later setTime, would differ. */
    animating?(): boolean;
    /** Adds a whole "ada_effects" description (JSON text); `applyLook` also takes its post and environment. */
    applyEffects?(json: string, applyLook: boolean): LoadedEffects;
    removeEffects?(set: number): void;
    addPointLight?(): number;
    setPointLight?(light: number, desc: Record<string, unknown>): void;
    removePointLight?(light: number): void;
    addEmissiveRamp?(): number;
    setEmissiveRamp?(ramp: number, desc: Record<string, unknown>): void;
    removeEmissiveRamp?(ramp: number): void;
    /** The instance's own glow (linear rgb x strength) and ramp (-1 none); the rest of setInstance kept. */
    setInstanceEmissive?(instance: number, r: number, g: number, b: number, ramp: number): void;
    /** `count` segment indices (u32, heap pointer) glow with `ramp` (-1: as their instance does). */
    setSegmentEmissive?(instance: number, segments: number, count: number, ramp: number): void;
    addEmitter?(): number;
    setEmitter?(emitter: number, desc: Record<string, unknown>): void;
    removeEmitter?(emitter: number): void;
    // The presentation mode (adacpp docs/render_effects.md): a sea, a sun with shadows, painted steel. What
    // the setters are given is only kept until the mode is on, and kept over `clear()`, apart from the
    // segments' own. Absent from a module older than it: check before calling.
    /** Makes (or frees) the mode's GPU objects: for a change of view, not for every frame. Off gives the
     *  background and environment back. */
    setPresentationMode?(on: boolean): void;
    presentationMode?(): boolean;
    /** The sea (effects.h OceanDesc). While it is drawn its own sky is the background, and the environment
     *  too unless the host has ever set one. `animating()` is true. */
    setOcean?(settings: Record<string, unknown>): void;
    /** The sun, its shadows and the steel's look (effects.h AppearanceDesc). */
    setAppearance?(settings: Record<string, unknown>): void;
    /** The table of paints (effects.h SteelMaterial), at most 64, in place of the one before. */
    setSteelMaterials?(materials: readonly object[]): void;
    /** `count` segment indices (u32, heap pointer) are drawn in paint `material` (< 0: their own look). */
    setSegmentMaterial?(instance: number, segments: number, count: number, material: number): void;
    /** `count` segment indices (u32, heap pointer) have this roughness (< 0: their instance's). */
    setSegmentFinish?(instance: number, segments: number, count: number, roughness: number): void;
    /** The instance moves on the waves with the others of floating structure `group` (1..3); 0: it stands
     *  still. Newer than the rest of the mode. */
    setInstanceFloating?(instance: number, group: number): void;
    delete(): void;
}

/** What the renderer's GPU pick found under a pixel. */
export interface RawPick {
    hit: boolean;
    instance: number;
    segment: number;
    /** Triangle index in the geometry's original index list (index position / 3); for a point, its
     *  position in the index list (its vertex when the geometry has no index). */
    triangle: number;
    /** What was hit: Topology.Triangles or Topology.Points. Absent from renderers that only pick triangles. */
    topology?: number;
    world: [number, number, number];
    /** The hit triangle's corner nearest to `world` (a point: the point). Absent on an older module. */
    vertex?: [number, number, number];
    /** The nearest point on the hit triangle's sides (diagonals included). Absent on an older module. */
    edge?: [number, number, number];
}

export interface AdacppModule {
    WebRenderer: new (canvasSelector: string, format: string) => WebRendererApi;
    HEAPU8: Uint8Array;
    HEAPU32: Uint32Array;
    HEAPF32: Float32Array;
    _malloc(bytes: number): number;
    _free(ptr: number): void;
    /** The box (min xyz, max xyz, double precision) of a GLB in the heap, without loading it; inverted
     *  when it draws nothing. Absent on a module that predates it. */
    glbBounds?(bytes: number, length: number, yUp: boolean): number[];
    /** The half of `loadGlb` that needs no GPU device (read, feature edges, meshlets), for a module
     *  instance in a Web Worker: a GLB in the heap as a blob `WebRenderer.loadPreparedGlb` uploads.
     *  `opts` are `loadGlb`'s (`effects` is not read); the offset is baked into the vertices here.
     *  The array owns a buffer of its own. Null when the file must go through `loadGlb` (it has
     *  animations and `opts.animations` asks for them); throws as `loadGlb` for an unreadable file.
     *  Absent on a module that predates it. */
    prepareGlb?(bytes: number, length: number, opts: LoadGlbOptions): Uint8Array | null;
}

// The slice of the WebGPU DOM API this module touches. TypeScript's lib.dom does not ship WebGPU
// and the frontend has no @webgpu/types; the device itself is only handed to the wasm module.
export interface GpuAdapterInfoLike {
    vendor?: string;
    architecture?: string;
    description?: string;
    /** A software adapter (e.g. SwiftShader): WebGPU works, but on the CPU. */
    isFallbackAdapter?: boolean;
}
export interface GpuDeviceLike {
    readonly lost: Promise<{message: string}>;
    readonly queue?: {onSubmittedWorkDone(): Promise<void>};
    onuncapturederror: ((ev: {error: {message: string}}) => void) | null;
    destroy(): void;
}
export interface GpuAdapterLike {
    readonly limits: {maxStorageBufferBindingSize: number; maxBufferSize: number} & Record<string, number>;
    readonly info?: GpuAdapterInfoLike;
    /** The optional features the adapter can give a device (a set of names, as GPUSupportedFeatures). */
    readonly features?: {has(name: string): boolean};
    requestDevice(desc: {label?: string; requiredLimits?: Record<string, number>; requiredFeatures?: string[]}): Promise<GpuDeviceLike>;
}
export interface GpuLike {
    requestAdapter(opts?: {
        powerPreference?: "low-power" | "high-performance";
        featureLevel?: "core" | "compatibility";
    }): Promise<GpuAdapterLike | null>;
    getPreferredCanvasFormat(): string;
}

// Keep in step with adacpp src/render/renderer.h.
export const Topology = {Triangles: 0, Lines: 1, Points: 2} as const;
export const InstanceFlag = {
    VertexColors: 1 << 0,
    Unlit: 1 << 1,
    DoubleSided: 1 << 2,
    Transparent: 1 << 3,
    Hidden: 1 << 4,
    MorphRelative: 1 << 5,
    NoPick: 1 << 8,
    Clipped: 1 << 11, // cut by the section planes (setClipPlanes)
    DepthOffset: 1 << 12, // in front of coplanar faces (a negative polygonOffset)
    DepthBack: 1 << 14, // behind coplanar lines, so edges drawn on it win (a positive polygonOffset)
    Underlay: 1 << 15, // lines drawn before the faces, so a coplanar face hides them (a ground grid)
    Capped: 1 << 16, // a closed solid whose cut is filled on each section plane (setSectionCaps)
    OnTop: 1 << 17, // drawn over the model, no depth test (three.js' depthTest: false, e.g. gizmo handles)
    CullBack: 1 << 18, // transparent, yet back faces culled (a single-sided transparent material)
    Nearest: 1 << 19, // a quad's texture sampled without blending between pixels
    VertexColorsSrgb: 1 << 20, // vertex colours are sRGB-encoded, blended so and decoded per pixel
} as const;
export const SpriteFlag = {
    SizeAttenuation: 1 << 0, // three.js' sizeAttenuation; clear = constant size on screen (perspective)
    DepthTest: 1 << 1, // hidden where the model is in front
    Hidden: 1 << 2,
    Clipped: 1 << 3, // cut by the section planes
} as const;
/** setSprite's `texture` for a sprite without one. */
export const NO_TEXTURE = 0xffffffff;
export const SegmentFlag = {
    Hidden: 1 << 0,
    // The colour override is a matte surface (metalness 0, roughness 1), as the selection material is.
    Matte: 1 << 1,
} as const;
