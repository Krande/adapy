// FEM > Partition: the FEA partition of one joint, Abaqus CAE's Mesh module in Studio.
//
//   toolbar   pick filter (Cell | Face | Edge | Vertex, Tab), show (isolate / hide / ghost /
//             neighbours / all), shrink + explode, clip (plane / snap to face / flip / clear),
//             colour by, labels, panes, copy reference
//   left      Journal | Cells | Faces | Groups | Quality
//   centre    Input solids | partitioned solid | hex mesh (one camera, one selection) + legend
//   right     query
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
import { mayEdit, usePartitionStore, type ColourBy, type PaneId } from "@/state/partition/partitionStore";
import { useIsAdmin } from "@/state/role";
import { useSectionStore } from "@/state/sectionStore";
import { addClipPlane, clearClips, flipActiveClip, snapClipToFace } from "@/topo/clipTool";
import { ghostOthers, hideCells, isolateCells, EMPTY_VIEW } from "@/topo/displayGroups";
import { neighbourCells } from "@/topo/queries";
import { TOPO_KINDS, type TopoKind } from "@/topo/ref";
import { selectedIds, useTopoSelection } from "@/topo/selectionStore";
import { currentScope } from "@/utils/systems/systems";
import { feedRunOf, postFeedback } from "@/services/partitionFeed";
import { feedbackBody } from "@/utils/partition/feedback";

import FeedBar from "./FeedBar";

import PartitionViewport from "./PartitionViewport";
import QueryPanel, { copySelectionReference } from "./QueryPanel";
import { CellsTab, FacesTab, GroupsTab, JournalTab, QualityTab, TABS, TechniqueLegend, type TabId } from "./PartitionTabs";

const KIND_LABELS: Record<TopoKind, string> = { solid: "Cell", face: "Face", edge: "Edge", vertex: "Vertex" };
const PROMPTS: Record<TopoKind, string> = {
  solid: "Select cells (Shift / Ctrl toggle, Alt pick through, Tab: next filter)",
  face: "Select faces -- internal faces: shrink, clip or Alt+click through (Alt+wheel steps)",
  edge: "Select edges to seed (Shift / Ctrl toggle)",
  vertex: "Select vertices",
};
const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40 disabled:hover:bg-transparent";
const on = "bg-cyan-800 border-cyan-500";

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

function Toolbar({ editable }: { editable: boolean }) {
  const filter = useTopoSelection((s) => s.filter);
  const items = useTopoSelection((s) => s.items);
  const index = usePartitionStore((s) => s.index);
  const view = usePartitionStore((s) => s.view);
  const shrink = usePartitionStore((s) => s.shrink);
  const explode = usePartitionStore((s) => s.explode);
  const colourBy = usePartitionStore((s) => s.colourBy);
  const panes = usePartitionStore((s) => s.panes);
  const labels = usePartitionStore((s) => s.labels);
  const labelsAll = usePartitionStore((s) => s.labelsAll);
  const linkSelection = usePartitionStore((s) => s.linkSelection);
  const planes = useSectionStore((s) => s.planes);
  const st = usePartitionStore.getState();
  if (!index) return null;
  const owner = index.model.owner;
  const all = index.model.cells.map((c) => c.id);
  const cells = selectedIds(items, owner, "solid");
  const faces = selectedIds(items, owner, "face");
  const target = [...new Set([...cells, ...faces.flatMap((f) => index.face(f)?.cells ?? [])])];
  const face = faces.length ? index.face(faces[faces.length - 1]) : undefined;
  const b = index.bounds;
  const centre: [number, number, number] = [(b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2];
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-2 py-1 border-b border-gray-700 text-xs" data-testid="partition-toolbar">
      <span className="flex items-center gap-1">
        Pick:
        {TOPO_KINDS.map((k) => (
          <button key={k} className={`${btn} ${filter === k ? on : ""}`} onClick={() => useTopoSelection.getState().setFilter(k)}>
            {KIND_LABELS[k]}
          </button>
        ))}
      </span>
      <span className="flex items-center gap-1">
        Show:
        <button className={btn} disabled={!target.length} onClick={() => st.setView(isolateCells(all, target))} title="Isolate the selected cells">Iso</button>
        <button className={btn} disabled={!target.length} onClick={() => st.setView(hideCells(view, target))}>Hide</button>
        <button className={btn} disabled={!target.length} onClick={() => st.setView(ghostOthers(all, view, target))} title="Ghost every other cell">Ghost</button>
        <button className={btn} disabled={!target.length} onClick={() => st.setView(isolateCells(all, [...target, ...neighbourCells(index.model, target)]))} title="The selection and its neighbours">Nbrs</button>
        <button className={btn} onClick={() => st.setView(EMPTY_VIEW)}>All</button>
      </span>
      <label className="flex items-center gap-1" title="Shrink each cell towards its centre: interfaces open into two faces">
        Shrink
        <input type="range" min={0} max={0.9} step={0.01} value={shrink} onChange={(e) => st.setShrink(Number(e.target.value))} data-testid="shrink" />
      </label>
      <label className="flex items-center gap-1" title="Move cells away from the assembly centre">
        Explode
        <input type="range" min={0} max={2} step={0.01} value={explode} onChange={(e) => st.setExplode(Number(e.target.value))} data-testid="explode" />
      </label>
      <span className="flex items-center gap-1">
        Clip:
        <button className={btn} onClick={() => addClipPlane(centre, [0, 0, -1], "Z")} title="A plane through the model centre">+Plane</button>
        <button className={btn} disabled={!face?.normal} onClick={() => face?.normal && snapClipToFace(face.point, face.normal)} title="Move the plane onto the selected planar face">Snap</button>
        <button className={btn} disabled={!planes.length} onClick={() => flipActiveClip()}>Flip</button>
        <button className={btn} disabled={!planes.length} onClick={() => clearClips()}>Clear</button>
      </span>
      <label className="flex items-center gap-1">
        Colour:
        <select className="bg-gray-800 border border-gray-600 rounded px-1" value={colourBy} onChange={(e) => st.setColourBy(e.target.value as ColourBy)}>
          <option value="technique">Technique</option>
          <option value="source">Plate</option>
          <option value="layers">Layers</option>
          <option value="sliver">Sliver</option>
          <option value="diff">Diff vs previous run</option>
        </select>
      </label>
      <span className="flex items-center gap-1">
        Ids:
        <button className={`${btn} ${labels ? on : ""}`} onClick={() => st.set({ labels: !labels })} title="Id labels for the selection">Sel</button>
        <button className={`${btn} ${labelsAll ? on : ""}`} disabled={!labels} onClick={() => st.set({ labelsAll: !labelsAll })} title="Also every edge and vertex of the shown cells">Edges+Vtx</button>
      </span>
      <span className="flex items-center gap-1">
        Panes:
        {(["input", "partition", "mesh"] as PaneId[]).map((p) => (
          <button key={p} className={`${btn} ${panes[p] ? on : ""}`} onClick={() => st.togglePane(p)}>
            {p === "input" ? "Input" : p === "partition" ? "Partition" : "Mesh"}
          </button>
        ))}
        <button className={`${btn} ${linkSelection ? on : ""}`} onClick={() => st.set({ linkSelection: !linkSelection })} title="Show the selection in every pane">Link sel.</button>
      </span>
      <span className="flex items-center gap-1 ml-auto">
        <button className={btn} disabled title="The partition engine is not in adapy yet (fem_partition)">Recompute</button>
        <button className={btn} disabled title="Meshing is not wired yet (fem_mesh)">Mesh</button>
        <SaveButton editable={editable} />
      </span>
    </div>
  );
}

function SaveButton({ editable }: { editable: boolean }) {
  const dirty = usePartitionStore((s) => s.dirty);
  const key = usePartitionStore((s) => s.key);
  const [note, setNote] = useState<string | null>(null);
  const save = async () => {
    const st = usePartitionStore.getState();
    const me = useMeStore.getState();
    const text = st.serialise({ sub: me.sub, email: me.email });
    if (!text || !key) return;
    try {
      const run = feedRunOf(key);
      if (run && st.index && st.doc) {
        // A feed run: the save goes back to the algorithm as journal/<run_id>/<seq>.json.
        const body = feedbackBody(st.doc.name, st.index, st.doc.journal, st.notes.values(), useTopoSelection.getState().items);
        const out = await postFeedback(run, body);
        st.markSaved(st.doc);
        setNote(`sent ${out.path}`);
        return;
      }
      if (key.includes("/")) {
        await filesApi.putBlob(currentScope() as ScopeUrl, key, new Blob([text], { type: "application/json" }));
        setNote("saved");
      } else {
        // Opened from disk: hand the file back.
        const a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob([text], { type: "application/json" }));
        a.download = key;
        a.click();
        URL.revokeObjectURL(a.href);
        setNote("downloaded");
      }
      const { parsePartitionFile } = await import("@/assets/partitions");
      st.markSaved(parsePartitionFile(text, st.doc?.name));
    } catch (e) {
      setNote(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <>
      <button className={btn} disabled={!editable || !dirty} onClick={() => void save()} title={editable ? "Save the partition document" : "Read only"}>
        {feedRunOf(key) ? "Send feedback" : "Save"}
        {dirty ? " •" : ""}
      </button>
      {note ? <span className="text-gray-400">{note}</span> : null}
    </>
  );
}

function StatusLine() {
  const index = usePartitionStore((s) => s.index);
  const filter = useTopoSelection((s) => s.filter);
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
  return (
    <div className="flex flex-col gap-0.5 px-2 py-1 border-t border-gray-700 text-xs" data-testid="partition-status">
      <div className="text-cyan-200">{PROMPTS[filter]}</div>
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
  const index = usePartitionStore((s) => s.index);
  const doc = usePartitionStore((s) => s.doc);
  const isAdmin = useIsAdmin();
  const sub = useMeStore((s) => s.sub);
  const email = useMeStore((s) => s.email);
  const key = usePartitionStore((s) => s.key);
  // A feed run (dev only, the local viewer) is always open for feedback.
  const editable = mayEdit(doc, { sub, email }, isAdmin) || feedRunOf(key) !== null;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA")) return;
      if (!usePartitionStore.getState().index) return;
      if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "c") {
        e.preventDefault();
        void copySelectionReference();
      } else if (e.key === "Tab" && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        useTopoSelection.getState().cycleFilter(e.shiftKey);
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

  return (
    <div className="flex flex-col h-full min-h-0 text-white bg-gray-900" data-testid="partition-panel">
      <div className="flex items-center gap-3 px-2 py-1 border-b border-gray-700">
        <span className="text-sm font-semibold">Partition{doc ? `: ${doc.name}` : ""}</span>
        {doc && !editable ? <span className="text-xs text-amber-300">read only</span> : null}
        <OpenBar />
      </div>
      <FeedBar />
      <Toolbar editable={editable} />
      <div className="flex flex-1 min-h-0">
        <div className="w-[26rem] shrink-0 flex flex-col min-h-0 border-r border-gray-700">
          <div className="flex border-b border-gray-700 text-xs">
            {TABS.map((t) => (
              <button key={t.id} className={`px-3 py-1 ${tab === t.id ? "bg-gray-700 text-white" : "text-gray-400 hover:text-white"}`} onClick={() => setTab(t.id)}>
                {t.label}
              </button>
            ))}
          </div>
          <div className="flex-1 min-h-0 overflow-y-auto">
            {index ? (
              tab === "journal" ? <JournalTab editable={editable} /> : tab === "cells" ? <CellsTab /> : tab === "faces" ? <FacesTab /> : tab === "groups" ? <GroupsTab /> : <QualityTab />
            ) : (
              <div className="p-2 text-xs text-gray-400">Open a partition: its .partition.json and cells (or topology) GLB.</div>
            )}
          </div>
        </div>
        <div className="flex-1 min-w-0 flex flex-col min-h-0">
          <div className="flex-1 min-h-0">
            <PartitionViewport />
          </div>
          <div className="px-2 py-1 border-t border-gray-700">
            <TechniqueLegend />
          </div>
        </div>
        <div className="w-80 shrink-0 border-l border-gray-700 overflow-y-auto">
          <QueryPanel />
        </div>
      </div>
      <StatusLine />
    </div>
  );
}
