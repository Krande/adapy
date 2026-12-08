import * as THREE from "three";
import * as Comlink from "comlink";
import {getViewerRuntime} from "@/state/viewerRuntime";
import {CustomBatchedMesh} from "./CustomBatchedMesh";
import {usePerfStore} from "@/state/perfStore";
import {coalescedGroups} from "./groupRuns";
// Inline-bundled worker — Vite handles the import + URL plumbing.
// We never instantiate this until the first ``registerMesh`` call so
// startup cost is zero for users who haven't loaded a model yet.
import PickerGeometryWorker from "./pickerGeometry.worker.ts?worker&inline";
import type {
    PickerBuildInput,
    PickerBuildOutput,
    PickerGeometryWorkerAPI,
} from "./pickerGeometry.worker";

// GPU face-picker for CustomBatchedMesh.
//
// First attempt at this used a per-vertex ``pickColor`` attribute on
// the original (indexed) geometry. That broke on FEA meshes because
// FEA elements share vertices — each drawRange overwrote the shared
// vertex's colour, so a triangle's three corners ended up coloured
// for three different elements and the GPU interpolated across them.
// The pixel decoded to a blend that didn't match any registered id
// (or matched the wrong one consistently). CAD models hide the bug
// because each component is its own primitive with non-shared
// vertex ranges.
//
// Current design: each registered CustomBatchedMesh gets a separate
// **non-indexed** child mesh on layer 31. The child has one set of
// 3 unique vertices per triangle, all coloured with the rangeId's
// encoded RGB. Interpolation across the triangle is now a constant,
// readback is exact. We render only layer 31 to a small offscreen
// FBO, read one pixel, decode.
//
// Memory cost: ~3× the visible vertex count. For a 3M-tri mesh that's
// ~135MB extra GPU memory. Tolerable for current sizes; switch to a
// flat-varying GLSL3 shader + provoking-vertex duplication if memory
// becomes the constraint.
//
// Morph support: morph delta attrs are duplicated into the picker
// geometry the same way positions are, then driven by the source
// mesh's ``morphTargetInfluences`` (shared by reference). The picker
// renders the deformed shape, so clicks on a scrubbed FEA mesh land
// on the visible element — without this the picker would silently
// fall back to the raycast path for every FEA click, since FEA
// streaming sets ``morphTargetInfluences[0]`` to the displacement
// scale (default 1) at load time and never zeroes it.

export type GpuMeshPickResult = {
    mesh: CustomBatchedMesh;
    rangeId: string;
    worldPosition: THREE.Vector3;
    // Set only when the picked pixel decoded to a per-FACE id (gpuFacePicking on + the model has
    // face_ranges): the clicked source face, ready to highlight without a CPU raycast. faceStart /
    // faceLen are ABSOLUTE index positions into the mesh (CustomBatchedMesh.highlightFaceRange).
    faceId?: number;
    seq?: number;
    faceStart?: number;
    faceLen?: number;
} | null;

interface RegisteredMesh {
    /** Layer-31 child mesh holding the non-indexed picker geometry. */
    pickerMesh: THREE.Mesh;
    /** Number of morph targets duplicated into the picker geometry,
     *  if any. Used to decide whether to refresh ``morphTargetInfluences``
     *  on the picker each pick (cheap, but skip when no morph). */
    morphTargetCount: number;
    /** References to the source mesh's morph BufferAttributes at the
     *  time we duplicated them into the picker. ``applyField`` swaps
     *  these wholesale on every step/scale change (assigning a new
     *  BufferAttribute, not mutating in place), so the references
     *  are the cheap canary for "picker morph is stale, rebuild it"
     *  on the next pick. Since the playback fast path the morph is also written IN
     *  PLACE (same attribute, bumped version), so the version is kept beside it. */
    sourceMorphAttrs: (THREE.BufferAttribute | null)[];
    /** ``version`` of each ``sourceMorphAttrs`` entry when it was duplicated. */
    sourceMorphVersions: number[];
    /** Per-picker-vertex source index — picker vertex ``i`` was
     *  duplicated from original vertex ``sourceVertexIndex[i]``.
     *  Lets us rebuild picker morph attrs on stale-attr detection
     *  without re-walking the index buffer. */
    sourceVertexIndex: Uint32Array;
    /** Total addressable count for the picker geometry's groups —
     *  position-vertex count for non-indexed, index count for the
     *  flat-indexed layout. Cached so the hidden-range sync doesn't
     *  re-query the geometry every pick. */
    pickerTotalCount: number;
    /** Last ``CustomBatchedMesh.hiddenChangeCounter`` value the picker
     *  was synced against. Starts at -1 so the first pick always
     *  rebuilds the groups (covers the freshly-registered case). */
    lastHiddenCounter: number;
}

interface IdEntry {
    mesh: CustomBatchedMesh;
    rangeId: string;
    /** First original-geometry vertex referenced by this range —
     *  used as a stable reference for the click's world position. */
    firstVertexIndex: number;
    /** Per-face fields, present only for face-level pick ids (gpuFacePicking). rangeId still holds
     *  the owning solid so solid-mode selection works off the same entry. */
    faceId?: number;
    seq?: number;
    faceStart?: number;
    faceLen?: number;
}

// Layer 31: picker-only. Camera enables only this layer during the
// pick render so visible meshes are skipped and only picker meshes
// rasterize. Any number > 0 that no other code uses works; 31 sits
// at the top of the 32-bit mask to stay out of the way.
const PICK_LAYER = 31;

class GpuMeshPicker {
    private rt: THREE.WebGLRenderTarget | null = null;
    private idCounter = 1; // 0 reserved for background

    private idToEntry = new Map<number, IdEntry>();
    private registered = new WeakMap<CustomBatchedMesh, RegisteredMesh>();
    // Meshes whose picker geometry is being built in the worker. Stays
    // in this set from ``registerMesh`` kickoff until the worker's
    // response is installed (or dropped on scene-removal). Prevents
    // both re-registration and accidental pick-time access to a
    // half-built picker. Using a WeakSet means a model-swap that drops
    // the mesh mid-flight doesn't pin it in memory.
    private pending = new WeakSet<CustomBatchedMesh>();

    // On mobile-width viewports we chain eager picker builds through
    // this promise so only one build runs at a time. Each build
    // briefly holds ~3× the source mesh's index + position bytes
    // (slice() copies of both buffers plus a per-triangle colour
    // array, transferred into the worker on dispatch). For a SIF
    // model with a 7.8M-vertex beam-solid mesh that's ~200 MiB of
    // transient allocation; running two builds in parallel (shell +
    // beam-solid) is enough to either OOM the page or pause it long
    // enough on mobile that the user sees "stuck after shell" with
    // no progress. Desktops run unserialised — they have the
    // headroom and the parallelism wins. ``refreshMorphIfStale`` and
    // similar lazy-rebuild paths route through here too, so a
    // first-click rebuild on a fat mesh also stays serialised on
    // mobile.
    private mobileQueue: Promise<void> = Promise.resolve();
    private mobileChecked = false;
    private mobileCached = false;

    private isMobile(): boolean {
        if (this.mobileChecked) return this.mobileCached;
        this.mobileChecked = true;
        if (typeof window === "undefined") return false;
        try {
            this.mobileCached = window.matchMedia("(max-width: 767px)").matches;
        } catch {
            this.mobileCached = false;
        }
        return this.mobileCached;
    }

    // Shared invisible material used as slot 1 in every picker mesh's
    // material array. Hidden ranges get materialIndex=1 in their
    // picker geometry group — three's renderer skips draws against an
    // invisible material entirely, so the hidden triangles never
    // rasterize and therefore never write depth. That's the only way
    // a visible element BEHIND a hidden one can win the pick: if
    // hidden triangles were merely tinted background-coloured they'd
    // still occlude in the depth buffer.
    private invisibleMaterial = new THREE.MeshBasicMaterial({visible: false});

    // Lazily-spawned Comlink-wrapped worker. The worker runs the
    // per-triangle position/colour fan-out off the main thread — the
    // biggest single source of registration latency on big FEA meshes.
    private workerApi: Comlink.Remote<PickerGeometryWorkerAPI> | null = null;
    private workerInstance: Worker | null = null;

    // Per-pick scratch — avoids GC churn on the click hot path.
    private _tmpVec2 = new THREE.Vector2();
    private _origProj = new THREE.Matrix4();

    // Section-plane clipping shared with every picker material. A SINGLE
    // stable array instance — every makePickingMaterial points its
    // ``clippingPlanes`` here, so ``setClippingPlanes`` mutates it in place and
    // all pickers (current and future) see the change with no per-material
    // bookkeeping. three.js auto-recompiles a clipping material when the plane
    // count changes, so going 0↔N planes just works.
    private clippingPlanes: THREE.Plane[] = [];

    /** Point the GPU picker at the active section planes so its pick render is
     *  clipped identically to the visible scene. Pass [] to disable. Called by
     *  SectionPlanesController whenever the plane set changes. */
    setClippingPlanes(planes: THREE.Plane[]): void {
        // In-place replace so existing material references stay valid.
        this.clippingPlanes.splice(0, this.clippingPlanes.length, ...planes);
    }

    private getWorker(): Comlink.Remote<PickerGeometryWorkerAPI> {
        if (!this.workerApi) {
            this.workerInstance = new PickerGeometryWorker();
            this.workerApi = Comlink.wrap<PickerGeometryWorkerAPI>(this.workerInstance);
        }
        return this.workerApi;
    }

    private ensureRT(_renderer: THREE.WebGLRenderer): void {
        // 1×1 fixed RT. The picker projection (see ``buildPickMatrix``)
        // scales the canvas so a single device pixel at the cursor
        // maps to the entire NDC range, so a 1×1 framebuffer is
        // sufficient to capture the picked pixel. Saves the
        // viewport-sized RT memory (~16 MB at 1080p, ~200 MB at
        // 4K-DPR2) versus the prior full-canvas RT.
        if (!this.rt) {
            this.rt = new THREE.WebGLRenderTarget(1, 1, {
                depthBuffer: true,
                stencilBuffer: false,
                type: THREE.UnsignedByteType,
                format: THREE.RGBAFormat,
            });
        }
    }

    /** Build a "pick matrix" that, when pre-multiplied onto the
     *  camera's projection, restricts the rendered viewport to a
     *  1-pixel window around (clickX, clickY) in canvas device-pixel
     *  coords. Same math as the legacy ``gluPickMatrix(x, y, 1, 1,
     *  viewport)``: translate so the pick pixel's centre lands at
     *  NDC origin, then scale by viewport size so a 1-pixel region
     *  fills the entire NDC range. */
    private buildPickMatrix(
        canvasW: number,
        canvasH: number,
        clickX: number,
        clickY: number,
    ): THREE.Matrix4 {
        const m = new THREE.Matrix4();
        m.set(
            canvasW, 0,       0, canvasW - 2 * clickX,
            0,       canvasH, 0, canvasH - 2 * clickY,
            0,       0,       1, 0,
            0,       0,       0, 1,
        );
        return m;
    }

    private makePickingMaterial(
        morphTargetCount: number,
        flat: boolean,
    ): THREE.ShaderMaterial {
        // pickColor → fragment color. Morph chunks pulled in from
        // three's library so we get the same morph kernel the visible
        // material uses, without having to reimplement the influence
        // blend / morph-texture-vs-attribute decision.
        //
        // Two shader variants:
        //
        //  * GLSL1 (default): interpolates pickColor across the
        //    triangle. Caller MUST guarantee all 3 picker vertices of
        //    a triangle carry the same pickColor (the non-indexed
        //    builder does this by allocating 3 unique picker verts
        //    per triangle).
        //  * GLSL3 + `flat` qualifier: the fragment receives the
        //    provoking vertex's pickColor unchanged, so the picker
        //    geometry can reuse the original shared vertices for two
        //    corners of each triangle and only duplicate the third
        //    (provoking) vertex. Roughly 30-50% less picker memory
        //    on big meshes.
        // Clipping chunks (+ `clipping: true` + a shared clippingPlanes array)
        // make the pick render honour the section planes. Without this the
        // picker rasterises the un-clipped geometry, so the cut-away shell still
        // occludes the framebuffer and clicks on cut-exposed interior elements
        // miss (they decode to the invisible shell, or to nothing).
        if (flat) {
            const vertex = `
                precision mediump float;
                #include <common>
                #include <morphtarget_pars_vertex>
                #include <clipping_planes_pars_vertex>
                in vec3 pickColor;
                flat out vec3 vPick;
                void main() {
                    vPick = pickColor;
                    vec3 transformed = position;
                    #include <morphtarget_vertex>
                    vec4 mvPosition = modelViewMatrix * vec4(transformed, 1.0);
                    gl_Position = projectionMatrix * mvPosition;
                    #include <clipping_planes_vertex>
                }
            `;
            const fragment = `
                precision mediump float;
                #include <clipping_planes_pars_fragment>
                flat in vec3 vPick;
                out vec4 fragColor;
                void main() {
                    #include <clipping_planes_fragment>
                    fragColor = vec4(vPick, 1.0);
                }
            `;
            const sm = new THREE.ShaderMaterial({
                glslVersion: THREE.GLSL3,
                vertexShader: vertex,
                fragmentShader: fragment,
                side: THREE.DoubleSide,
                depthTest: true,
                depthWrite: true,
                clipping: true,
                clippingPlanes: this.clippingPlanes,
            });
            if (morphTargetCount > 0) (sm as any).morphTargets = true;
            return sm;
        }

        const vertex = `
            precision mediump float;
            #include <common>
            #include <morphtarget_pars_vertex>
            #include <clipping_planes_pars_vertex>
            attribute vec3 pickColor;
            varying vec3 vPick;
            void main() {
                vPick = pickColor;
                vec3 transformed = position;
                #include <morphtarget_vertex>
                vec4 mvPosition = modelViewMatrix * vec4(transformed, 1.0);
                gl_Position = projectionMatrix * mvPosition;
                #include <clipping_planes_vertex>
            }
        `;
        const fragment = `
            precision mediump float;
            #include <clipping_planes_pars_fragment>
            varying vec3 vPick;
            void main() {
                #include <clipping_planes_fragment>
                gl_FragColor = vec4(vPick, 1.0);
            }
        `;
        const sm = new THREE.ShaderMaterial({
            vertexShader: vertex,
            fragmentShader: fragment,
            side: THREE.DoubleSide,
            depthTest: true,
            depthWrite: true,
            clipping: true,
            clippingPlanes: this.clippingPlanes,
        });
        // Three.js gates the morph code path on this flag. Without it
        // the morphtarget_vertex chunk compiles to a no-op even when
        // the geometry has morphAttributes.
        if (morphTargetCount > 0) {
            (sm as any).morphTargets = true;
        }
        return sm;
    }

    /** Kick off a picker build for this CustomBatchedMesh. Synchronous
     *  on main: allocates pick IDs, captures source-attr references,
     *  and dispatches the per-triangle position/colour fan-out to a
     *  worker. The picker mesh installs into the scene graph when the
     *  worker responds — until then ``registered`` has no entry and
     *  ``pickAt`` falls through to the raycast path for this mesh.
     *
     *  Idempotent: re-registration short-circuits when already built
     *  or already pending. Geometry mode (flat vs. non-indexed) is
     *  decided here from ``usePerfStore.useFlatPicker`` + the source's
     *  vertex-sharing ratio; later toggle flips take effect on the
     *  next model load. */
    registerMesh(mesh: CustomBatchedMesh): void {
        if (this.registered.has(mesh) || this.pending.has(mesh)) return;
        const geom = mesh.geometry as THREE.BufferGeometry;
        if (!geom.index || !geom.attributes.position) return;
        if (mesh.drawRanges.size === 0) return;

        // Mark pending now so concurrent callers (e.g. a second
        // ``registerMesh`` invocation from refreshMorphIfStale while
        // the eager build is queued) short-circuit on the
        // ``this.pending.has(mesh)`` check above. The actual
        // synchronous prep work runs from ``_doRegisterMesh`` below;
        // on mobile that work is deferred until the queue's turn so
        // multiple meshes don't allocate hundreds of MiB at the same
        // time. Desktops run inline as before.
        this.pending.add(mesh);
        if (this.isMobile()) {
            this.mobileQueue = this.mobileQueue
                .then(() => this._doRegisterMesh(mesh))
                .catch((err) => {
                    console.error("[GpuMeshPicker] mobile queue build failed:", err);
                });
            return;
        }
        // Desktop path: run inline. The body is async-fire-and-forget
        // through ``runWorkerBuild``, so callers stay synchronous.
        void this._doRegisterMesh(mesh);
    }

    private async _doRegisterMesh(mesh: CustomBatchedMesh): Promise<void> {
        // ``pending`` was set in registerMesh — recheck here so a
        // scene swap that dropped the mesh mid-queue (model unloaded
        // before its turn) can short-circuit and free the queue slot
        // without doing the heavy slice() work.
        if (!this.pending.has(mesh)) return;
        const geom = mesh.geometry as THREE.BufferGeometry;
        if (!geom.index || !geom.attributes.position) {
            this.pending.delete(mesh);
            return;
        }
        if (mesh.drawRanges.size === 0) {
            this.pending.delete(mesh);
            return;
        }

        const t0 = performance.now();
        const indices = geom.index.array as Uint16Array | Uint32Array;
        const posAttr = geom.attributes.position as THREE.BufferAttribute;
        const posArr = posAttr.array as Float32Array;
        const itemSize = posAttr.itemSize; // typically 3
        const nTris = (geom.index.count / 3) | 0;

        // Per-triangle colour map + global id allocation. ID assignment
        // MUST happen on main (sequential counter shared across all
        // registered meshes); the worker only consumes the resulting
        // colour runs, not the counter. Adding to ``idToEntry``
        // here is also safe — until the worker responds, the picker
        // mesh isn't in the scene, so no GPU pixel can decode to an id
        // we haven't yet built geometry for.
        //
        // ONLY THE IDS ARE ALLOCATED HERE: one loop step per RANGE. Writing each id into every
        // triangle it covers is per TRIANGLE -- tens of millions of writes on a large model, ~450 ms
        // of main thread per such model in the load audit -- so it is sent to the worker as runs
        // `(startTri, triCount, id)` and filled there (`pickerColors.fillTriColors`). Runs apply in
        // order, so a face run below overwrites its solid's run exactly as the in-place fill did.
        const colorRuns: number[] = [];
        for (const [rangeId, [start, count]] of mesh.drawRanges) {
            if (count <= 0) continue;
            const id = this.idCounter++;
            this.idToEntry.set(id, {
                mesh,
                rangeId,
                firstVertexIndex: indices[start],
            });
            colorRuns.push((start / 3) | 0, (count / 3) | 0, id);
        }

        // Per-FACE pick ids (gpuFacePicking): overwrite the per-solid colours above with one id per
        // source face, so a click decodes straight to the face — no CPU raycast for the triangle
        // index. Triangles not covered by any face keep their solid id, so solid selection is
        // unaffected. Each face entry still carries its owning solid rangeId. Face regions live in
        // the model-cache worker (fetched async); absent for GLBs without face_ranges → picker stays
        // per-solid exactly as before.
        if (usePerfStore.getState().gpuFacePicking) {
            const {queryHasFaceRanges, queryAllFaceRanges} = await import("./queryMeshDrawRange");
            // Gate the whole per-face path on the model actually carrying face ranges. Face picking
            // is default-on, so without this every mesh of every model runs the per-mesh worker
            // round-trips below — even the common no-face-range case (e.g. a plain STEP GLB), where
            // they only ever return empty. On mobile that wasted work is serialized through
            // mobileQueue, so it also delays each mesh's picker build behind the others. One cheap
            // cached boolean check skips it entirely; picker stays per-solid exactly as before.
            if (await queryHasFaceRanges(mesh.unique_key)) {
                let faces = await queryAllFaceRanges(mesh.unique_key, mesh.name);
                if (faces.length === 0 && mesh.userData?.node_id != null) {
                    faces = await queryAllFaceRanges(mesh.unique_key, `node${mesh.userData.node_id}`);
                }
                for (const f of faces) {
                    if (f.length <= 0) continue;
                    const id = this.idCounter++;
                    colorRuns.push((f.start / 3) | 0, (f.length / 3) | 0, id);
                    this.idToEntry.set(id, {
                        mesh,
                        rangeId: f.rangeId,
                        firstVertexIndex: indices[f.start],
                        faceId: f.faceId,
                        seq: f.seq,
                        faceStart: f.start,
                        faceLen: f.length,
                    });
                }
            }
        }

        const sourceMorphs = geom.morphAttributes?.position as
            | THREE.BufferAttribute[]
            | undefined;
        const morphTargetCount = sourceMorphs?.length ?? 0;
        const morphItemSize = sourceMorphs?.[0]?.itemSize ?? 3;
        // The versions the worker's copy is taken at: a step painted while it
        // builds bumps them, and the first pick then copies again.
        const sourceMorphVersions = (sourceMorphs ?? []).map((a) => a.version);

        // The flat-picker toggle is a *preference*, not a force.
        // Whether flat actually saves memory depends on the source
        // mesh's vertex-sharing ratio α = nOrigVerts / nTris:
        //
        //   * Flat picker:        (27α + 39) bytes/tri + morph
        //   * Non-indexed picker:        81  bytes/tri + morph
        //
        // Flat is smaller only when α < 1.556. CAD models with merged
        // primitives often hit α≈1, where flat saves ~30-40%; FEA
        // bakes typically emit one vertex set per element (α≈3),
        // where flat is ~50% **bigger** because of the extra index
        // buffer + per-source-vertex pickColor copies (and Three's
        // morph texture amplifies both layouts by ~2×). Auto-pick the
        // cheaper layout so a user enabling the toggle on the
        // Performance panel never gets a regression.
        // Always auto-pick the cheaper layout — the cost model above is exact, so
        // there is no reason to pay ~81 B/tri for a merged CAD mesh (α≈1) when the
        // flat layout costs ~66 B/tri: on a 30M-tri model that's ~0.5 GB saved. The
        // perf-store toggle is kept as a manual override to FORCE flat for
        // experiments; it can no longer make picking more expensive.
        const wantFlat = usePerfStore.getState().useFlatPicker;
        const cheaper = this.flatIsCheaper(posAttr.count, nTris, morphTargetCount);
        const flat = wantFlat || cheaper;

        if (wantFlat && !cheaper) {
            const alpha = posAttr.count / nTris;
            console.info(
                `[GpuMeshPicker] flat-picker forced for "${mesh.name}" despite ` +
                `vertex-sharing α=${alpha.toFixed(2)} ≥ 1.556 — ` +
                `non-indexed picker would be cheaper for this mesh`,
            );
        }

        // Slice the source typed arrays so we can transfer the copies
        // into the worker without detaching the BufferAttribute-owned
        // buffers the visible mesh is still rendering from. Typed-array
        // slice is a single bulk memcpy in the engine — ~2 ms for a
        // 36 MB index buffer on commodity x86, dwarfed by the 50–200 ms
        // of per-triangle work the worker takes off main.
        const indicesCopy = indices.slice();
        const posCopy = posArr.slice();
        const morphCopies: Float32Array[] = [];
        for (let m = 0; m < morphTargetCount; m++) {
            morphCopies.push((sourceMorphs![m].array as Float32Array).slice());
        }

        const colorRunsArr = Uint32Array.from(colorRuns);
        const input: PickerBuildInput = {
            flat,
            indices: indicesCopy,
            posArr: posCopy,
            itemSize,
            nTris,
            nOrigVerts: posAttr.count,
            colorRuns: colorRunsArr,
            morphArrs: morphCopies,
            morphItemSize,
            morphTargetsRelative: geom.morphTargetsRelative === true,
        };
        // ``.buffer`` types as ``ArrayBufferLike`` (includes
        // SharedArrayBuffer); we always allocate plain ArrayBuffers
        // here so the cast is safe.
        const transfers: ArrayBuffer[] = [
            indicesCopy.buffer as ArrayBuffer,
            posCopy.buffer as ArrayBuffer,
            colorRunsArr.buffer as ArrayBuffer,
            ...morphCopies.map((m) => m.buffer as ArrayBuffer),
        ];

        // ``pending`` is already set by registerMesh. Capture
        // sourceMorphs by reference so the install handler can
        // wire ``sourceMorphAttrs`` for staleness detection. Closing
        // over these doesn't keep the mesh alive on its own — the
        // CustomBatchedMesh holds the morph attrs anyway. Await the
        // build here (rather than fire-and-forget) so the mobile
        // serializer queue waits for the worker build to finish
        // before letting the next mesh start its slice() copies.
        await this.runWorkerBuild(
            mesh, input, transfers, sourceMorphs, sourceMorphVersions, flat, morphTargetCount, t0,
        );
    }

    /** Worker-side build + main-side install. Split out so
     *  ``registerMesh`` stays synchronous for callers. */
    private async runWorkerBuild(
        mesh: CustomBatchedMesh,
        input: PickerBuildInput,
        transfers: ArrayBuffer[],
        sourceMorphs: THREE.BufferAttribute[] | undefined,
        sourceMorphVersions: number[],
        flat: boolean,
        morphTargetCount: number,
        t0: number,
    ): Promise<void> {
        let out: PickerBuildOutput;
        try {
            const worker = this.getWorker();
            out = await worker.build(Comlink.transfer(input, transfers));
        } catch (err) {
            this.pending.delete(mesh);
            console.warn(`[GpuMeshPicker] worker build failed for "${mesh.name}":`, err);
            return;
        }

        // Unregistered while the worker built it (its model was unloaded):
        // ``unregisterMeshes`` already dropped its id rows, so discard the
        // build. Not ``hasAncestor(mesh, scene)``: eager registration
        // calls ``registerMesh`` from the factory, before the mesh is
        // attached anywhere, and that guard would discard every eager build.
        if (!this.pending.has(mesh)) return;

        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute("position", new THREE.BufferAttribute(out.positions, 3));
        geometry.setAttribute("pickColor", new THREE.BufferAttribute(out.colors, 3, true));
        if (out.indices) geometry.setIndex(new THREE.BufferAttribute(out.indices, 1));

        const sourceMorphAttrs: (THREE.BufferAttribute | null)[] = [];
        if (out.morphArrs.length > 0 && sourceMorphs) {
            geometry.morphAttributes.position = [];
            for (let m = 0; m < out.morphArrs.length; m++) {
                geometry.morphAttributes.position.push(
                    new THREE.BufferAttribute(out.morphArrs[m], 3),
                );
                sourceMorphAttrs.push(sourceMorphs[m] ?? null);
            }
            geometry.morphTargetsRelative = out.morphTargetsRelative;
        }

        // Material is always an array — slot 0 is the picker shader,
        // slot 1 is the shared invisible material used to hide ranges
        // from the pick render (see ``syncHiddenGroups``). ``pickAt``
        // seeds a single group covering the whole geometry with
        // materialIndex=0 on the first sync, so the unhidden case is
        // still one draw call.
        const pickerMesh = new THREE.Mesh(
            geometry,
            [this.makePickingMaterial(morphTargetCount, flat), this.invisibleMaterial],
        );
        pickerMesh.name = `__pick__${mesh.name}`;
        pickerMesh.frustumCulled = mesh.frustumCulled;
        pickerMesh.layers.set(PICK_LAYER);
        mesh.add(pickerMesh);

        // Picker-geometry total addressable count for groups:
        //   * non-indexed → position-vertex count (3 verts per tri)
        //   * flat-indexed → index count
        const pickerTotalCount = geometry.index
            ? geometry.index.count
            : (geometry.getAttribute("position") as THREE.BufferAttribute).count;

        this.registered.set(mesh, {
            pickerMesh,
            morphTargetCount,
            sourceMorphAttrs,
            sourceMorphVersions: sourceMorphAttrs.map((_, m) => sourceMorphVersions[m] ?? -1),
            sourceVertexIndex: out.sourceVertexIndex,
            pickerTotalCount,
            lastHiddenCounter: -1,
        });
        this.pending.delete(mesh);

        const memMB = out.byteLength / 1024 / 1024;
        const dt = performance.now() - t0;
        console.info(
            `[GpuMeshPicker] built ${flat ? "flat" : "non-indexed"} picker for ` +
            `"${mesh.name}" in ${dt.toFixed(1)}ms ` +
            `(${input.nTris} tris, ${morphTargetCount} morph(s), ` +
            `~${memMB.toFixed(1)}MB, off-thread)`,
        );
    }

    /** Decide whether the flat-varying builder produces a strictly
     *  smaller picker than the non-indexed builder, given the source
     *  mesh's shape. Per-tri cost (in CPU bytes; GPU is similar):
     *
     *    non-indexed = 3·(12 + 3 + 12·morphCount)
     *    flat        = (nOrig/nTris)·(12 + 3 + 12·morphCount)
     *                  + 12·1 (index)
     *                  + 1·(12 + 3 + 12·morphCount) (provoking vert)
     *
     *  Solving for the per-vertex bytes ``vb = 15 + 12·m``:
     *    flat < non-indexed  ⇔  vb·(α + 1) + 12  <  3·vb
     *                       ⇔  α  <  2 − 12/vb
     *
     *  For m=0: α < 2 − 12/15 = 1.2
     *  For m=1: α < 2 − 12/27 ≈ 1.555
     *  For m=2: α < 2 − 12/39 ≈ 1.692
     *
     *  Returns true when the source's vertex-sharing ratio crosses
     *  the threshold for the current morph count. */
    private flatIsCheaper(
        nOrigVerts: number,
        nTris: number,
        morphCount: number,
    ): boolean {
        if (nTris === 0) return false;
        const vb = 15 + 12 * morphCount;
        const threshold = 2 - 12 / vb;
        const alpha = nOrigVerts / nTris;
        return alpha < threshold;
    }

    /** Duplicate a source morph BufferAttribute into the picker's
     *  non-indexed layout. Pulled out so refreshMorphIfStale and the
     *  initial registration share the same fan-out kernel. */
    private duplicateMorphAttr(
        src: THREE.BufferAttribute,
        sourceVertexIndex: Uint32Array,
    ): Float32Array {
        const srcArr = src.array as Float32Array;
        const srcItem = src.itemSize; // typically 3
        const nPickerVerts = sourceVertexIndex.length;
        const dup = new Float32Array(nPickerVerts * 3);
        for (let p = 0; p < nPickerVerts; p++) {
            const s = sourceVertexIndex[p] * srcItem;
            const o = p * 3;
            dup[o + 0] = srcArr[s];
            dup[o + 1] = srcArr[s + 1];
            dup[o + 2] = srcArr[s + 2];
        }
        return dup;
    }

    /** Forget `meshes` -- their model is being unloaded: their picker geometry and materials,
     *  and the id rows that would otherwise keep every unloaded model alive. A build still in
     *  flight for one is discarded when it returns. One pass over the id rows for all of them,
     *  so unloading a model of many meshes stays linear. */
    unregisterMeshes(meshes: ReadonlySet<CustomBatchedMesh>): void {
        if (meshes.size === 0) return;
        for (const mesh of meshes) {
            this.pending.delete(mesh);
            const reg = this.registered.get(mesh);
            if (reg) this.disposePickerMesh(reg);
            this.registered.delete(mesh);
        }
        for (const [id, entry] of this.idToEntry) {
            if (meshes.has(entry.mesh)) this.idToEntry.delete(id);
        }
    }

    /** Tear down a registered picker mesh and reclaim its GPU buffers
     *  + idToEntry slots. Used by sweepOrphaned and by the morph-count
     *  rebuild path. Doesn't touch the source mesh otherwise. */
    private disposePicker(mesh: CustomBatchedMesh, reg: RegisteredMesh): void {
        this.disposePickerMesh(reg);
        this.registered.delete(mesh);
        // Drop the idToEntry rows for this mesh — a re-registration
        // re-allocates ids from the global counter. Old ids would
        // never decode again anyway (no picker geometry writes them).
        for (const [id, entry] of this.idToEntry) {
            if (entry.mesh === mesh) this.idToEntry.delete(id);
        }
    }

    /** The picker mesh's own resources: detach it, free its geometry and its shader material. */
    private disposePickerMesh(reg: RegisteredMesh): void {
        const pm = reg.pickerMesh;
        if (pm.parent) pm.parent.remove(pm);
        (pm.geometry as THREE.BufferGeometry).dispose();
        const m = pm.material as THREE.Material | THREE.Material[];
        // The invisible material is shared across all picker meshes,
        // never dispose it. Other materials are per-picker shader
        // instances and ours to release.
        if (Array.isArray(m)) {
            for (const x of m) if (x !== this.invisibleMaterial) x.dispose();
        } else if (m !== this.invisibleMaterial) {
            m.dispose();
        }
    }

    /** Detect a source-morph attribute swap or count change and
     *  refresh the picker:
     *
     *   * Same morph count, swapped BufferAttributes (applyField path):
     *     rebuild the picker's duplicated deltas in place, reusing the
     *     picker BufferAttribute so three's WebGLAttributes re-uploads
     *     to the same GPU buffer. Cheap.
     *   * Count changed (FEA streaming wiring morphs after registration):
     *     dispose the picker entirely and kick off a fresh worker build.
     *     The shader was compiled for the original morph count, so an
     *     in-place fix isn't possible. The first pick after this falls
     *     through to raycast for the affected mesh; subsequent picks
     *     hit the rebuilt picker.
     *
     *  Returns true if any in-place refresh happened. A count-change
     *  rebuild also returns true (the caller's view of "needs work
     *  this frame" is satisfied). */
    private refreshMorphIfStale(
        mesh: CustomBatchedMesh,
        reg: RegisteredMesh,
    ): boolean {
        const srcMorphs = (mesh.geometry as THREE.BufferGeometry)
            .morphAttributes?.position as THREE.BufferAttribute[] | undefined;
        const srcMorphCount = srcMorphs?.length ?? 0;

        if (srcMorphCount !== reg.morphTargetCount) {
            // Morph slot count changed — usually because the mesh was
            // eager-registered at construction (no morphs known) and
            // a streaming load wired morphs in afterwards. Rebuild
            // from scratch via the worker; ``registerMesh`` is
            // idempotent and the fresh build will see the new morph
            // attrs.
            this.disposePicker(mesh, reg);
            this.registerMesh(mesh);
            return true;
        }

        if (reg.morphTargetCount === 0) return false;
        if (!srcMorphs || srcMorphs.length === 0) return false;

        const pickerMorphs = (reg.pickerMesh.geometry as THREE.BufferGeometry)
            .morphAttributes.position as THREE.BufferAttribute[] | undefined;
        if (!pickerMorphs || pickerMorphs.length !== srcMorphs.length) {
            // Defensive — picker's own morph slots mis-wired. Same
            // remedy as a source-count change.
            this.disposePicker(mesh, reg);
            this.registerMesh(mesh);
            return true;
        }

        let changed = false;
        for (let m = 0; m < srcMorphs.length; m++) {
            if (reg.sourceMorphAttrs[m] === srcMorphs[m] && reg.sourceMorphVersions[m] === srcMorphs[m].version) continue;
            // applyField swapped this attribute — rebuild.
            const dup = this.duplicateMorphAttr(srcMorphs[m], reg.sourceVertexIndex);
            const pickerAttr = pickerMorphs[m];
            // Reuse the picker BufferAttribute by swapping its array
            // — three.js's WebGLAttributes will see needsUpdate and
            // re-upload to the same GPU buffer.
            (pickerAttr as any).array = dup;
            pickerAttr.needsUpdate = true;
            reg.sourceMorphAttrs[m] = srcMorphs[m];
            reg.sourceMorphVersions[m] = srcMorphs[m].version;
            changed = true;
        }
        if (changed) {
            // morphTargetsRelative may have flipped too (unlikely but
            // cheap to keep in sync).
            (reg.pickerMesh.geometry as THREE.BufferGeometry).morphTargetsRelative =
                (mesh.geometry as THREE.BufferGeometry).morphTargetsRelative === true;
            // Force three to rebuild the morph texture against the
            // updated picker attribute on next render.
            (reg.pickerMesh.geometry as THREE.BufferGeometry).dispatchEvent({type: "dispose"});
        }
        return changed;
    }

    /** Mirror the source mesh's hidden-range set (`getPickHiddenRanges`: the real hidden set,
     *  plus a Transparent-view retry's transient pick-only exclusion when one is in flight) into
     *  the picker geometry's groups so hidden triangles render against the
     *  invisible material (slot 1) and never reach the pick framebuffer.
     *
     *  Without this, shift+H would mark elements invisible on the
     *  visible mesh but the picker would happily return them — and
     *  worse, their depth would block clicks on visible elements behind.
     *
     *  Cheap: ``hiddenChangeCounter`` lets us early-out on every pick
     *  where nothing has changed. Group rebuilds only run on the click
     *  immediately after a hide/unhide (or a Transparent-view retry's exclude/restore). */
    private syncHiddenGroups(mesh: CustomBatchedMesh, reg: RegisteredMesh): void {
        if (mesh.hiddenChangeCounter === reg.lastHiddenCounter) return;
        reg.lastHiddenCounter = mesh.hiddenChangeCounter;

        const pickerGeom = reg.pickerMesh.geometry as THREE.BufferGeometry;
        const total = reg.pickerTotalCount;
        pickerGeom.clearGroups();

        // The real hidden set, plus any transient pick-only exclusion a caller is mid-retry
        // with (`pickMeshThroughTransparency`) -- identical to `getHiddenRanges()` whenever none
        // is in flight, which is every pick but that one retry.
        const hidden = mesh.getPickHiddenRanges();
        if (hidden.size === 0) {
            // Fast path: one group, one draw call, materialIndex=0.
            pickerGeom.addGroup(0, total, 0);
            return;
        }

        // Visible ranges and the gaps between them draw with material 0, hidden ones with 1, and every
        // run of neighbours with one material is one group (`groupRuns.coalescedGroups`) -- as
        // CustomBatchedMesh.updateGroups does, on the same cached sorted-segments view. A large
        // isolation is then a few draws per pick, not one per hidden part.
        const segs = mesh.getSortedSegments();
        for (const g of coalescedGroups(segs.starts, segs.counts, (i) => (hidden.has(segs.ids[i]) ? 1 : 0), total, 0)) {
            pickerGeom.addGroup(g.start, g.count, g.materialIndex);
        }
    }

    /** Compute the world-space position of the picked range's first
     *  vertex, applying CPU morph blending if morph attrs exist on
     *  the source geometry. Single vertex — microseconds. */
    private computeWorldPosition(
        mesh: CustomBatchedMesh,
        index: number,
    ): THREE.Vector3 {
        const geom = mesh.geometry as THREE.BufferGeometry;
        const pos = geom.attributes.position as THREE.BufferAttribute;
        const v = new THREE.Vector3(pos.getX(index), pos.getY(index), pos.getZ(index));
        const morphs = geom.morphAttributes?.position as THREE.BufferAttribute[] | undefined;
        const rel = geom.morphTargetsRelative === true;
        const infl = (mesh as any).morphTargetInfluences as number[] | undefined;
        if (morphs && infl && morphs.length === infl.length) {
            let sum = 0;
            for (let i = 0; i < morphs.length; i++) {
                const inf = infl[i] || 0;
                if (inf === 0) continue;
                sum += inf;
                const mp = morphs[i];
                const mx = mp.getX(index);
                const my = mp.getY(index);
                const mz = mp.getZ(index);
                if (rel) {
                    v.x += mx * inf;
                    v.y += my * inf;
                    v.z += mz * inf;
                } else {
                    v.x = v.x * (1 - sum) + mx * inf;
                    v.y = v.y * (1 - sum) + my * inf;
                    v.z = v.z * (1 - sum) + mz * inf;
                }
            }
        }
        return v.applyMatrix4(mesh.matrixWorld);
    }

    /** Returns true iff ``obj`` has ``ancestor`` somewhere up the
     *  ``.parent`` chain. Used to detect picker meshes whose source
     *  CustomBatchedMesh has been removed from the active scene
     *  (model swap, etc.) — those are leaks we need to dispose. */
    private hasAncestor(obj: THREE.Object3D, ancestor: THREE.Object3D): boolean {
        let cur: THREE.Object3D | null = obj;
        while (cur) {
            if (cur === ancestor) return true;
            cur = cur.parent;
        }
        return false;
    }

    /** Walk ``idToEntry`` and drop entries whose source mesh is no
     *  longer rooted in the active scene. Disposes the picker mesh's
     *  geometry + material so the GPU buffers are released.
     *
     *  Without this sweep, ``idToEntry`` holds strong references to
     *  every registered CustomBatchedMesh forever. Replacing the
     *  loaded model (a common interaction) leaves the old mesh +
     *  its picker child stuck in GPU memory; over a few swaps the
     *  picker memory accumulates rather than churning. */
    private sweepOrphaned(scene: THREE.Scene): void {
        const deadIds: number[] = [];
        // Track which meshes we've already inspected so we don't
        // walk the parent chain N times per mesh (idToEntry has one
        // entry per drawRange per mesh).
        const meshAlive = new Map<CustomBatchedMesh, boolean>();
        for (const [id, entry] of this.idToEntry) {
            let alive = meshAlive.get(entry.mesh);
            if (alive === undefined) {
                alive = this.hasAncestor(entry.mesh, scene);
                meshAlive.set(entry.mesh, alive);
            }
            if (!alive) deadIds.push(id);
        }
        if (deadIds.length === 0) return;

        for (const [mesh, alive] of meshAlive) {
            if (alive) continue;
            const reg = this.registered.get(mesh);
            if (reg) {
                const pm = reg.pickerMesh;
                if (pm.parent) pm.parent.remove(pm);
                (pm.geometry as THREE.BufferGeometry).dispose();
                const m = pm.material as THREE.Material | THREE.Material[];
                if (Array.isArray(m)) m.forEach((x) => x.dispose());
                else m.dispose();
            }
            this.registered.delete(mesh);
        }
        for (const id of deadIds) this.idToEntry.delete(id);
    }

    /** Run a GPU pick at the given client coordinates. Returns the
     *  picked mesh + rangeId, or null on miss / morph-active. */
    pickAt(clientX: number, clientY: number): GpuMeshPickResult {
        const renderer = getViewerRuntime().renderer.current;
        const scene = getViewerRuntime().scene.current;
        const camera = getViewerRuntime().camera.current as THREE.PerspectiveCamera | null;
        if (!renderer || !scene || !camera) return null;

        // Reclaim GPU memory for any picker whose source mesh has
        // been swapped out of the scene. Cheap when no swaps happened.
        this.sweepOrphaned(scene);

        // Lazy registration: any CustomBatchedMesh in the scene that
        // isn't yet built gets its picker mesh now. First click pays
        // the cost; later clicks are free. While walking, also:
        //   1. Re-link the picker's ``morphTargetInfluences`` to the
        //      source array by reference, so a slider scrub that
        //      mutates srcInfl[0] is visible to the picker without
        //      any further work.
        //   2. Detect a source-morph attribute swap (applyField
        //      reassigns the position morph attrs on every step or
        //      re-apply) and rebuild the picker's duplicated deltas
        //      in place. Without this the picker renders an older
        //      step's deformation and clicks land in the wrong pixel.
        scene.traverse((o) => {
            if (!(o instanceof CustomBatchedMesh)) return;
            this.registerMesh(o);
            const reg = this.registered.get(o);
            if (!reg) return;
            // Re-sync picker groups against the source's hidden set
            // before the morph branch — hidden-range mutation is
            // independent of morph state, and a freshly-registered
            // mesh needs its initial group emitted regardless of
            // whether it has morphs.
            this.syncHiddenGroups(o, reg);
            // Always call refreshMorphIfStale, even when the registered
            // picker has zero morph slots: an eager-registered FEA mesh
            // starts with morphTargetCount=0, gets morphs wired later
            // by applyWarp, and this is the path that detects the
            // count change and triggers a worker rebuild. The function
            // is cheap when nothing changed.
            const rebuilt = this.refreshMorphIfStale(o, reg);
            if (rebuilt && !this.registered.has(o)) {
                // Picker was disposed for a count-change rebuild —
                // ``reg`` is stale, skip the influence/dict relink.
                return;
            }
            if (reg.morphTargetCount === 0) return;
            const srcInfl = (o as any).morphTargetInfluences as number[] | undefined;
            if (srcInfl) {
                (reg.pickerMesh as any).morphTargetInfluences = srcInfl;
            }
            const srcDict = (o as any).morphTargetDictionary;
            if (srcDict) {
                (reg.pickerMesh as any).morphTargetDictionary = srcDict;
            }
        });

        this.ensureRT(renderer);

        const canvas = renderer.domElement;
        const rect = canvas.getBoundingClientRect();
        if (
            clientX < rect.left || clientX > rect.right
            || clientY < rect.top || clientY > rect.bottom
        ) {
            return null;
        }

        // Render only layer 31 — the visible meshes are on layer 0,
        // edges on layer 1, picker meshes on layer 31. Camera mask
        // restored in the finally so subsequent main renders aren't
        // affected.
        const prevLayers = camera.layers.mask;
        camera.layers.disableAll();
        camera.layers.enable(PICK_LAYER);

        const prevTarget = renderer.getRenderTarget();
        const prevClear = renderer.getClearColor(new THREE.Color());
        const prevAlpha = renderer.getClearAlpha();

        // Pick-matrix: rewrite the camera's projection so the click
        // pixel is the only thing that lands inside the 1×1 RT. Math
        // operates in canvas device pixels with Y-up so it matches
        // WebGL's framebuffer orientation. We save + restore the
        // camera's projectionMatrix; projectionMatrixInverse is only
        // used outside the render path so it's safe to leave stale
        // for the duration of one render.
        const drawBuf = this._tmpVec2;
        renderer.getDrawingBufferSize(drawBuf);
        const canvasW = drawBuf.x;
        const canvasH = drawBuf.y;
        const dpr = renderer.getPixelRatio();
        const clickX = (clientX - rect.left) * dpr;
        const clickY = (rect.bottom - clientY) * dpr;
        const pickMat = this.buildPickMatrix(canvasW, canvasH, clickX, clickY);
        // The projection as it is drawn now (an orthographic view follows the camera's distance),
        // so nothing remakes it during the pick's render and drops the pick matrix.
        camera.updateProjectionMatrix();
        const origProj = this._origProj.copy(camera.projectionMatrix);
        camera.projectionMatrix.premultiply(pickMat);

        let pixel: Uint8Array | null = null;
        try {
            renderer.setRenderTarget(this.rt);
            renderer.setClearColor(0x000000, 0);
            renderer.clear();
            renderer.render(scene, camera);

            // Always pixel (0, 0): the pickMatrix steered the entire
            // 1×1 viewport to the cursor's content.
            pixel = new Uint8Array(4);
            renderer.readRenderTargetPixels(this.rt!, 0, 0, 1, 1, pixel);
        } catch (err) {
            console.warn("GPU mesh picking failed:", err);
            pixel = null;
        } finally {
            camera.layers.mask = prevLayers;
            camera.projectionMatrix.copy(origProj);
            renderer.setRenderTarget(prevTarget);
            renderer.setClearColor(prevClear, prevAlpha);
        }

        if (!pixel) return null;
        const id = pixel[0] + (pixel[1] << 8) + (pixel[2] << 16);
        if (id === 0) return null;
        const entry = this.idToEntry.get(id);
        if (!entry) return null;

        const worldPosition = this.computeWorldPosition(entry.mesh, entry.firstVertexIndex);
        return {
            mesh: entry.mesh,
            rangeId: entry.rangeId,
            worldPosition,
            faceId: entry.faceId,
            seq: entry.seq,
            faceStart: entry.faceStart,
            faceLen: entry.faceLen,
        };
    }
}

export const gpuMeshPicker = new GpuMeshPicker();
