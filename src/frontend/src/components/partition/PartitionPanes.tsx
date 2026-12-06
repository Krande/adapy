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
import { notifyViewportPick, type ViewportApi } from "@/viewport/api/viewportApi";
import { createNativeViewportApi } from "@/viewport/native/nativeViewportApi";
import { NativeScene, splitObjectKey } from "@/viewport/native/nativeScene";

import { setPaneTargets, type PaneTarget, type StudioPane } from "./studioBinding";

const ORDER: StudioPane[] = ["input", "partition", "mesh"];
const TITLES: Record<StudioPane, string> = { input: "Input solids", partition: "Partitioned solid", mesh: "Hex mesh" };

/** Whether the main viewer draws with WebGPU (and this browser has it). */
export function viewerDrawsWebGpu(backend: string): boolean {
  return backend !== "three" && typeof navigator !== "undefined" && "gpu" in navigator;
}

export default function PartitionPanes() {
  const backend = usePerfStore((s) => s.renderBackend);
  const panes = usePartitionStore((s) => s.panes);
  const meshGlb = usePartitionStore((s) => s.meshGlb);
  const gpu = viewerDrawsWebGpu(backend);
  const [state, setState] = useState<"off" | "starting" | "active" | "failed">("off");
  const [error, setError] = useState<string | null>(null);
  const hosts = useRef<Partial<Record<StudioPane, HTMLDivElement | null>>>({});

  useEffect(() => {
    if (!gpu) {
      setState("off");
      setPaneTargets(null);
      return;
    }
    let cancelled = false;
    const scenes: NativeScene[] = [];
    const cleanups: (() => void)[] = [];
    setState("starting");
    void (async () => {
      try {
        const targets: Partial<Record<StudioPane, PaneTarget>> = {};
        for (const p of ORDER) {
          const host = hosts.current[p];
          if (!host) continue;
          const scene = await NativeScene.create(host, ensureViewportInput(host));
          scenes.push(scene);
          if (cancelled) return;
          if (scene.failure) throw new Error(scene.failure);
          // A click: the regular selected-object panel describes what was picked.
          scene.onPick = (key, world) =>
            notifyViewportPick({ ref: key ? splitObjectKey(key) : null, point: world ? modelPoint(world, scene.sceneOffset) : null });
          // The section planes the Studio view cuts by.
          const cut = () => {
            const { planes, capColor } = useSectionStore.getState();
            scene.setSectionPlanes(planes.filter((x) => x.enabled), linearHexText(capColor));
          };
          cut();
          cleanups.push(useSectionStore.subscribe(cut));
          targets[p] = { api: createNativeViewportApi(scene), scene };
        }
        // One camera: a move in any window is copied to the others.
        let syncing = false;
        const apis = Object.values(targets).map((t) => t!.api);
        for (const from of apis) {
          cleanups.push(
            from.onCameraChange(() => {
              if (syncing) return;
              const pose = from.cameraPose();
              if (!pose) return;
              syncing = true;
              try {
                for (const to of apis as ViewportApi[]) {
                  if (to === from) continue;
                  to.setCameraPose(pose.eye, pose.target, 0);
                  to.setCameraFov?.(pose.fovDeg);
                }
              } finally {
                syncing = false;
              }
            }),
          );
        }
        if (cancelled) return;
        setPaneTargets(targets);
        setState("active");
      } catch (err) {
        if (cancelled) return;
        for (const s of scenes) s.dispose();
        scenes.length = 0;
        setError(err instanceof Error ? err.message : String(err));
        setState("failed");
        setPaneTargets(null); // the fallback: the Studio view
      }
    })();
    return () => {
      cancelled = true;
      cleanups.forEach((f) => f());
      setPaneTargets(null, { reload: false });
      for (const s of scenes) s.dispose();
    };
  }, [gpu]);

  if (!gpu || state === "failed") {
    return (
      <div className="h-full flex items-center justify-center p-4 text-xs text-gray-400 text-center" data-testid="partition-panes-fallback">
        {state === "failed" ? `WebGPU could not start here (${error}). ` : "The viewer draws with WebGL: "}
        the input solids, the partitioned solid and the hex mesh are shown side by side in the Studio view.
      </div>
    );
  }
  const shown = ORDER.filter((p) => panes[p]);
  return (
    <div className="flex h-full min-h-0" data-testid="partition-panes" data-backend="webgpu">
      {ORDER.map((p) => (
        <div key={p} className={`relative min-w-0 border-r border-gray-700 last:border-r-0 ${shown.includes(p) ? "flex-1" : "hidden"}`}>
          <div className="absolute z-10 left-0 top-0 px-2 py-0.5 text-[11px] text-gray-200 bg-gray-900/70 pointer-events-none">
            {TITLES[p]}
            {p === "mesh" && !meshGlb ? <span className="ml-2 text-amber-300">not meshed</span> : null}
            <span className="ml-2 text-gray-500">WebGPU</span>
          </div>
          <div ref={(el) => void (hosts.current[p] = el)} className="absolute inset-0" data-pane={p} />
        </div>
      ))}
      {state === "starting" ? <div className="absolute text-xs text-gray-400 p-2">Starting WebGPU…</div> : null}
    </div>
  );
}
