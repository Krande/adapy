// ThreeCanvas.tsx
import React, {useEffect, useRef} from "react";
import * as THREE from "three";
import {useModelState} from "@/state/modelState";
import {useOptionsStore} from "@/state/optionsStore";
import {OrientationGizmo} from "./sceneHelpers/OrientationGizmo";
import {setupCameraControlsHandlers} from "./sceneHelpers/setupCameraControlsHandlers";
import {setupCamera} from "./sceneHelpers/setupCamera";
import {setupControls} from "./sceneHelpers/setupControls";
import {setupLights} from "./sceneHelpers/setupLights";
import {useAppearanceStore} from "@/state/appearanceStore";
import {bindThreeAppearance} from "@/utils/scene/threeAppearance";
import {claimSceneObjects} from "@/utils/scene/ownedSceneObjects";
import {addDynamicGridHelper} from "./sceneHelpers/addDynamicGridHelper";
import {threeObjectBoxes} from "./sceneHelpers/threeObjectBoxes";
import {bindGroundGrid} from "@/utils/scene/groundGridPlacement";
import {getViewerRuntime} from "@/state/viewerRuntime";
import {setupGizmo} from "./sceneHelpers/setupGizmo";
import {setupStats} from "./sceneHelpers/setupStats";
import {releaseThreeRenderer, takeBackThreeRenderer} from "./sceneHelpers/releaseThreeRenderer";
import {setupResizeHandler} from "./sceneHelpers/setupResizeHandler";
import {setupPointerHandler} from "./sceneHelpers/setupPointerHandler";
import {useViewerRefs} from "@/state/AdaViewerContext";
import {OrbitControls} from "three/examples/jsm/controls/OrbitControls";
import {AnimationController} from "@/utils/scene/animations/AnimationController";
import {replace_model} from "@/utils/scene/handlers/update_scene_from_message";
import {tickFeaAnimation} from "@/utils/scene/fea/feaAnimationDriver";
import {applyThreeFeaDeformationGate} from "@/utils/scene/fea/threeDeformationGate";
import {applyFeaUnpaintedColor} from "@/utils/scene/fea/threeUnpaintedColor";
import {consumeDirty, isRenderSuspended, requestRender, usePerfStore} from "@/state/perfStore";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {renderProfiler} from "@/utils/scene/renderProfiler";
import {bindSpaceMouseToOptions, tickSpaceMouse} from "@/utils/spacemouse/spaceMouseDevice";
import {bindCameraMapping} from "./sceneHelpers/bindCameraMapping";
import {createThreeViewport} from "@/viewport/api/threeViewport";
import {runBeforeDraw} from "@/viewport/api/beforeDraw";
import {setActiveViewport} from "@/viewport/api/viewportApi";
import {playbackClock} from "@/state/playbackClock";
import {bindModelAnimationTrack} from "@/state/modelAnimationTrack";
import {ensureViewportInput} from "@/viewport/input";
import {controlsTarget, installOrthographicView} from "@/utils/scene/orthographicProjection";
import {useGroundGridStore} from "@/state/groundGridStore";
import {drawSelectionOutline} from "@/utils/scene/selectionOutline";
import LostGraphicsNotice from "./LostGraphicsNotice";
import {useGraphicsState} from "./useGraphicsState";


const ThreeCanvas: React.FC = () => {
    // The canvas is what FILLS this viewer's runtime: the scene, camera,
    // controls and renderer built below are the ones every other consumer of
    // the surrounding provider will read.
    const {
        scene: sceneRef,
        camera: cameraRef,
        controls: controlsRef,
        renderer: rendererRef,
        updateLight: updatelightRef,
        animationController: animationControllerRef,
    } = useViewerRefs();
    const containerRef = useRef<HTMLDivElement>(null);
    const {modelUrl, zIsUp, defaultOrbitController} = useModelState();
    const {showPerf} = useOptionsStore();
    const statsRef = useRef<{
        statsArray: any[];
        callsPanel: any;
        trisPanel: any;
    } | null>(null);


    useEffect(() => {
        const container = containerRef.current;
        if (!container) return;

        const ro = new ResizeObserver(entries => {
            for (const entry of entries) {
                const {width, height} = entry.contentRect;
                rendererRef.current?.setSize(width, height);
                if (cameraRef.current) {
                    cameraRef.current.aspect = width / height;
                    cameraRef.current.updateProjectionMatrix();
                }
            }
        });

        ro.observe(container);
        return () => {
            ro.disconnect();
        };
    }, []);

    // The 3D mouse follows its Options toggle while a canvas is mounted; off,
    // it costs nothing.
    useEffect(() => bindSpaceMouseToOptions(), []);

    useEffect(() => {
        if (!containerRef.current) return;

        // ——— INVALIDATE z-up global only once ———
        if (zIsUp) {
            THREE.Object3D.DEFAULT_UP = new THREE.Vector3(0, 0, 1)
        }
        const clock = new THREE.Clock();

        // === Scene ===
        if (!sceneRef.current) {
            const scene = new THREE.Scene();
            scene.background = new THREE.Color(useAppearanceStore.getState().background);
            sceneRef.current = scene;
        }
        const scene = sceneRef.current;
        // The scene outlives this mount: what the mount adds to it goes
        // through `owned`, so a rerun replaces it instead of stacking a copy.
        const owned = claimSceneObjects(scene, "viewer-canvas");

        // === Renderer ===
        // Antialias is decided at construction time only; toggling the
        // perfStore.antialias flag requires a reload (the Performance
        // panel surfaces this). Pixel ratio + shadowMap are driven by
        // separate live effects below so flipping them mid-session
        // takes effect without a reload.
        if (!rendererRef.current) {
            const initialPerf = usePerfStore.getState();
            // `stencil: true` is required for the section-plane caps (three r163+
            // defaults stencil OFF; without the buffer the NotEqual(0) cap test
            // always passes and the cut cross-section renders as a full plane).
            const pixelRatio = Math.min(window.devicePixelRatio, initialPerf.pixelRatioCap);
            // The one this view had, when it comes back before that is let go of.
            const renderer = takeBackThreeRenderer() ?? new THREE.WebGLRenderer({antialias: initialPerf.antialias, stencil: true});
            renderer.setSize(
                containerRef.current.clientWidth,
                containerRef.current.clientHeight,
            );
            renderer.setPixelRatio(pixelRatio);
            renderer.shadowMap.enabled = !initialPerf.disableShadowMap;
            // Under the input surface and the overlays, which a rerun may find there already.
            containerRef.current.prepend(renderer.domElement);
            // Input goes to the renderer-independent input surface (viewport/input.ts), never to a
            // renderer's canvas: the same controls then work on this viewport and the three.js-free one.
            renderer.domElement.style.pointerEvents = "none";
            rendererRef.current = renderer;
            // The scene outlives this component: a renderer made when it comes back has it all to draw.
            requestRender();
        }
        const renderer = rendererRef.current;

        ensureViewportInput(containerRef.current);

        // === Camera ===
        const camera = setupCamera(containerRef.current, zIsUp);
        cameraRef.current = camera;

        // === Orbit Controls ===
        const controls = setupControls(camera, containerRef.current, zIsUp, defaultOrbitController);
        controlsRef.current = controls;
        // Perspective or orthographic, as the projection setting says (orthographicProjection.ts).
        const orthoView = installOrthographicView(scene, camera, () => controlsTarget(controlsRef.current), requestRender);
        // This canvas is the viewport commands, keys and panels talk to (viewport/api).
        const releaseViewport = setActiveViewport(createThreeViewport({scene, camera, controls}));
        // A loaded model's moving parts play on the playback clock, from whichever viewport is up.
        bindModelAnimationTrack();
        // Which button, modifier, wheel and gesture does what: the user's mapping, kept live.
        const unbindCameraMapping = bindCameraMapping(controls, ensureViewportInput(containerRef.current));

        // === Key Handlers ===
        const removeKeyHandlers = setupCameraControlsHandlers(
            scene,
            camera,
            controls,
        );

        // === Lights ===
        // The lights, the background and the default colour follow the appearance settings.
        const {updateCameraLight, release: releaseLights} = setupLights(owned, camera);
        updatelightRef.current = updateCameraLight;
        const releaseAppearance = bindThreeAppearance(scene);

        // === Helpers ===
        const grid_helper = addDynamicGridHelper(owned);
        // Shown or not as the "Ground grid" toggle says (state/groundGridStore).
        grid_helper.visible = useGroundGridStore.getState().visible;
        const unsubGrid = useGroundGridStore.subscribe((s) => {
            grid_helper.visible = s.visible;
            requestRender();
        });
        // It follows the models: under their body once they are in.
        const unbindGrid = bindGroundGrid({
            objectBoxes: () => threeObjectBoxes(getViewerRuntime().modelKeyMap.current?.values() ?? []),
            bounds: () => {
                const {boundingBox: b, loadedSourceNames} = useModelState.getState();
                return b && loadedSourceNames.size > 0 && !b.isEmpty() ? [b.min.x, b.min.y, b.min.z, b.max.x, b.max.y, b.max.z] : null;
            },
            zIsUp,
            place: (centre) => {
                grid_helper.position.set(...centre);
                requestRender();
            },
            onModels: (listener) => useModelState.subscribe((s, p) => {
                if (s.loadedSourceNames !== p.loadedSourceNames) listener();
            }),
        });

        let gizmo: OrientationGizmo | null = null;
        if (containerRef.current && camera && controls) {
            gizmo = setupGizmo(camera, containerRef.current, controls);
        }

        // === Stats ===
        const {statsArray, callsPanel, trisPanel} = setupStats(containerRef.current);
        statsRef.current = {statsArray, callsPanel, trisPanel};

        // === Model Cache Loader ===
        // A result shown as one GLB (setModelUrl) is loaded again when the canvas is mounted again.
        if (modelUrl) replace_model({url: modelUrl});
        // === Controls events for on-demand render + adaptive DPR ===
        // OrbitControls emits 'change'/'start'/'end'; CameraControls
        // uses 'update'/'controlstart'/'controlend'. Both extend the
        // same EventDispatcher so the listener attachment shape is the
        // same; only the event names differ.
        let interactingTimer: ReturnType<typeof setTimeout> | null = null;
        const applyPixelRatio = (interacting: boolean) => {
            const p = usePerfStore.getState();
            const cap = interacting && p.adaptivePixelRatio ? 1.0 : p.pixelRatioCap;
            const ratio = Math.min(window.devicePixelRatio, cap);
            // setPixelRatio always reassigns the canvas size, which drops and
            // reallocates the drawing buffer even at an unchanged ratio: a
            // visible hitch at every gesture start/end. Only pay it on a change.
            if (renderer.getPixelRatio() !== ratio) renderer.setPixelRatio(ratio);
            requestRender();
        };
        const onControlChange = () => requestRender();
        const onControlStart = () => {
            if (interactingTimer) {
                clearTimeout(interactingTimer);
                interactingTimer = null;
            }
            applyPixelRatio(true);
        };
        const onControlEnd = () => {
            // Wait a beat after the user lets go before pushing DPR back
            // up; damping/momentum keeps moving and we want the cheap
            // pass to cover those frames too.
            if (interactingTimer) clearTimeout(interactingTimer);
            interactingTimer = setTimeout(() => applyPixelRatio(false), 200);
        };
        if (controls instanceof OrbitControls) {
            controls.addEventListener("change", onControlChange);
            controls.addEventListener("start", onControlStart);
            controls.addEventListener("end", onControlEnd);
        } else {
            (controls as any).addEventListener("update", onControlChange);
            (controls as any).addEventListener("controlstart", onControlStart);
            (controls as any).addEventListener("controlend", onControlEnd);
        }

        // === Render loop ===
        // The cleanup cancels this: an uncancelled loop outlives its mount
        // (Fast Refresh, zIsUp / controller flips) and keeps drawing the
        // whole scene into the shared renderer every frame, alongside the
        // new mount's loop.
        let rafId = 0;
        const animate = () => {
            rafId = requestAnimationFrame(animate);
            // 1) start all stats timers
            statsArray.forEach((s) => s.begin());

            // ``clock.getDelta`` is destructive — calling it more
            // than once per frame eats time from later consumers.
            // Snapshot it here and let everything below share.
            const frameDelta = clock.getDelta();

            // Fix: Always use the current reference, not the captured one
            const animActive = !!(
                animationControllerRef.current && animationControllerRef.current.currentAction
            );
            if (animActive) {
                animationControllerRef.current!.update(frameDelta);
            }

            // Streaming-FEA mode-shape oscillation. No-op when no
            // session is active or play isn't pressed.
            tickFeaAnimation(frameDelta);
            // The playback clock: every timed track shows this frame's moment. One comparison
            // while nothing plays. What a track changes asks for the frame itself.
            playbackClock.tick(performance.now());
            // After the tick, before the draw: a plugin holding the model undeformed wins.
            applyThreeFeaDeformationGate();
            applyFeaUnpaintedColor();
            // What is pinned to the model (a label on an element, an outline) moves to where it is now.
            runBeforeDraw();
            const feaPlaying = useFeaAnimationStore.getState().isPlaying;

            // 3D-mouse motion moves the pose the controls own, so it goes in
            // before their update. Returns at once while the device is idle.
            tickSpaceMouse(frameDelta, camera, controls);

            if (controls instanceof OrbitControls) {
                controls.update();
            } else {
                // snip
                controls.update(frameDelta);
            }
            updateCameraLight?.(); // ← Keep the light tracking the camera
            gizmo?.update(); // <-- keep the gizmo synced with the camera
            orthoView.beforeDraw(); // an orthographic view follows the camera's distance

            // On-demand render: skip the expensive renderer.render when
            // nothing visible has changed and no animation is in flight.
            // ``consumeDirty`` clears the global flag set by controls
            // events / requestRender() callers. Stats panels still tick
            // so the FPS overlay reflects real frame cadence.
            const perfNow = usePerfStore.getState();
            const dirty = consumeDirty();
            const shouldRender =
                !isRenderSuspended() && (!perfNow.onDemandRender || dirty || animActive || feaPlaying);
            if (shouldRender) {
                // Admin-only render profiler — brackets the draw so it can
                // capture CPU submission time + a GPU timer query. No-op
                // (one store read) unless collectRenderMetrics + admin.
                renderProfiler.beforeRender();
                renderer.render(scene, camera);
                // The white outline around the selection, over everything (no-op while nothing is selected).
                drawSelectionOutline(renderer, scene, camera, undefined, animActive || feaPlaying);
                renderProfiler.afterRender();

                // 4) update custom panels from renderer.info — only
                // updates when we actually rendered, otherwise the
                // panel would flatline at zero.
                if (callsPanel) {
                    callsPanel.update(renderer.info.render.calls, 200);
                }
                if (trisPanel) {
                    trisPanel.update(renderer.info.render.triangles, 500_000);
                }
            }

            // 5) end all stats timers
            statsArray.forEach((s) => s.end());

        };
        animate();

        const cleanupResizeHandler = setupResizeHandler(containerRef.current, camera, renderer);
        const cleanupPointerHandler = setupPointerHandler(containerRef.current, camera, scene, renderer, controls);

        return () => {
            cancelAnimationFrame(rafId);
            cleanupResizeHandler();
            cleanupPointerHandler();
            unbindCameraMapping();
            releaseViewport();
            orthoView.release();
            unsubGrid();
            unbindGrid();
            if (gizmo && containerRef.current?.contains(gizmo)) {
                containerRef.current.removeChild(gizmo);
            }
            grid_helper.dispose();
            releaseLights();
            releaseAppearance();
            owned.dispose(); // lights, the grid: everything this mount added
            if (updatelightRef.current === updateCameraLight) updatelightRef.current = null;
            removeKeyHandlers?.(); // cleanup key listeners
            if (interactingTimer) clearTimeout(interactingTimer);
            // Detach control-event listeners so they don't pile up on
            // re-mount (zIsUp / defaultOrbitController flips).
            if (controls instanceof OrbitControls) {
                controls.removeEventListener("change", onControlChange);
                controls.removeEventListener("start", onControlStart);
                controls.removeEventListener("end", onControlEnd);
            } else {
                (controls as any).removeEventListener("update", onControlChange);
                (controls as any).removeEventListener("controlstart", onControlStart);
                (controls as any).removeEventListener("controlend", onControlEnd);
            }
            // The canvas outlives the mount, so the controls' own pointer and
            // wheel listeners on it must go too.
            controls.dispose();
            // Clean up model scene from main scene
            // scene.clear();

            // Reset global state
            // sceneRef.current = null;

            // Clean up stats panels
            if (statsArray && statsArray.length > 0) {
                statsArray.forEach((stats) => {
                    containerRef.current?.removeChild(stats.dom);
                });
            }
        };
    }, [defaultOrbitController, zIsUp]);

    // The renderer goes with the component, not with each rerun of the effect above, which keeps it. After that
    // effect, so its clean-up has stopped the loop and the handlers by then. The scene stays: a renderer
    // made later uploads it again.
    useEffect(
        () => () => {
            const renderer = rendererRef.current;
            if (!renderer) return;
            rendererRef.current = null;
            releaseThreeRenderer(renderer).catch((err: unknown) => console.error("[three] releasing the renderer:", err));
        },
        [rendererRef],
    );

    const graphics = useGraphicsState(rendererRef);

    // ——— Live-subscribe perf flags that don't need a renderer rebuild ———
    // Shadow map + pixel ratio cap can be flipped on the existing
    // WebGLRenderer without recreating it. Reading them via individual
    // selectors makes the effect rerun only when that specific flag
    // changes; we also call requestRender() so the user sees the
    // change immediately under on-demand mode.
    const disableShadowMap = usePerfStore((s) => s.disableShadowMap);
    const pixelRatioCap = usePerfStore((s) => s.pixelRatioCap);
    useEffect(() => {
        const r = rendererRef.current;
        if (!r) return;
        r.shadowMap.enabled = !disableShadowMap;
        requestRender();
    }, [disableShadowMap]);
    useEffect(() => {
        const r = rendererRef.current;
        if (!r) return;
        r.setPixelRatio(Math.min(window.devicePixelRatio, pixelRatioCap));
        requestRender();
    }, [pixelRatioCap]);

    // ——— Separate effect for toggling performance panels only ———
    useEffect(() => {
        if (!statsRef.current || !containerRef.current) return;
        const {statsArray} = statsRef.current;
        statsArray.forEach(stat => {
            stat.dom.style.display = showPerf ? "block" : "none";
        });
    }, [showPerf]);

    return (
        <>
            <div ref={containerRef} className="w-full h-full relative"/>
            <LostGraphicsNotice state={graphics}/>
        </>
    );
};
export default ThreeCanvas;
