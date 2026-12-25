// The partition mode's toolbar, one compact row over the panes: pick filter, show, clip, colour,
// ids and Save / Send feedback; the rest (neighbours, snap / flip / clear, all ids, which panes,
// recompute, mesh) in a "More" menu. Everything stays reachable.

import React, { useEffect, useMemo, useRef, useState } from "react";

import { filesApi } from "@/services/api/files";
import type { ScopeUrl } from "@/services/api/client";
import { feedRunOf, postFeedback } from "@/services/partitionFeed";
import { useMeStore } from "@/state/meStore";
import { usePartitionStore, type ColourBy, type PaneId } from "@/state/partition/partitionStore";
import { useVerifyStore } from "@/state/partition/verifyStore";
import { traceGroups } from "@/utils/partition/algorithmTrace";
import { ALGO_PREFIX } from "@/utils/partition/traceView";
import { openChanges } from "./traceContext";
import { usePlaneCutStore } from "@/state/partition/planeCutStore";
import { useSectionStore } from "@/state/sectionStore";
import { addClipPlane, clearClips, flipActiveClip, snapClipToFace } from "@/topo/clipTool";
import { ghostOthers, hideCells, isolateCells } from "@/topo/displayGroups";
import { neighbourCells } from "@/topo/queries";
import { TOPO_KINDS, type TopoKind } from "@/topo/ref";
import { selectedIds, useTopoSelection } from "@/topo/selectionStore";
import { feedbackBody } from "@/utils/partition/feedback";
import { pendingEdits } from "@/utils/partition/partitionEdits";
import { SHOW_LABELS, type ShowLayers } from "@/utils/partition/showLayers";
import { ignoreAction } from "@/utils/partition/excludes";
import { toggleIgnoreSelected, useIgnoreTargets } from "./ignoreActions";
import { toggleSide, useSideHidden } from "./sidePanel";
import { currentScope } from "@/utils/systems/systems";
import { OverflowRow, type OverflowItem } from "@/layout/OverflowRow";
import {useMenuEscape} from "@/components/common/menuEscape";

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

/** Pick filter buttons: B-rep Cell / Face / Edge / Vertex plus Mesh Element mode. */
export function PickFilterButtons({
  filter,
  pickElement,
  hasMeshVol,
  onFilter,
  onPickElement,
}: {
  filter: TopoKind;
  pickElement: boolean;
  hasMeshVol: boolean;
  onFilter: (k: TopoKind) => void;
  onPickElement: () => void;
}) {
  return (
    <span className="flex items-center gap-0.5">
      {TOPO_KINDS.map((k) => (
        <button
          key={k}
          className={`${btn} ${!pickElement && filter === k ? on : ""}`}
          aria-pressed={!pickElement && filter === k}
          onClick={() => onFilter(k)}
          title={`Pick ${KIND_LABELS[k].toLowerCase()}s (Tab cycles)`}
        >
          {KIND_LABELS[k]}
        </button>
      ))}
      <button
        className={`${btn} ${pickElement ? on : ""}`}
        disabled={!hasMeshVol}
        aria-pressed={pickElement}
        data-testid="pick-element-mode"
        onClick={onPickElement}
        title={hasMeshVol ? "Pick individual mesh elements in the Mesh pane (Tab cycles)" : "No volume mesh loaded (mesh.vol.bin)"}
      >
        Element
      </button>
    </span>
  );
}

/** The pane windows' toggles: primary controls, always on the toolbar. */
const PANE_LABELS: Record<PaneId, string> = { input: "Input", adjusted: "Adjusted", partition: "Partition", mesh: "Mesh", verify: "Verify" };
export function PaneToggles({ panes, onToggle }: { panes: Readonly<Record<PaneId, boolean>>; onToggle: (p: PaneId) => void }) {
  return (
    <span className="flex items-center gap-0.5" title="The pane windows (also in Window > Partition panes)">
      {(["input", "adjusted", "partition", "mesh", "verify"] as PaneId[]).map((p) => (
        <button key={p} className={`${btn} ${panes[p] ? on : ""}`} onClick={() => onToggle(p)} aria-pressed={panes[p]} data-testid={`pane-toggle-${p}`}>
          {PANE_LABELS[p]}
        </button>
      ))}
    </span>
  );
}

/** Prominent Verify action button: activates the Verify final viewport pane and runs the volume diff. */
export function VerifyButton({
  hasMesh,
  active,
  running,
  onVerify,
}: {
  hasMesh: boolean;
  active: boolean;
  running: boolean;
  onVerify: () => void;
}) {
  return (
    <button
      className={`${btn} ${active ? on : "border-cyan-600 text-cyan-200"}`}
      disabled={!hasMesh || running}
      aria-pressed={active}
      onClick={onVerify}
      data-testid="verify-mesh"
      title={
        hasMesh
          ? "Verify final meshed model against original input solids (volume diff & surface deviation)"
          : "No meshed model (mesh.vol.bin or mesh.glb) available to verify"
      }
    >
      {running ? "Verifying…" : "Verify"}
    </button>
  );
}

/** 3D geometry opacity toggle + inline level slider so internal cell partition edges stay readable. */
export function OpacityControl({
  translucent,
  opacity,
  onToggle,
  onOpacity,
}: {
  translucent: boolean;
  opacity: number;
  onToggle: () => void;
  onOpacity: (value: number) => void;
}) {
  const pct = Math.round(opacity * 100);
  return (
    <span className="flex items-center gap-1" data-keep-open>
      <button
        className={`${btn} ${translucent ? on : ""}`}
        aria-pressed={translucent}
        onClick={onToggle}
        title="Toggle translucent 3D geometry to inspect internal cell-partition edges"
        data-testid="opacity-toggle"
      >
        Opacity
      </button>
      <input
        type="range"
        min={0.05}
        max={1}
        step={0.05}
        value={opacity}
        onChange={(e) => onOpacity(Number(e.target.value))}
        className="w-16 accent-cyan-400 cursor-pointer"
        aria-label="3D geometry opacity"
        title={`3D geometry opacity (${pct}%)`}
        data-testid="opacity-slider"
      />
      <span className="text-gray-300 tabular-nums w-7 text-right" data-testid="opacity-value">
        {translucent ? `${pct}%` : "100%"}
      </span>
    </span>
  );
}

/** One action of the Tools menu. */
interface ToolAction {
  readonly label: string;
  readonly disabled?: boolean;
  readonly title?: string;
  readonly run?: () => void;
  readonly separator?: boolean;
}

/** The less used tools: a menu in the row (drawn fixed, so the row's clip does not cut it), plain
 *  buttons in the More panel. */
export function ToolsMenu({ actions, place }: { actions: readonly ToolAction[]; place: "row" | "panel" }) {
  const [at, setAt] = useState<{ left: number; top: number } | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  useMenuEscape(at !== null, () => setAt(null), button);
  useEffect(() => {
    if (!at) return;
    const close = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) setAt(null);
    };
    window.addEventListener("pointerdown", close, { capture: true });
    return () => {
      window.removeEventListener("pointerdown", close, { capture: true });
    };
  }, [at]);
  const list = (onDone: () => void) =>
    actions.map((a, i) =>
      a.separator ? (
        <div key={i} className="border-t border-gray-700 my-1" />
      ) : (
        <button
          key={i}
          className={item}
          disabled={a.disabled}
          title={a.title}
          onClick={() => {
            a.run?.();
            onDone();
          }}
        >
          {a.label}
        </button>
      ),
    );
  if (place === "panel") return <div className="flex flex-col min-w-[14rem]" role="group" aria-label="Tools">{list(() => undefined)}</div>;
  return (
    <div ref={ref}>
      <button
        ref={button}
        className={btn}
        aria-haspopup="menu"
        aria-expanded={!!at}
        data-testid="toolbar-tools"
        onClick={(e) => {
          const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
          setAt(at ? null : { left: Math.max(4, r.right - 224), top: r.bottom + 4 });
        }}
      >
        Tools ▾
      </button>
      {at ? (
        <div className="fixed z-50 w-56 rounded border border-gray-600 bg-gray-800 py-1 shadow-lg" style={at} role="menu" data-testid="toolbar-tools-menu">
          {list(() => setAt(null))}
        </div>
      ) : null}
    </div>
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
  const translucent = usePartitionStore((s) => s.translucent);
  const opacity = usePartitionStore((s) => s.opacity);
  const show = usePartitionStore((s) => s.show);
  const selectIgnored = usePartitionStore((s) => s.selectIgnored);
  const inputSelection = usePartitionStore((s) => s.inputSelection);
  const excludes = usePartitionStore((s) => s.excludes);
  const pickElement = usePartitionStore((s) => s.pickElement);
  const hasMeshVol = usePartitionStore((s) => !!s.meshVol);
  const hasAnyMesh = usePartitionStore((s) => !!s.meshVol || !!s.meshGlb);
  const verifyStatus = useVerifyStore((s) => s.status);
  const planes = useSectionStore((s) => s.planes);
  // The display modes of the run's modelling changes: one per algorithm, then the user's edits.
  const feedReport = usePartitionStore((s) => s.feed?.report);
  const docJournal = usePartitionStore((s) => s.doc?.journal);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const groups = useMemo(() => traceGroups(openChanges()), [feedReport, docJournal]);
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
  const tools: ToolAction[] = [
    { label: "Isolate with neighbours", disabled: !target.length, run: () => st.setView(isolateCells(all, [...target, ...neighbourCells(index.model, target)])) },
    { label: "Snap clip plane to face", disabled: !face?.normal, run: () => face?.normal && snapClipToFace(face.point, face.normal) },
    { label: "Flip clip plane", disabled: !planes.length, run: () => flipActiveClip() },
    { label: "Clear clip planes", disabled: !planes.length, run: () => clearClips() },
    { label: `${labelsAll ? "✓ " : ""}Ids of all edges and vertices`, disabled: !labels, run: () => st.set({ labelsAll: !labelsAll }) },
    { label: "", separator: true },
    { label: "Recompute", disabled: true, title: "The partition engine is not in adapy yet (fem_partition)" },
    { label: "Mesh", disabled: true, title: "Meshing is not wired yet (fem_mesh)" },
  ];
  // Higher priority stays in the row longer; the rest folds into "More", lowest first.
  const row: OverflowItem[] = [
    { id: "side", priority: 100, render: () => <SideToggle /> },
    {
      id: "pick",
      priority: 95,
      render: () => (
        <PickFilterButtons
          filter={filter}
          pickElement={pickElement}
          hasMeshVol={hasMeshVol}
          onFilter={(k) => {
            st.setPickElement(false);
            useTopoSelection.getState().setFilter(k);
          }}
          onPickElement={() => st.setPickElement(true)}
        />
      ),
    },
    {
      id: "show",
      priority: 60,
      render: () => (
        <span className="flex items-center gap-0.5">
          <button className={btn} disabled={!target.length} onClick={() => st.setView(isolateCells(all, target))} title="Isolate the selected cells">Iso</button>
          <button className={btn} disabled={!target.length} onClick={() => st.setView(hideCells(view, target))} title="Hide the selected cells">Hide</button>
          <button className={btn} disabled={!target.length} onClick={() => st.setView(ghostOthers(all, view, target))} title="Ghost every other cell">Ghost</button>
          <button className={btn} onClick={() => void binding().then((m) => m.paneVisibility.showAll())} title="Show everything hidden, in every pane (Shift+U)">All</button>
          <button className={btn} disabled={!target.length && !inputSelection.length} onClick={() => void binding().then((m) => m.paneVisibility.hideSelection())} title="Hide the selection in every pane (Shift+H)">Hide sel.</button>
        </span>
      ),
    },
    { id: "clip", priority: 35, render: () => <button className={btn} onClick={() => addClipPlane(centre, [0, 0, -1], "Z")} title="Add a clip plane through the model centre">+Clip</button> },
    {
      id: "opacity",
      priority: 75,
      render: () => (
        <OpacityControl
          translucent={translucent}
          opacity={opacity}
          onToggle={() => st.set({ translucent: !translucent })}
          onOpacity={(value) => st.set({ translucent: value < 0.995, opacity: value })}
        />
      ),
    },
    {
      id: "colour",
      priority: 70,
      render: () => (
        <select className="bg-gray-800 border border-gray-600 rounded px-1" value={colourBy} onChange={(e) => st.setColourBy(e.target.value as ColourBy)} title="Display mode: colour cells by, or list and highlight contacts, crevices or one algorithm's changes" data-testid="colour-by">
          <option value="technique">Technique</option>
          <option value="check">Cell check</option>
          <option value="source">Plate</option>
          <option value="layers">Layers</option>
          <option value="sliver">Sliver</option>
          <option value="diff">Diff vs previous run</option>
          <optgroup label="Checks">
            <option value="contacts">Contacts</option>
            <option value="crevices">Crevices</option>
          </optgroup>
          {groups.length ? (
            <optgroup label="Changes by algorithm">
              {groups.map((g) => (
                <option key={g.id} value={`${ALGO_PREFIX}${g.id}`} data-testid={`algo-${g.id}`}>
                  {g.label} ({g.count})
                </option>
              ))}
            </optgroup>
          ) : null}
        </select>
      ),
    },
    {
      id: "check",
      priority: 90,
      render: () => (
        <button className={btn} onClick={() => st.checkCells()} title="Check every cell's mesh technique (structured / sweep / free / no hex) and colour by it" data-testid="check-cells">
          Check cells
        </button>
      ),
    },
    {
      id: "verify",
      priority: 89,
      render: () => (
        <VerifyButton
          hasMesh={hasAnyMesh}
          active={panes.verify && verifyStatus === "ready"}
          running={verifyStatus === "running"}
          onVerify={() => void useVerifyStore.getState().runVerify({ openPane: true })}
        />
      ),
    },
    {
      id: "cut",
      priority: 92,
      render: () => (
        <button className={btn} onClick={() => usePlaneCutStore.getState().start(target)} title="Partition cell: cut the selected cells with a plane (point & normal, 3 points, normal to edge)" data-testid="plane-cut">
          Cut by plane
        </button>
      ),
    },
    { id: "pending", priority: 90, render: () => <PendingEdits /> },
    { id: "panes", priority: 50, render: () => <PaneToggles panes={panes} onToggle={(p) => st.togglePane(p)} /> },
    {
      id: "show-layers",
      priority: 40,
      render: () => (
        <span className="flex items-center gap-0.5" role="group" aria-label="Show" data-testid="show-group" data-keep-open>
          <span className="text-gray-400 mr-0.5">Show</span>
          {(Object.keys(SHOW_LABELS) as (keyof ShowLayers)[]).map((k) => {
            // (the check colours are the colouring itself: on while Colour by is Cell check)
            const v = k === "checkColours" ? colourBy === "check" : show[k];
            return (
              <button key={k} className={`${btn} ${v ? on : ""}`} aria-pressed={v} onClick={() => st.setShow({ [k]: !v })} data-testid={`show-${k}`} title={`${SHOW_LABELS[k]}: ${v ? "shown" : "hidden"}`}>
                {SHOW_LABELS[k]}
              </button>
            );
          })}
        </span>
      ),
    },
    { id: "ignore", priority: 45, render: () => <IgnoreButton /> },
    ...(excludes !== null
      ? [
          {
            id: "select-ignored",
            priority: 30,
            render: () => (
              <button className={`${btn} ${selectIgnored ? on : ""}`} onClick={() => st.set({ selectIgnored: !selectIgnored })} title="Let ignored input bodies be picked (to un-ignore them)" data-testid="select-ignored" data-keep-open>
                Select ignored
              </button>
            ),
          },
        ]
      : []),
    { id: "save", priority: 85, render: () => <span className="flex items-center gap-1" data-keep-open><SaveButton editable={editable} /></span> },
    { id: "tools", priority: 20, render: (place) => <ToolsMenu actions={tools} place={place} /> },
  ];
  return (
    <OverflowRow
      items={row}
      className="px-2 py-0.5 text-[11px] text-white bg-gray-900/95 border-b border-gray-700"
      buttonClassName={btn}
      testId="partition-toolbar"
    />
  );
}