// The partition mode's toolbar, one compact row over the panes: pick filter, show, clip, colour,
// ids and Save / Send feedback; the rest (neighbours, snap / flip / clear, all ids, which panes,
// recompute, mesh) in a "More" menu. Everything stays reachable.

import React, { useEffect, useRef, useState } from "react";

import { filesApi } from "@/services/api/files";
import type { ScopeUrl } from "@/services/api/client";
import { feedRunOf, postFeedback } from "@/services/partitionFeed";
import { useMeStore } from "@/state/meStore";
import { usePartitionStore, type ColourBy, type PaneId } from "@/state/partition/partitionStore";
import { useSectionStore } from "@/state/sectionStore";
import { addClipPlane, clearClips, flipActiveClip, snapClipToFace } from "@/topo/clipTool";
import { ghostOthers, hideCells, isolateCells } from "@/topo/displayGroups";
import { neighbourCells } from "@/topo/queries";
import { TOPO_KINDS, type TopoKind } from "@/topo/ref";
import { selectedIds, useTopoSelection } from "@/topo/selectionStore";
import { feedbackBody } from "@/utils/partition/feedback";
import { pendingEdits } from "@/utils/partition/partitionEdits";
import { ignoreAction } from "@/utils/partition/excludes";
import { toggleIgnoreSelected, useIgnoreTargets } from "./ignoreActions";
import { toggleSide, useSideHidden } from "./sidePanel";
import { currentScope } from "@/utils/systems/systems";

// The Studio binding (renderer code) is loaded on use: this toolbar stays light.
const binding = () => import("./studioBinding");

const KIND_LABELS: Record<TopoKind, string> = { solid: "Cell", face: "Face", edge: "Edge", vertex: "Vertex" };
const btn = "px-1.5 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40 disabled:hover:bg-transparent";
const on = "bg-cyan-800 border-cyan-500";
const item = "block w-full text-left px-3 py-1 hover:bg-gray-700 disabled:opacity-40";

export function SaveButton({ editable }: { editable: boolean }) {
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
        const body = feedbackBody(st.doc.name, st.index, st.doc.journal, st.notes.values(), useTopoSelection.getState().items, st.inputTopo);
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
      {note ? <span className="text-gray-400 truncate max-w-[12rem]" title={note}>{note}</span> : null}
    </>
  );
}

/** Ignore / Un-ignore the selected bodies: on the toolbar whenever something names a body (greyed,
 *  with why, when no feed's excludes.json is open). Also the I key and the right-click menu. */
/** Hide / show the partition panel ("\"): the panes take its width. */
export function SideToggle() {
  const hidden = useSideHidden();
  return (
    <button className={`${btn} ${hidden ? on : ""}`} onClick={() => toggleSide()} title={`${hidden ? "Show" : "Hide"} the partition panel (\\)`} aria-pressed={hidden} data-testid="side-toggle">
      {hidden ? "▸ Panel" : "◂ Panel"}
    </button>
  );
}

/** The edits made over the published run (a draft until the engine runs again): "N pending edits",
 *  Revert all, and the last edit's note (a refused removal says why). */
export function PendingEdits() {
  const journal = usePartitionStore((s) => s.doc?.journal);
  const published = usePartitionStore((s) => s.publishedJournal);
  const note = usePartitionStore((s) => s.editNote);
  const n = pendingEdits(journal ?? [], published);
  return (
    <span className="flex items-center gap-1">
      {n ? (
        <>
          <span className="rounded bg-amber-900/70 border border-amber-500 px-1.5 text-amber-100" data-testid="pending-edits" title="Edits over the published run: a draft until they are sent and the partition engine runs again">
            {n} pending edit{n === 1 ? "" : "s"}
          </span>
          <button className={btn} onClick={() => usePartitionStore.getState().revertEdits()} title="Drop every pending edit (Ctrl+Z brings them back)" data-testid="revert-edits">
            Revert all
          </button>
        </>
      ) : null}
      {note ? (
        <span className="text-gray-300 truncate max-w-[18rem]" title={note} data-testid="edit-note">
          {note}
        </span>
      ) : null}
    </span>
  );
}

export function IgnoreButton() {
  const bodies = useIgnoreTargets();
  const excludes = usePartitionStore((s) => s.excludes);
  if (!bodies.length) return null;
  const act = ignoreAction(bodies, excludes);
  return (
    <button className={`${btn} border-amber-600 text-amber-200`} disabled={!!act.disabled} title={act.disabled ?? `${act.label} (I, or right-click)`} onClick={() => void toggleIgnoreSelected()} data-testid="toolbar-ignore">
      {act.label}
    </button>
  );
}

/** The three pane windows' toggles: primary controls, always on the toolbar. */
export function PaneToggles({ panes, onToggle }: { panes: Readonly<Record<PaneId, boolean>>; onToggle: (p: PaneId) => void }) {
  return (
    <span className="flex items-center gap-0.5" title="The pane windows (also in Window > Partition panes)">
      {(["input", "partition", "mesh"] as PaneId[]).map((p) => (
        <button key={p} className={`${btn} ${panes[p] ? on : ""}`} onClick={() => onToggle(p)} aria-pressed={panes[p]} data-testid={`pane-toggle-${p}`}>
          {p === "input" ? "Input" : p === "partition" ? "Partition" : "Mesh"}
        </button>
      ))}
    </span>
  );
}

export default function PartitionToolbar({ editable }: { editable: boolean }) {
  const filter = useTopoSelection((s) => s.filter);
  const items = useTopoSelection((s) => s.items);
  const index = usePartitionStore((s) => s.index);
  const view = usePartitionStore((s) => s.view);
  const colourBy = usePartitionStore((s) => s.colourBy);
  const panes = usePartitionStore((s) => s.panes);
  const labels = usePartitionStore((s) => s.labels);
  const labelsAll = usePartitionStore((s) => s.labelsAll);
  const selectIgnored = usePartitionStore((s) => s.selectIgnored);
  const inputSelection = usePartitionStore((s) => s.inputSelection);
  const excludes = usePartitionStore((s) => s.excludes);
  const planes = useSectionStore((s) => s.planes);
  const [menu, setMenu] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!menu) return;
    const close = (e: PointerEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setMenu(false);
    };
    window.addEventListener("pointerdown", close);
    return () => window.removeEventListener("pointerdown", close);
  }, [menu]);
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
    <div className="flex items-center gap-x-2 px-2 py-0.5 text-[11px] text-white bg-gray-900/95 border-b border-gray-700 whitespace-nowrap overflow-x-auto" data-testid="partition-toolbar">
      <SideToggle />
      <span className="flex items-center gap-0.5">
        {TOPO_KINDS.map((k) => (
          <button key={k} className={`${btn} ${filter === k ? on : ""}`} onClick={() => useTopoSelection.getState().setFilter(k)} title={`Pick ${KIND_LABELS[k].toLowerCase()}s (Tab cycles)`}>
            {KIND_LABELS[k]}
          </button>
        ))}
      </span>
      <span className="flex items-center gap-0.5">
        <button className={btn} disabled={!target.length} onClick={() => st.setView(isolateCells(all, target))} title="Isolate the selected cells">Iso</button>
        <button className={btn} disabled={!target.length} onClick={() => st.setView(hideCells(view, target))} title="Hide the selected cells">Hide</button>
        <button className={btn} disabled={!target.length} onClick={() => st.setView(ghostOthers(all, view, target))} title="Ghost every other cell">Ghost</button>
        <button className={btn} onClick={() => void binding().then((m) => m.paneVisibility.showAll())} title="Show everything hidden, in every pane (Shift+U)">All</button>
        <button className={btn} disabled={!target.length && !inputSelection.length} onClick={() => void binding().then((m) => m.paneVisibility.hideSelection())} title="Hide the selection in every pane (Shift+H)">Hide sel.</button>
      </span>
      <button className={btn} onClick={() => addClipPlane(centre, [0, 0, -1], "Z")} title="Add a clip plane through the model centre">+Clip</button>
      <select className="bg-gray-800 border border-gray-600 rounded px-1" value={colourBy} onChange={(e) => st.setColourBy(e.target.value as ColourBy)} title="Colour cells by">
        <option value="technique">Technique</option>
        <option value="check">Cell check</option>
        <option value="source">Plate</option>
        <option value="layers">Layers</option>
        <option value="sliver">Sliver</option>
        <option value="diff">Diff vs previous run</option>
      </select>
      <button className={btn} onClick={() => st.checkCells()} title="Check every cell's mesh technique (structured / sweep / free / no hex) and colour by it" data-testid="check-cells">
        Check cells
      </button>
      <PendingEdits />
      <PaneToggles panes={panes} onToggle={(p) => st.togglePane(p)} />
      <button className={`${btn} ${labels ? on : ""}`} onClick={() => st.set({ labels: !labels })} title="Id labels for the selection">Ids</button>
      <IgnoreButton />
      {excludes !== null ? (
        <button className={`${btn} ${selectIgnored ? on : ""}`} onClick={() => st.set({ selectIgnored: !selectIgnored })} title="Let ignored input bodies be picked (to un-ignore them)" data-testid="select-ignored">
          Select ignored
        </button>
      ) : null}
      <span className="ml-auto flex items-center gap-1">
        <SaveButton editable={editable} />
        <div className="relative" ref={menuRef}>
          <button className={btn} onClick={() => setMenu((m) => !m)} aria-haspopup="menu" aria-expanded={menu} data-testid="toolbar-more">
            More ▾
          </button>
          {menu ? (
            <div className="absolute right-0 top-full mt-1 z-30 min-w-[14rem] rounded border border-gray-600 bg-gray-800 py-1 shadow-lg" role="menu">
              <button className={item} disabled={!target.length} onClick={() => st.setView(isolateCells(all, [...target, ...neighbourCells(index.model, target)]))}>Isolate with neighbours</button>
              <button className={item} disabled={!face?.normal} onClick={() => face?.normal && snapClipToFace(face.point, face.normal)}>Snap clip plane to face</button>
              <button className={item} disabled={!planes.length} onClick={() => flipActiveClip()}>Flip clip plane</button>
              <button className={item} disabled={!planes.length} onClick={() => clearClips()}>Clear clip planes</button>
              <button className={item} disabled={!labels} onClick={() => st.set({ labelsAll: !labelsAll })}>{labelsAll ? "✓ " : ""}Ids of all edges and vertices</button>
              <div className="border-t border-gray-700 my-1" />
              <button className={item} disabled title="The partition engine is not in adapy yet (fem_partition)">Recompute</button>
              <button className={item} disabled title="Meshing is not wired yet (fem_mesh)">Mesh</button>
            </div>
          ) : null}
        </div>
      </span>
    </div>
  );
}
