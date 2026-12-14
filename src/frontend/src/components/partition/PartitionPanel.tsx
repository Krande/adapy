// FEM > Partition: the FEA partition of one joint, Abaqus CAE's Mesh module in Studio.
//
//   toolbar   pick filter (Cell | Face | Edge | Vertex, Tab), show (isolate / hide / ghost /
//             neighbours / all), clip (plane / snap to face / flip / clear), colour by, labels,
//             panes, copy reference
//   tabs      Journal | Cells | Faces | Groups | Quality, and the query below them
//   view      THE STUDIO VIEWPORT: input solids | partitioned solid | hex mesh as three ordinary
//             models side by side (`studioBinding.ts`): the regular renderer, camera, selection and
//             selected-object panel
//   bottom    the prompt (what the tool expects) and the status (build, cells, engine)
//
// A partition is its own asset (`<name>.partition.json`, `assets/partitions.ts`), opened from the
// scope's storage or from files on disk. Recompute and mesh run under the execution policy's
// `fem_partition` / `fem_mesh` families (the browser first, the worker after it).

import React, { useEffect, useMemo, useRef, useState } from "react";

import { PARTITION_SUFFIX } from "@/assets/partitions";
import { planCoreJob } from "@/services/compute/coreJobs";
import { filesApi } from "@/services/api/files";
import type { ScopeUrl } from "@/services/api/client";
import { useMeStore } from "@/state/meStore";
import { mayEdit, usePartitionStore } from "@/state/partition/partitionStore";
import { useIsAdmin } from "@/state/role";
import type { TopoKind } from "@/topo/ref";
import { useTopoSelection } from "@/topo/selectionStore";
import { currentScope } from "@/utils/systems/systems";
import { feedRunOf } from "@/services/partitionFeed";

import FeedBar, { SubsetBadge } from "./FeedBar";

import { bindStudio, hideFromStudio } from "./studioBinding";
import PaneStage from "./PaneStage";
import IgnorePanel, { ignoreTargets, toggleIgnoreSelected, useExcludesLoader } from "./IgnorePanel";
import { deleteSelectedFaces } from "./partitionEditActions";
import { isSideToggleKey, savedSideHidden, setSideHidden, toggleSide, useSideHidden } from "./sidePanel";
import { copySelectionReference } from "./QueryPanel";
import { CellsTab, CrevicesTab, FacesTab, GroupsTab, JournalTab, QualityTab, TABS, VerifyTab, type TabId } from "./PartitionTabs";
import { useVerifyStore } from "@/state/partition/verifyStore";
import MicroTab from "./MicroTab";
import TracePanel from "./TracePanel";
import { traceModeOf } from "@/utils/partition/traceView";
import { parseCrevices } from "@/utils/partition/crevices";
// The mesh-quality inspector registers itself in the Quality tab (qualitySeam.ts); its worker and
// wasm module load only when it is shown.
import "./MeshQualityInspector";

const SIDE_KEY = "ada.partition.side.v1";
/** `ignored` unset: open when the feed's excludes.json has entries. */
type SidePrefs = { lists: boolean; query: boolean; ignored?: boolean };
function loadSidePrefs(): SidePrefs {
  try {
    const v = JSON.parse(localStorage.getItem(SIDE_KEY) ?? "{}") as Partial<SidePrefs>;
    return { lists: v.lists !== false, query: v.query !== false, ...(typeof v.ignored === "boolean" ? { ignored: v.ignored } : {}) };
  } catch {
    return { lists: true, query: true };
  }
}
function saveSidePrefs(v: SidePrefs): void {
  try {
    localStorage.setItem(SIDE_KEY, JSON.stringify(v));
  } catch {
    // not kept
  }
}

/** A collapsible section of the side panel. */
function Section({ title, open, onToggle, grow, children }: { title: string; open: boolean; onToggle: () => void; grow?: boolean; children: React.ReactNode }) {
  return (
    <div className={`flex flex-col min-h-0 border-b border-gray-700 ${open && grow ? "flex-1" : open ? "max-h-[45%]" : ""}`} data-testid={`side-${title.toLowerCase().replace(/\s*\(.*\)$/, "").replace(/\s+/g, "-")}`}>
      <button className="flex items-center gap-1 px-2 py-0.5 text-[11px] uppercase tracking-wide text-gray-400 hover:text-white bg-gray-800/60" onClick={onToggle} aria-expanded={open}>
        <span>{open ? "▾" : "▸"}</span>
        {title}
      </button>
      {open ? children : null}
    </div>
  );
}

const PROMPTS: Record<TopoKind, string> = {
  solid: "Select cells (Shift / Ctrl toggle, Alt pick through, Tab: next filter)",
  face: "Select faces -- internal faces: clip, ghost, or Alt+click again and again to go through",
  edge: "Select edges to seed (Shift / Ctrl toggle)",
  vertex: "Select vertices",
};
const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40 disabled:hover:bg-transparent";

function readFile(f: File): Promise<ArrayBuffer> {
  return f.arrayBuffer();
}

function OpenBar() {
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const files = useRef<HTMLInputElement>(null);

  const openLocal = async (list: FileList | null) => {
    if (!list?.length) return;
    const arr = [...list];
    const json = arr.find((f) => f.name.toLowerCase().endsWith(".json"));
    const glbs = arr.filter((f) => f.name.toLowerCase().endsWith(".glb"));
    const mesh = glbs.find((f) => /mesh/i.test(f.name));
    const cells = glbs.find((f) => f !== mesh) ?? glbs[0];
    if (!cells) {
      setNote("pick the partition's cells GLB (and its .partition.json)");
      return;
    }
    usePartitionStore.getState().open({
      key: json?.name ?? cells.name.replace(/\.glb$/i, PARTITION_SUFFIX),
      partitionJson: json ? await json.text() : null,
      glb: await readFile(cells),
      meshGlb: mesh && mesh !== cells ? await readFile(mesh) : null,
    });
    setNote(null);
  };

  const openStored = async () => {
    if (!key.trim()) return;
    setBusy(true);
    try {
      const scope = currentScope() as ScopeUrl;
      const text = new TextDecoder().decode(await filesApi.getBlob(scope, key.trim()));
      const raw = JSON.parse(text) as { result?: { topo_glb?: string; cells_glb?: string; mesh_glb?: string } };
      const glbKey = raw.result?.topo_glb ?? raw.result?.cells_glb ?? key.trim().replace(/\.partition\.json$/i, ".partition.glb");
      const glb = await filesApi.getBlob(scope, glbKey);
      const meshGlb = raw.result?.mesh_glb ? await filesApi.getBlob(scope, raw.result.mesh_glb).catch(() => null) : null;
      usePartitionStore.getState().open({ key: key.trim(), partitionJson: text, glb, meshGlb });
      setNote(null);
    } catch (e) {
      setNote(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <input className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 w-56" placeholder={`storage key …${PARTITION_SUFFIX}`} value={key} onChange={(e) => setKey(e.target.value)} />
      <button className={btn} disabled={busy || !key.trim()} onClick={() => void openStored()}>
        Open
      </button>
      <button className={btn} onClick={() => files.current?.click()} title="A .partition.json with its cells (or topology) GLB, optionally a mesh GLB">
        Open files…
      </button>
      <input ref={files} type="file" multiple accept=".json,.glb" className="hidden" data-testid="partition-files" onChange={(e) => void openLocal(e.target.files)} />
      {note ? <span className="text-red-300">{note}</span> : null}
    </div>
  );
}

function StatusLine() {
  const index = usePartitionStore((s) => s.index);
  const filter = useTopoSelection((s) => s.filter);
  const pickElement = usePartitionStore((s) => s.pickElement);
  const unresolved = usePartitionStore((s) => s.unresolved);
  const replay = usePartitionStore((s) => s.replay);
  const error = usePartitionStore((s) => s.error);
  const engines = useMemo(() => {
    try {
      const fmt = (f: "fem_partition" | "fem_mesh") => planCoreJob(f).engines.join(" → ") || "none";
      return `partition ${fmt("fem_partition")} · mesh ${fmt("fem_mesh")}`;
    } catch {
      return "";
    }
  }, []);
  const failed = replay?.outcomes.filter((o) => o.status === "failed").length ?? 0;
  const prompt = pickElement ? "Select a mesh element in the Mesh pane to inspect its geometry and quality (Alt pick through, Tab: next filter)" : PROMPTS[filter];
  return (
    <div className="flex flex-col gap-0.5 px-2 py-1 border-t border-gray-700 text-xs" data-testid="partition-status">
      <div className="text-cyan-200">{prompt}</div>
      <div className="flex flex-wrap gap-3 text-gray-400">
        {error ? <span className="text-red-300">{error}</span> : null}
        {index ? (
          <>
            <span>build {index.model.build || "—"}</span>
            <span>
              {index.model.cells.length} cells · {index.model.faces.length} faces ({index.model.faces.filter((f) => f.kind === "internal").length} internal) · {index.model.edges.length} edges ·{" "}
              {index.model.vertices.length} vertices
            </span>
            <span>{index.model.origin === "topo-glb" ? "topology GLB" : "topology derived from cell meshes"}</span>
            {unresolved.length ? <span className="text-amber-300">{unresolved.length} partition locators unresolved</span> : null}
            {failed ? <span className="text-red-300">{failed} journal feature{failed === 1 ? "" : "s"} failed</span> : null}
          </>
        ) : null}
        <span className="ml-auto">engine: {engines}</span>
      </div>
    </div>
  );
}

export default function PartitionPanel() {
  const [tab, setTab] = useState<TabId>("cells");
  // The Crevices tab only when the run's report has the field.
  const feedReport = usePartitionStore((s) => s.feed?.report);
  const hasCrevices = useMemo(() => parseCrevices(feedReport) !== null, [feedReport]);
  const micro = usePartitionStore((s) => s.micro);
  // The Trace tab while the display mode is a trace mode (contacts, crevices, an algorithm); picking
  // one opens it.
  const colourBy = usePartitionStore((s) => s.colourBy);
  const tracing = traceModeOf(colourBy) !== null;
  useEffect(() => {
    if (tracing) setTab("trace");
    else setTab((t) => (t === "trace" ? "cells" : t));
  }, [colourBy, tracing]);
  const verifyStatus = useVerifyStore((s) => s.status);
  const prevVerifyStatus = useRef(verifyStatus);
  useEffect(() => {
    if (prevVerifyStatus.current !== "running" && verifyStatus === "running") {
      setTab("verify");
    }
    prevVerifyStatus.current = verifyStatus;
  }, [verifyStatus]);
  const index = usePartitionStore((s) => s.index);
  const doc = usePartitionStore((s) => s.doc);
  const isAdmin = useIsAdmin();
  const sub = useMeStore((s) => s.sub);
  const email = useMeStore((s) => s.email);
  const key = usePartitionStore((s) => s.key);
  // A feed run (dev only, the local viewer) is always open for feedback.
  const editable = mayEdit(doc, { sub, email }, isAdmin) || feedRunOf(key) !== null;

  // This viewer's last choice of the panel hidden or shown, applied when the mode opens.
  useEffect(() => {
    const saved = savedSideHidden();
    if (saved !== null) setSideHidden(saved, false);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA")) return;
      if (!usePartitionStore.getState().index) return;
      // Shift+H / Shift+U and the other hide / show keys are the viewer's own (its keymap and undo),
      // acting on the panes through `paneVisibility` (studioBinding).
      if (!e.ctrlKey && !e.metaKey && !e.altKey && e.key.toLowerCase() === "i" && ignoreTargets().length) {
        e.preventDefault();
        void toggleIgnoreSelected();
      } else if (isSideToggleKey(e)) {
        // "\": hide / show this panel (the panes take the width).
        if (toggleSide()) e.preventDefault();
      } else if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "c") {
        e.preventDefault();
        void copySelectionReference();
      } else if (e.key === "Delete" && !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey) {
        // Face mode: remove the selected partition faces (merging their cells).
        if (deleteSelectedFaces()) {
          e.preventDefault();
          e.stopImmediatePropagation();
        }
      } else if (e.key === "Tab" && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        const ps = usePartitionStore.getState();
        const ts = useTopoSelection.getState();
        if (ps.pickElement) {
          ps.setPickElement(false);
          ts.setFilter(e.shiftKey ? "vertex" : "solid");
        } else if (ps.meshVol && ((!e.shiftKey && ts.filter === "vertex") || (e.shiftKey && ts.filter === "solid"))) {
          ps.setPickElement(true);
        } else {
          ts.cycleFilter(e.shiftKey);
        }
      } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && (e.key === "z" || e.key === "y") && usePartitionStore.getState().lastDomain === "journal") {
        // The journal was touched last: its history takes the key, not the viewer's.
        const done = e.key === "z" ? usePartitionStore.getState().undoJournal() : usePartitionStore.getState().redoJournal();
        if (done) {
          e.preventDefault();
          e.stopImmediatePropagation();
        }
      }
    };
    window.addEventListener("keydown", onKey, { capture: true });
    return () => window.removeEventListener("keydown", onKey, { capture: true });
  }, []);

  // The panes live in the Studio viewport while this panel is on screen.
  useEffect(() => {
    const stop = bindStudio();
    return () => {
      stop();
      hideFromStudio();
    };
  }, []);

  const pickNote = usePartitionStore((s) => s.pickNote);
  const [prefs, setPrefs] = useState<SidePrefs>(() => loadSidePrefs());
  const narrow = useSideHidden();
  const excludes = usePartitionStore((s) => s.excludes);
  const ignoredOpen = prefs.ignored ?? (excludes?.length ?? 0) > 0;
  // The feed's excludes.json, whether or not its section is open: the right-click menu, the toolbar
  // and the I key ignore through it.
  const excludesNote = useExcludesLoader(feedRunOf(key));
  const togglePref = (k: keyof SidePrefs) =>
    setPrefs((p) => {
      const next = { ...p, [k]: k === "ignored" ? !ignoredOpen : !p[k] };
      saveSidePrefs(next);
      return next;
    });
  const showLists = prefs.lists;
  const showQuery = prefs.query;

  return (
    <div className={`flex flex-col h-full min-h-0 text-white bg-gray-900 ${narrow ? "[&>*:not([data-keep])]:hidden" : ""}`} data-testid="partition-panel" data-side-hidden={narrow || undefined}>
      {narrow ? (
        // Hidden: the column is a strip; only this, and the panes (portalled into the view), remain.
        <button data-keep className="m-0.5 h-6 w-6 rounded text-xs bg-gray-800 hover:bg-gray-700" title="Show the partition panel (\\)" onClick={() => setSideHidden(false)} data-testid="side-show">
          ▸
        </button>
      ) : null}
      <div className="flex items-center gap-3 px-2 py-1 border-b border-gray-700">
        <span className="text-sm font-semibold">Partition{doc ? `: ${doc.name}` : ""}</span>
        <SubsetBadge />
        {doc && !editable ? <span className="text-xs text-amber-300">read only</span> : null}
        <OpenBar />
        {pickNote ? (
          <span className="ml-auto text-xs rounded bg-gray-800 border border-cyan-600 px-2" data-testid="pick-through-chip" title="Alt+click the same spot again for the next one">
            {pickNote}
          </span>
        ) : null}
      </div>
      <FeedBar />
      <Section title="Lists" open={showLists} onToggle={() => togglePref("lists")} grow>
        <div className="flex border-b border-gray-700 text-xs">
          {TABS.filter((t) => (t.id !== "crevices" || hasCrevices) && (t.id !== "micro" || micro !== null) && (t.id !== "trace" || tracing)).map((t) => (
            <button key={t.id} className={`px-2 py-1 ${tab === t.id ? "bg-gray-700 text-white" : "text-gray-400 hover:text-white"}`} onClick={() => setTab(t.id)} data-testid={`tab-${t.id}`}>
              {t.id === "micro" && micro ? `Micro-features (${micro.length})` : t.label}
            </button>
          ))}
        </div>
        <div className="flex-1 min-h-0 overflow-y-auto">
          {index ? (
            tab === "trace" && tracing ? <TracePanel /> : tab === "journal" ? <JournalTab editable={editable} /> : tab === "cells" ? <CellsTab /> : tab === "faces" ? <FacesTab /> : tab === "groups" ? <GroupsTab /> : tab === "verify" ? <VerifyTab /> : tab === "crevices" && hasCrevices ? <CrevicesTab editable={editable} /> : tab === "micro" && micro !== null ? <MicroTab editable={editable} /> : <QualityTab />
          ) : (
            <div className="p-2 text-xs text-gray-400">Open a partition: its .partition.json and cells (or topology) GLB.</div>
          )}
        </div>
      </Section>
      {feedRunOf(key) ? (
        <Section title={`Ignored bodies${excludes?.length ? ` (${excludes.length})` : ""}`} open={ignoredOpen} onToggle={() => togglePref("ignored")}>
          <div className="overflow-y-auto min-h-0">
            {excludesNote ? <div className="px-2 text-xs text-red-300">excludes.json: {excludesNote}</div> : null}
            <IgnorePanel />
          </div>
        </Section>
      ) : null}
      {/* The toolbar, the three windows and the legend: in the Studio view's area. */}
      <PaneStage editable={editable} />
      <StatusLine />
    </div>
  );
}
