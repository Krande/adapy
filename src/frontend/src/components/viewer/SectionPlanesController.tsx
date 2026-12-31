import React from "react";
import * as THREE from "three";
import {TransformControls} from "three/examples/jsm/controls/TransformControls";

import {useViewerRefs} from "@/state/AdaViewerContext";
import {getViewerRuntime} from "@/state/viewerRuntime";
import {requestRender} from "@/state/perfStore";
import {setSectionDrag, useSectionStore} from "@/state/sectionStore";
import {useModelState} from "@/state/modelState";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {gpuMeshPicker} from "@/utils/mesh_select/GpuMeshPicker";
import {createPlaneStencilGroup, createCapMesh, orientCapToPlane} from "@/utils/scene/section_caps";
import {applyClippingPlanes, setSectionClippingPlanes} from "@/utils/scene/section_clipping";
import {sectionBounds} from "@/viewport/api/sectionBounds";
import {viewportInputElement} from "@/viewport/input";

// Headless: reconciles the section-plane store with three.js (per-material
// clipping + stencil caps + a drag gizmo). Renders nothing.
const SectionPlanesController: React.FC = () => {
    // This viewer instance's handles, for the parts of the file that are inside
    // React. The module-level scene code below has no tree to read a context
    // from and goes through `getViewerRuntime()` instead.
    const {scene: sceneRef, camera: cameraRef, renderer: rendererRef} = useViewerRefs();
    React.useEffect(() => {
        let cleanup: (() => void) | null = null;
        let raf = 0;

        const tryInit = () => {
            const renderer = rendererRef.current;
            const scene = sceneRef.current;
            const camera = cameraRef.current;
            if (!renderer || !scene || !camera) {
                raf = requestAnimationFrame(tryInit);  // wait for ThreeCanvas to set refs
                return;
            }
            cleanup = init(renderer, scene, camera);
        };
        tryInit();

        return () => {
            cancelAnimationFrame(raf);
            cleanup?.();
        };
    }, []);

    return null;
};

function init(
    renderer: THREE.WebGLRenderer,
    scene: THREE.Scene,
    camera: THREE.Camera,
): () => void {
    {
        // NOTE: do NOT enable localClippingEnabled or touch materials until a
        // plane actually exists — doing it eagerly forces a full shader
        // recompile of the whole model on load (a real regression on big models).
        let clippingApplied = false;

        const container = new THREE.Group();
        container.name = "__section_planes__";
        container.userData.__excludeFromFit = true;  // keep caps/stencil out of zoom-to-all
        scene.add(container);

        // Live THREE.Plane per store-plane id; the SAME instances are shared by
        // the geometry materials, stencil groups, caps and helpers, so mutating
        // a plane's constant during a gizmo drag updates everything at once.
        const planeById = new Map<string, THREE.Plane>();
        const capById = new Map<string, THREE.Mesh[]>();
        const visualById = new Map<string, THREE.Group>();
        let modelCenter = new THREE.Vector3();

        // Gizmo: drags a handle along the active plane's normal.
        const handle = new THREE.Object3D();
        handle.userData.__excludeFromFit = true;
        scene.add(handle);
        const gizmo = new TransformControls(camera, viewportInputElement(renderer));
        gizmo.setMode("translate");
        gizmo.setSpace("world");
        const gizmoHelper = gizmo.getHelper();
        gizmoHelper.visible = false;
        gizmoHelper.userData.__excludeFromFit = true;  // gizmo scales w/ distance — never fit to it
        scene.add(gizmoHelper);

        gizmo.addEventListener("dragging-changed", (e: any) => {
            const runtimeCtl = getViewerRuntime().controls.current;
            if (runtimeCtl) runtimeCtl.enabled = !e.value;
            if (!e.value) {
                // Commit final position to the store (triggers a clean rebuild).
                const id = useSectionStore.getState().activeId;
                const sp = useSectionStore.getState().planes.find((p) => p.id === id);
                if (id && sp) {
                    const n = new THREE.Vector3(...sp.normal);
                    useSectionStore.getState().setConstant(id, -n.dot(handle.position));
                }
                setSectionDrag(null);
            }
            requestRender();
        });
        const planeBasis = (plane: THREE.Plane) => {
            const n = plane.normal.clone().normalize();
            const refAxis = Math.abs(n.z) < 0.9 ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(1, 0, 0);
            const u = new THREE.Vector3().crossVectors(n, refAxis).normalize();
            const v = new THREE.Vector3().crossVectors(n, u);
            return {u, v, n};
        };

        const orientPlaneVisual = (group: THREE.Object3D, plane: THREE.Plane, center: THREE.Vector3) => {
            const {u, v, n} = planeBasis(plane);
            const p = plane.projectPoint(center, new THREE.Vector3());
            group.position.copy(p);
            group.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(u, v, n));
        };

        const createSectionPlaneVisual = (
            plane: THREE.Plane,
            bb: THREE.Box3 | null,
            active: boolean,
        ): THREE.Group => {
            const {u, v} = planeBasis(plane);
            const extents = bb ? bb.getSize(new THREE.Vector3()).multiplyScalar(0.5) : new THREE.Vector3(25, 25, 25);
            const diagonal = bb ? bb.getSize(new THREE.Vector3()).length() || 1 : 50;
            const projU = Math.abs(u.x) * extents.x + Math.abs(u.y) * extents.y + Math.abs(u.z) * extents.z;
            const projV = Math.abs(v.x) * extents.x + Math.abs(v.y) * extents.y + Math.abs(v.z) * extents.z;
            const pad = Math.max(diagonal * 0.06, 0.05);
            const minHalf = Math.max(diagonal * 0.12, 0.1);
            const halfU = Math.max(projU + pad, minHalf);
            const halfV = Math.max(projV + pad, minHalf);

            const group = new THREE.Group();
            group.layers.set(1);

            // Translucent tinted plane fill (double-sided, polygon-offset so it never z-fights with caps).
            const fillGeo = new THREE.PlaneGeometry(halfU * 2, halfV * 2);
            const fillMat = new THREE.MeshBasicMaterial({
                color: active ? 0x3b82f6 : 0x60a5fa,
                transparent: true,
                opacity: active ? 0.06 : 0.03,
                side: THREE.DoubleSide,
                // Flat, so its back never shows through its front: without this three.js draws it once per
                // side, and looks its program up again for each, every frame.
                forceSinglePass: true,
                depthWrite: false,
                polygonOffset: true,
                polygonOffsetFactor: -1,
                polygonOffsetUnits: -1,
            });
            const fill = new THREE.Mesh(fillGeo, fillMat);
            fill.renderOrder = active ? 11 : 10;
            fill.layers.set(1);
            fill.userData.__disposeGeometry = true;
            group.add(fill);

            // Crisp border outline.
            const borderPts = new Float32Array([
                -halfU, -halfV, 0, halfU, -halfV, 0,
                halfU, -halfV, 0, halfU, halfV, 0,
                halfU, halfV, 0, -halfU, halfV, 0,
                -halfU, halfV, 0, -halfU, -halfV, 0,
            ]);
            const borderGeo = new THREE.BufferGeometry();
            borderGeo.setAttribute("position", new THREE.BufferAttribute(borderPts, 3));
            const border = new THREE.LineSegments(
                borderGeo,
                new THREE.LineBasicMaterial({color: active ? 0x3b82f6 : 0x64748b, depthTest: false}),
            );
            border.renderOrder = 110;
            border.layers.set(1);
            border.userData.__disposeGeometry = true;
            group.add(border);

            // CAD corner brackets on the active plane.
            if (active) {
                const arm = Math.min(halfU, halfV) * 0.18;
                const bPts: number[] = [];
                for (const [sx, sy] of [[-1, -1], [1, -1], [1, 1], [-1, 1]] as const) {
                    const cx = sx * halfU, cy = sy * halfV;
                    bPts.push(cx, cy, 0, cx - sx * arm, cy, 0);
                    bPts.push(cx, cy, 0, cx, cy - sy * arm, 0);
                }
                const bracketGeo = new THREE.BufferGeometry();
                bracketGeo.setAttribute("position", new THREE.BufferAttribute(new Float32Array(bPts), 3));
                const brackets = new THREE.LineSegments(
                    bracketGeo,
                    new THREE.LineBasicMaterial({color: 0x60a5fa, depthTest: false}),
                );
                brackets.renderOrder = 111;
                brackets.layers.set(1);
                brackets.userData.__disposeGeometry = true;
                group.add(brackets);
            }

            orientPlaneVisual(group, plane, modelCenter);
            return group;
        };

        gizmo.addEventListener("objectChange", () => {
            const id = useSectionStore.getState().activeId;
            if (!id) return;
            const plane = planeById.get(id);
            const sp = useSectionStore.getState().planes.find((p) => p.id === id);
            const caps = capById.get(id);
            const visual = visualById.get(id);
            if (!plane || !sp) return;
            // Live update without a store write (no rebuild mid-drag).
            const n = new THREE.Vector3(...sp.normal);
            plane.constant = -n.dot(handle.position);
            setSectionDrag({id, constant: plane.constant});
            if (caps) for (const cap of caps) orientCapToPlane(cap, plane);
            if (visual) orientPlaneVisual(visual, plane, modelCenter);
            requestRender();
        });

        const isEffectivelyVisible = (o: THREE.Object3D): boolean => {
            let cur: THREE.Object3D | null = o;
            while (cur) {
                if (!cur.visible) return false;
                cur = cur.parent;
            }
            return true;
        };

        // Only visible meshes feed the stencil caps — a hidden model (e.g. the
        // original while "flipped" to a compared build) must not contribute
        // cross-section fill.
        const batchedMeshes = (): CustomBatchedMesh[] => {
            const meshes: CustomBatchedMesh[] = [];
            scene.traverse((o) => {
                if (o instanceof CustomBatchedMesh && isEffectivelyVisible(o)) meshes.push(o);
            });
            return meshes;
        };

        const applyMaterialClipping = (planes: THREE.Plane[]) => {
            // No planes and nothing previously clipped → skip the (expensive)
            // material walk + recompile entirely. This keeps model load fast.
            if (planes.length === 0 && !clippingApplied) return;
            if (planes.length > 0) renderer.localClippingEnabled = true;
            clippingApplied = planes.length > 0;
            const cp = planes.length ? planes : null;
            // Keep the GPU picker's pick render clipped the same way, so clicks
            // on cut-exposed interior elements hit the visible element instead
            // of the (invisible) cut-away shell in front of it.
            gpuMeshPicker.setClippingPlanes(planes);
            // And for overlays built after this walk (beam lines repainted by a
            // field, number labels, glyphs): clipWithModel seeds them from here.
            setSectionClippingPlanes(cp);
            const setClip = (mat: unknown, shadows: boolean) => applyClippingPlanes(mat, cp, shadows);
            scene.traverse((o) => {
                // Plugin-contributed result overlays (a coloured field mesh, feature
                // lines, markers) opt into section clipping by tagging themselves.
                // Checked FIRST and for ANY object type — otherwise a tagged
                // THREE.LineSegments overlay is caught by the isLineSegments branch
                // below and skipped, so it renders UNCLIPPED (stray lines / grey
                // backfaces through the cut). Generic — core names no plugin.
                if (o.userData?.__clipWithModel) {
                    setClip((o as unknown as { material?: unknown }).material, false);
                } else if (o instanceof CustomBatchedMesh) {
                    setClip(o.material, true);
                } else if ((o as THREE.LineSegments).isLineSegments) {
                    // Design edge overlay (custom ShaderMaterial w/ clipping:true) —
                    // cut it too. Gated on uVisibleTex so UI line helpers (the
                    // PlaneHelper, grid, axes) are NOT clipped. The FEA element-edge
                    // wireframe uses a plain LineBasicMaterial and is instead tagged
                    // __clipWithModel at creation, handled by the branch above.
                    const mat: any = (o as THREE.LineSegments).material;
                    if (mat?.uniforms?.uVisibleTex) setClip(mat, false);
                }
            });
        };

        const disposeContainer = () => {
            for (let i = container.children.length - 1; i >= 0; i--) {
                const o = container.children[i];
                o.traverse((m: any) => {
                    if ((m.userData?.__sectionCap || m.userData?.__disposeGeometry) && m.geometry?.dispose) {
                        m.geometry.dispose();
                    }
                    if (m.material) {
                        const mm = m.material;
                        (Array.isArray(mm) ? mm : [mm]).forEach((x: any) => x.dispose?.());
                    }
                });
                container.remove(o);
            }
            planeById.clear();
            capById.clear();
            visualById.clear();
        };

        const rebuild = () => {
            if (!getViewerRuntime().scene.current) return;
            disposeContainer();

            const st = useSectionStore.getState();
            const enabled = st.planes.filter((p) => p.enabled);
            const planes = enabled.map((p) => {
                const pl = new THREE.Plane(new THREE.Vector3(...p.normal).normalize(), p.constant);
                planeById.set(p.id, pl);
                return pl;
            });

            applyMaterialClipping(planes);

            const b = sectionBounds();
            // Nothing on screen: the planes stay set for what comes next, with nothing drawn for them.
            if (!b) {
                gizmo.detach();
                setSectionDrag(null);
                gizmo.enabled = false;
                gizmoHelper.visible = false;
                requestRender();
                return;
            }
            const bb = new THREE.Box3(new THREE.Vector3(b[0], b[1], b[2]), new THREE.Vector3(b[3], b[4], b[5]));
            modelCenter = bb.getCenter(new THREE.Vector3());
            const size = bb.getSize(new THREE.Vector3()).length() * 1.1 || 1;
            const capColor = new THREE.Color(st.capColor);
            const meshes = planes.length && st.capsVisible ? batchedMeshes() : [];
            const solidMeshes = meshes.filter((m) => {
                // Stencil capping assumes a CLOSED, OPAQUE SOLID: open shells (DoubleSide) and
                // translucent overlays have no solid interior to fill.
                const mats = Array.isArray(m.material) ? m.material : [m.material];
                return !mats.some((mm) => {
                    const mat = mm as THREE.Material | undefined;
                    return !mat || mat.side === THREE.DoubleSide || mat.transparent || mat.opacity < 1;
                });
            });

            let renderOrder = 1;
            enabled.forEach((sp) => {
                const plane = planeById.get(sp.id)!;
                const isActive = sp.id === st.activeId;

                const visual = createSectionPlaneVisual(plane, bb, isActive);
                visual.visible = st.gizmoVisible;
                visualById.set(sp.id, visual);
                container.add(visual);

                if (!st.capsVisible || solidMeshes.length === 0) return;

                const others = planes.filter((pl) => pl !== plane);
                const caps: THREE.Mesh[] = [];
                if (st.capUseGeometryColor) {
                    // Per-batch stencil + cap so each solid keeps its own material colour on the cut.
                    for (const m of solidMeshes) {
                        m.updateWorldMatrix(true, false);
                        const orig = (m as {originalMaterial?: THREE.Material | THREE.Material[]}).originalMaterial ?? m.material;
                        const mat0 = Array.isArray(orig) ? orig[0] : orig;
                        const meshColor = (mat0 as {color?: THREE.Color} | undefined)?.color ?? capColor;
                        container.add(createPlaneStencilGroup(m.geometry, plane, renderOrder, m.matrixWorld));
                        const cap = createCapMesh(plane, size, meshColor, others, renderOrder + 1);
                        cap.userData.__sectionCap = true;
                        cap.userData.__sectionCapUseGeometryColor = true;
                        caps.push(cap);
                        container.add(cap);
                        renderOrder += 2;
                    }
                } else {
                    for (const m of solidMeshes) {
                        m.updateWorldMatrix(true, false);
                        container.add(createPlaneStencilGroup(m.geometry, plane, renderOrder, m.matrixWorld));
                    }
                    const cap = createCapMesh(plane, size, capColor, others, renderOrder + 1);
                    cap.userData.__sectionCap = true;
                    caps.push(cap);
                    container.add(cap);
                    renderOrder += 2;
                }
                capById.set(sp.id, caps);
            });

            // Gizmo follows the active (and enabled) plane — unless hidden, so
            // the user can navigate without grabbing it.
            const active = enabled.find((p) => p.id === st.activeId);
            const activePlane = active ? planeById.get(active.id) : undefined;
            if (active && activePlane && st.gizmoVisible) {
                activePlane.projectPoint(modelCenter, handle.position);
                gizmo.showX = Math.abs(active.normal[0]) > 0.5;
                gizmo.showY = Math.abs(active.normal[1]) > 0.5;
                gizmo.showZ = Math.abs(active.normal[2]) > 0.5;
                gizmo.attach(handle);
                gizmo.enabled = true;
                gizmoHelper.visible = true;
            } else {
                gizmo.detach();
                gizmo.enabled = false;        // ignore pointer when hidden/none
                gizmoHelper.visible = false;
            }
            requestRender();
        };

        rebuild();
        const unsubSection = useSectionStore.subscribe(rebuild);
        // New / removed / flipped model -> the CustomBatchedMesh set changed;
        // re-apply clipping/caps so the planes follow the current geometry.
        const unsubModel = useModelState.subscribe((s, prev) => {
            if (s.boundingBox !== prev.boundingBox || s.loadedSourceNames !== prev.loadedSourceNames) {
                rebuild();
            }
        });

        return () => {
            setSectionDrag(null);
            unsubSection();
            unsubModel();
            gizmo.detach();
            gizmo.dispose();
            scene.remove(gizmoHelper);
            scene.remove(handle);
            disposeContainer();
            scene.remove(container);
            applyMaterialClipping([]);  // restore unclipped materials
            requestRender();
        };
    }
}

export default SectionPlanesController;
