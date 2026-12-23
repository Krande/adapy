// The partition mode's three windows -- input solids | partitioned solid | hex mesh -- each an
// instance of ADA Studio's own WebGPU viewport (`NativeScene` + `createNativeViewportApi`, what the
// Studio view itself runs on the WebGPU backend): the same renderer, materials, lighting, picking,
// camera controls and section planes. One camera (a move in one window moves the others) and one
// selection (`studioBinding.ts`).
//
// Backend: the main viewer's own choice (Performance > Renderer, `usePerfStore.renderBackend`).
// When it draws with WebGPU, so do the panes; when it draws with three.js / WebGL, or WebGPU cannot
// start here, the panes fall back to the Studio view itself (the WebGL viewport is one per page):
// the three models side by side in its scene, with everything else the same.

import React, { useEffect, useRef, useState } from "react";

import { modelPoint } from "@/plugins/scenePicks";
import { usePerfStore } from "@/state/perfStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useSectionStore } from "@/state/sectionStore";
import { linearHexText } from "@/utils/scene/sceneColor";
import { ensureViewportInput } from "@/viewport/input";
import { notifyViewportPick } from "@/viewport/api/viewportApi";
import { createNativeViewportApi } from "@/viewport/native/nativeViewportApi";
import { NativeScene, splitObjectKey } from "@/viewport/native/nativeScene";

import { linkCameras } from "@/utils/partition/paneCamera";
import { createPaneFocus } from "@/utils/partition/paneFocus";
import { partitionViewSlices } from "@/state/partition/partitionStore";
import { recordViewerAction } from "@/utils/scene/viewerHistory";
import { setSpaceMouseTarget } from "@/utils/spacemouse/spaceMouseTarget";
import { dragSplitter, loadPaneLayout, normaliseSizes, savePaneLayout, type PaneLayoutPrefs } from "@/utils/partition/paneSizes";

import { paneViewport, setPaneTargets, showAllInPanes, type PaneTarget, type StudioPane } from "./studioBinding";
import CreateMesh from "./CreateMesh";
import MeshPaneHeader from "./MeshPaneHeader";
import VerifyPaneHeader from "./VerifyPaneHeader";

const ORDER: StudioPane[] = ["input", "adjusted", "partition", "mesh", "verify"];
const TITLES: Record<StudioPane, string> = { input: "Input solids", adjusted: "Adjusted solids", partition: "Partitioned solid", mesh: "Hex mesh", verify: "Verify" };

/** Whether the main viewer draws with WebGPU (and this browser has it). */
export function viewerDrawsWebGpu(backend: string): boolean {
  return backend !== "three" && typeof navigator !== "undefined" && "gpu" in navigator;
}

export default function PartitionPanes() {
  const backend = usePerfStore((s) => s.renderBackend);
  const panes = usePartitionStore((s) => s.panes);
  const hasAdjusted = usePartitionStore((s) => !!s.adjustedGlb);
  const hasMesh = usePartitionStore((s) => !!s.meshGlb || !!s.meshVol);
  const gpu = viewerDrawsWebGpu(backend);
  const [state, setState] = useState<"off" | "starting" | "active" | "failed">("off");
  const [error, setError] = useState<string | null>(null);
  const hosts = useRef<Partial<Record<StudioPane, HTMLDivElement | null>>>({});

  const scenesRef = useRef<Partial<Record<StudioPane, { target: PaneTarget; cleanup: () => void }>>>({});
  const creatingRef = useRef<Set<StudioPane>>(new Set());
  const sharedCleanupRef = useRef<(() => void) | null>(null);
  const activeRunRef = useRef(0);

  // Tear down all pane scenes when switching off WebGPU or unmounting.
  useEffect(() => {
    if (!gpu) {
      activeRunRef.current++;
      sharedCleanupRef.current?.();
      sharedCleanupRef.current = null;
      for (const p of ORDER) {
        const entry = scenesRef.current[p];
        if (!entry) continue;
        entry.cleanup();
        entry.target.scene?.dispose();
        delete scenesRef.current[p];
      }
      creatingRef.current.clear();
      setState("off");
      setPaneTargets(null);
      return;
    }
    const runId = ++activeRunRef.current;
    return () => {
      if (activeRunRef.current === runId) activeRunRef.current++;
      sharedCleanupRef.current?.();
      sharedCleanupRef.current = null;
      setPaneTargets(null, { reload: false });
      for (const p of ORDER) {
        const entry = scenesRef.current[p];
        if (!entry) continue;
        entry.cleanup();
        entry.target.scene?.dispose();
        delete scenesRef.current[p];
      }
      creatingRef.current.clear();
    };
  }, [gpu]);

  // Lazily create a pane's NativeScene only when that pane is actually shown, and dispose any pane's
  // NativeScene when hidden so hidden panes never hold live WebGPU swapchains/render targets.
  useEffect(() => {
    if (!gpu) return;
    const runId = activeRunRef.current;

    const rewireSharedTargets = () => {
      sharedCleanupRef.current?.();
      const sharedCleanups: (() => void)[] = [];
      const targets: Partial<Record<StudioPane, PaneTarget>> = {};
      for (const p of ORDER) {
        const entry = scenesRef.current[p];
        if (entry) targets[p] = entry.target;
      }
      const activeApis = Object.values(targets).map((t) => t!.api);
      if (activeApis.length > 1) {
        sharedCleanups.push(linkCameras(activeApis));
      }
      const activePanes = ORDER.filter((p) => targets[p]);
      if (activePanes.length > 0) {
        const focus = createPaneFocus(activePanes);
        for (const p of activePanes) {
          const host = hosts.current[p];
          if (!host) continue;
          const on = (type: "pointerenter" | "pointerleave" | "pointerdown", fn: () => void) => {
            host.addEventListener(type, fn);
            sharedCleanups.push(() => host.removeEventListener(type, fn));
          };
          on("pointerenter", () => focus.enter(p));
          on("pointerleave", () => focus.leave(p));
          on("pointerdown", () => focus.press(p));
        }
        sharedCleanups.push(
          setSpaceMouseTarget(() => {
            const p = focus.current();
            return p ? (targets[p]?.api ?? null) : null;
          }),
        );
      }
      sharedCleanupRef.current = () => sharedCleanups.forEach((f) => f());
      setPaneTargets(Object.keys(targets).length > 0 ? targets : null);
    };

    // Dispose scenes for panes that were hidden.
    let disposedAny = false;
    for (const p of ORDER) {
      if (!panes[p] && scenesRef.current[p]) {
        const entry = scenesRef.current[p]!;
        entry.cleanup();
        entry.target.scene?.dispose();
        delete scenesRef.current[p];
        disposedAny = true;
      }
    }

    const needed = ORDER.filter((p) => panes[p] && hosts.current[p] && !scenesRef.current[p] && !creatingRef.current.has(p));
    if (!needed.length) {
      if (disposedAny) rewireSharedTargets();
      return;
    }
    for (const p of needed) creatingRef.current.add(p);
    if (Object.keys(scenesRef.current).length === 0) setState("starting");
    void (async () => {
      try {
        const created = await Promise.all(
          needed.map(async (p) => {
            const host = hosts.current[p]!;
            const scene = await NativeScene.create(host, ensureViewportInput(host));
            if (scene.failure) {
              scene.dispose();
              throw new Error(scene.failure);
            }
            return { p, host, scene };
          }),
        );
        if (activeRunRef.current !== runId) {
          for (const { scene } of created) scene.dispose();
          return;
        }
        const currentPanes = usePartitionStore.getState().panes;
        // Align newly opened panes with any existing pane's camera pose.
        const existingPose = ORDER.map((p) => scenesRef.current[p]?.target.api.cameraPose()).find((pose) => !!pose) ?? null;
        for (const { p, scene } of created) {
          creatingRef.current.delete(p);
          if (!currentPanes[p]) {
            scene.dispose();
            continue;
          }
          scene.onPick = (key, world) =>
            notifyViewportPick({ ref: key ? splitObjectKey(key) : null, point: world ? modelPoint(world, scene.sceneOffset) : null });
          const cut = () => {
            const { planes, capColor, capsVisible, capUseGeometryColor } = useSectionStore.getState();
            scene.setSectionPlanes(
              planes.filter((x) => x.enabled),
              capUseGeometryColor ? null : linearHexText(capColor),
              capsVisible,
            );
          };
          cut();
          const unsubSection = useSectionStore.subscribe(cut);
          const api = createNativeViewportApi(scene);
          if (existingPose) {
            api.setCameraPose(existingPose.eye, existingPose.target, existingPose.roll ?? 0);
            api.setCameraFov?.(existingPose.fovDeg);
          }
          scenesRef.current[p] = { target: { api, scene }, cleanup: unsubSection };
        }
        rewireSharedTargets();
        setState("active");
      } catch (err) {
        for (const p of needed) creatingRef.current.delete(p);
        if (activeRunRef.current !== runId) return;
        sharedCleanupRef.current?.();
        sharedCleanupRef.current = null;
        for (const p of ORDER) {
          const entry = scenesRef.current[p];
          if (!entry) continue;
          entry.cleanup();
          entry.target.scene?.dispose();
          delete scenesRef.current[p];
        }
        setError(err instanceof Error ? err.message : String(err));
        setState("failed");
        setPaneTargets(null); // the fallback: the Studio view
      }
    })();
  }, [gpu, panes]);

  if (!gpu || state === "failed") {
    // The Studio view behind shows the panes: this stage lets the pointer through to it.
    return (
      <div className="h-full pointer-events-none flex items-end justify-center p-2" data-testid="partition-panes-fallback">
        <div className="pointer-events-auto rounded bg-gray-900/80 px-2 py-1 text-[11px] text-gray-300">
          {state === "failed" ? `WebGPU could not start here (${error}): ` : "WebGL: "}
          the panes are shown side by side in the Studio view.
          {hasMesh ? null : <span className="ml-2 text-amber-300" data-testid="mesh-source">No mesh in this run. <CreateMesh /></span>}
        </div>
      </div>
    );
  }
  return <PaneWindows hosts={hosts} panes={panes} hasAdjusted={hasAdjusted} starting={state === "starting"} />;
}

/** The pane windows with splitters between them (drag; double-click resets) and a maximise
 *  toggle each; the layout is kept per user in this browser. */
function PaneWindows({
  hosts,
  panes,
  hasAdjusted,
  starting,
}: {
  hosts: React.MutableRefObject<Partial<Record<StudioPane, HTMLDivElement | null>>>;
  panes: Readonly<Record<StudioPane, boolean>>;
  hasAdjusted: boolean;
  starting: boolean;
}) {
  const [prefs, setPrefs] = useState<PaneLayoutPrefs>(() => loadPaneLayout());
  const row = useRef<HTMLDivElement>(null);
  const paneContainers = useRef<Partial<Record<StudioPane, HTMLDivElement | null>>>({});
  const maximised = prefs.maximised && panes[prefs.maximised as StudioPane] ? (prefs.maximised as StudioPane) : null;
  const shown = maximised ? [maximised] : ORDER.filter((p) => panes[p]);
  const key = shown.join(",");
  const sizes = normaliseSizes(prefs.sizes[key], shown.length);
  const update = (next: PaneLayoutPrefs) => {
    setPrefs(next);
    savePaneLayout(next);
  };
  const startDrag = (i: number) => (e: React.PointerEvent) => {
    e.preventDefault();
    const width = row.current?.getBoundingClientRect().width ?? 1;
    const x0 = e.clientX;
    const base = sizes;
    let latestSizes: number[] | null = null;
    let raf = 0;
    const applyFlex = (nextSizes: number[]) => {
      for (let k = 0; k < shown.length; k++) {
        const el = paneContainers.current[shown[k]];
        if (el) el.style.flex = `${nextSizes[k]} 1 0`;
      }
    };
    const move = (ev: PointerEvent) => {
      latestSizes = dragSplitter(base, i, (ev.clientX - x0) / width);
      if (!raf) {
        raf = window.requestAnimationFrame(() => {
          raf = 0;
          if (latestSizes) applyFlex(latestSizes);
        });
      }
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
      if (raf) {
        window.cancelAnimationFrame(raf);
        raf = 0;
      }
      const committed = latestSizes;
      if (committed) {
        applyFlex(committed);
        setPrefs((pr) => {
          const next = { ...pr, sizes: { ...pr.sizes, [key]: committed } };
          savePaneLayout(next);
          return next;
        });
      }
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
  };
  return (
    <div ref={row} className="relative flex h-full min-h-0 bg-gray-900 pointer-events-auto" data-testid="partition-panes" data-backend="webgpu">
      {ORDER.map((p) => {
        const at = shown.indexOf(p);
        return (
          <React.Fragment key={p}>
            <div ref={(el) => void (paneContainers.current[p] = el)} className={`relative min-w-0 ${at < 0 ? "hidden" : ""}`} style={at < 0 ? undefined : { flex: `${sizes[at]} 1 0` }} data-testid={`pane-${p}`}>
              <div className="absolute z-10 left-0 top-0 max-w-full flex flex-wrap items-center gap-x-2 px-2 py-0.5 text-[11px] text-gray-200 bg-gray-900/70">
                <span>{TITLES[p]}</span>
                {p === "adjusted" && !hasAdjusted ? <span className="text-amber-300">(not in this run)</span> : null}
                {p === "mesh" ? <MeshPaneHeader /> : null}
                {p === "verify" ? <VerifyPaneHeader /> : null}
                {p !== "verify" ? (
                  <button className="px-1 rounded hover:bg-gray-700" title="Show what is hidden in this window" data-testid={`unhide-${p}`} onClick={() => recordViewerAction("show-all", () => showAllInPanes(p), { slices: partitionViewSlices, viewports: [paneViewport(p)] })}>
                    show all
                  </button>
                ) : null}
                <button
                  className="px-1 rounded hover:bg-gray-700"
                  title={maximised === p ? "Show all windows" : "Maximise this window"}
                  data-testid={`maximise-${p}`}
                  onClick={() => update({ ...prefs, maximised: maximised === p ? null : p })}
                >
                  {maximised === p ? "▣" : "□"}
                </button>
              </div>
              <div ref={(el) => void (hosts.current[p] = el)} className="absolute inset-0" data-pane={p} />
            </div>
            {at >= 0 && at < shown.length - 1 ? (
              <div
                className="w-1.5 shrink-0 cursor-col-resize bg-gray-700 hover:bg-cyan-600"
                role="separator"
                aria-orientation="vertical"
                title="Drag to resize; double-click to reset"
                data-testid={`splitter-${at}`}
                onPointerDown={startDrag(at)}
                onDoubleClick={() => {
                  const { [key]: _drop, ...rest } = prefs.sizes;
                  void _drop;
                  update({ ...prefs, sizes: rest });
                }}
              />
            ) : null}
          </React.Fragment>
        );
      })}
      {starting ? <div className="absolute text-xs text-gray-400 p-2">Starting WebGPU…</div> : null}
    </div>
  );
}