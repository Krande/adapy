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
import MeshPaneHeader from "./MeshPaneHeader";

const ORDER: StudioPane[] = ["input", "adjusted", "partition", "mesh"];
const TITLES: Record<StudioPane, string> = { input: "Input solids", adjusted: "Adjusted solids", partition: "Partitioned solid", mesh: "Hex mesh" };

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
        // One camera: a move in any window is copied to the others, never echoed back.
        cleanups.push(linkCameras(Object.values(targets).map((t) => t!.api)));
        // The 3D mouse (the main viewer's one driver and device connection) moves the pane under the
        // pointer, else the one used last; the link above copies the move to the others.
        const focus = createPaneFocus(ORDER.filter((p) => targets[p]));
        for (const p of ORDER) {
          const host = hosts.current[p];
          if (!host || !targets[p]) continue;
          const on = (type: "pointerenter" | "pointerleave" | "pointerdown", fn: () => void) => {
            host.addEventListener(type, fn);
            cleanups.push(() => host.removeEventListener(type, fn));
          };
          on("pointerenter", () => focus.enter(p));
          on("pointerleave", () => focus.leave(p));
          on("pointerdown", () => focus.press(p));
        }
        cleanups.push(setSpaceMouseTarget(() => {
          const p = focus.current();
          return p ? (targets[p]?.api ?? null) : null;
        }));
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
    // The Studio view behind shows the panes: this stage lets the pointer through to it.
    return (
      <div className="h-full pointer-events-none flex items-end justify-center p-2" data-testid="partition-panes-fallback">
        <div className="pointer-events-auto rounded bg-gray-900/80 px-2 py-1 text-[11px] text-gray-300">
          {state === "failed" ? `WebGPU could not start here (${error}): ` : "WebGL: "}
          the panes are shown side by side in the Studio view.
          {hasMesh ? null : <span className="ml-2 text-amber-300" data-testid="mesh-source">No mesh in this run.</span>}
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
    const move = (ev: PointerEvent) => setPrefs((pr) => ({ ...pr, sizes: { ...pr.sizes, [key]: dragSplitter(base, i, (ev.clientX - x0) / width) } }));
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      setPrefs((pr) => {
        savePaneLayout(pr);
        return pr;
      });
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };
  return (
    <div ref={row} className="relative flex h-full min-h-0 bg-gray-900 pointer-events-auto" data-testid="partition-panes" data-backend="webgpu">
      {ORDER.map((p) => {
        const at = shown.indexOf(p);
        return (
          <React.Fragment key={p}>
            <div className={`relative min-w-0 ${at < 0 ? "hidden" : ""}`} style={at < 0 ? undefined : { flex: `${sizes[at]} 1 0` }} data-testid={`pane-${p}`}>
              <div className="absolute z-10 left-0 top-0 max-w-full flex flex-wrap items-center gap-x-2 px-2 py-0.5 text-[11px] text-gray-200 bg-gray-900/70">
                <span>{TITLES[p]}</span>
                {p === "adjusted" && !hasAdjusted ? <span className="text-amber-300">(not in this run)</span> : null}
                {p === "mesh" ? <MeshPaneHeader /> : null}
                <button className="px-1 rounded hover:bg-gray-700" title="Show what is hidden in this window" data-testid={`unhide-${p}`} onClick={() => recordViewerAction("show-all", () => showAllInPanes(p), { slices: partitionViewSlices, viewports: [paneViewport(p)] })}>
                  show all
                </button>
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