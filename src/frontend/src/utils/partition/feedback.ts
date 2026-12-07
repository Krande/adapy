// The feedback a save sends back for a feed run (`journal/<run_id>/<seq>.json`): the journal's
// operations (without the auto partition), the notes on entities -- each with its id, its
// LOCATOR (which survives a rebuild) and the text -- and the copy-reference text of the noted and
// selected entities. Nothing beyond what the partition asset holds.
//
// Input geometry (the input pane, `input_topo.glb`) is named by its STABLE ids `<body>:F<k>` /
// `:E<k>` / `:V<k>` (`inputTopo.ts`): in notes, in the reference text, and in a journal op's
// `params.input_refs`. The face ops (`make_coplanar`, `extend_face`) are built here too.

import type { FeedFeedback } from "@/services/partitionFeed";
import { locatorOf, type TopoIndex } from "@/topo/model";
import { sourcesOf } from "@/topo/queries";
import { refKey, type TopoRef } from "@/topo/ref";

import { facePlane } from "./faceOps";
import { inputEntityId, inputReferenceLine, type InputTopo } from "./inputTopo";
import type { JournalFeature } from "./journal";
import { copyReference, entityId } from "./reference";

export function feedbackBody(
  asset: string,
  index: TopoIndex,
  journal: readonly JournalFeature[],
  notes: Iterable<{ ref: TopoRef; text: string }>,
  selection: readonly TopoRef[],
  input?: InputTopo | null,
): FeedFeedback {
  const owner = index.model.owner;
  const all = [...notes].filter((n) => n.text.trim());
  const noteList = all.filter((n) => n.ref.owner === owner);
  const inputNotes = input ? all.filter((n) => n.ref.owner === input.owner) : [];
  const seen = new Set<string>();
  const refs: TopoRef[] = [];
  const inputRefs: TopoRef[] = [];
  for (const r of [...all.map((n) => n.ref), ...selection]) {
    const k = refKey(r);
    if (seen.has(k)) continue;
    seen.add(k);
    if (r.owner === owner) refs.push(r);
    else if (input && r.owner === input.owner) inputRefs.push(r);
  }
  const reference = [refs.length ? copyReference(asset, index, refs) : "", ...inputRefs.map((r) => inputReferenceLine(input!, r))].filter(Boolean).join("\n");
  return {
    build: index.model.build,
    journal: journal.filter((f) => f.op !== "auto_partition").map(({ id, op, enabled, targets, params }) => ({ id, op, enabled, targets, params })),
    notes: [
      ...noteList.map((n) => ({ entity: entityId(n.ref), kind: n.ref.kind, id: n.ref.id, locator: locatorOf(index, n.ref), text: n.text.trim() })),
      ...inputNotes.map((n) => ({ entity: inputEntityId(input!, n.ref), kind: n.ref.kind, id: n.ref.id, locator: locatorOf(input!.index, n.ref), text: n.text.trim() })),
    ],
    reference,
  };
}

/** A face of either pane: of the partition (`index`), or of the input when `input` owns `ref`. */
export interface PaneFace {
  readonly ref: TopoRef;
  readonly index: TopoIndex;
  readonly input?: InputTopo | null;
}

const isInput = (f: PaneFace) => !!f.input && f.ref.owner === f.input.owner;
/** The face's id as a journal names it: `F<n>` (partition) or the stable input id. */
export const faceName = (f: PaneFace) => (isInput(f) ? inputEntityId(f.input!, f.ref) : entityId(f.ref));
const pointOf = (f: PaneFace) => [...(f.index.face(Number(f.ref.id))?.point ?? [0, 0, 0])];
const inputIds = (faces: readonly PaneFace[]) => faces.filter(isInput).map(faceName);

/** `make_coplanar`: the `targets` onto `control`'s plane, filling and cutting. */
export function makeCoplanarFeature(run: string, control: PaneFace, targets: readonly PaneFace[]): Omit<JournalFeature, "id" | "enabled"> {
  const plane = facePlane(control.index, Number(control.ref.id));
  const refs = inputIds([control, ...targets]);
  return {
    op: "make_coplanar",
    targets: [],
    params: {
      control: { run, face: faceName(control), locator: pointOf(control), normal: plane ? [...plane.n] : null },
      targets: targets.map((t) => ({ run, face: faceName(t), locator: pointOf(t) })),
      mode: "fill_and_cut",
      ...(refs.length ? { input_refs: refs } : {}),
    },
  };
}

/** `extend_face`: `face`'s plane extended into `cells` (of the partition `index`). */
export function extendFaceFeature(
  run: string,
  face: PaneFace,
  cells: readonly number[],
  index: TopoIndex,
  opts: { fillGaps: boolean; mirrorAuto: boolean },
): Omit<JournalFeature, "id" | "enabled"> {
  const plane = facePlane(face.index, Number(face.ref.id));
  const refs = inputIds([face]);
  return {
    op: "extend_face",
    targets: [],
    params: {
      face: { run, face: faceName(face), locator: pointOf(face), normal: plane ? [...plane.n] : null },
      into: cells.map((c) => ({ run, cell: entityId({ kind: "solid", id: c }), locator: [...(index.cell(c)?.point ?? [0, 0, 0])] })),
      mode: opts.fillGaps ? "fill_and_partition" : "partition",
      ...(opts.mirrorAuto ? { mirror: "auto" } : {}),
      ...(refs.length ? { input_refs: refs } : {}),
    },
  };
}

/** `trim_by_plane`: the bodies of `cells` cut at `control`'s plane, `cells` (of the partition
 *  `index`, the remove side) dropped. */
export function trimFeature(run: string, control: PaneFace, cells: readonly number[], index: TopoIndex): Omit<JournalFeature, "id" | "enabled"> {
  const plane = facePlane(control.index, Number(control.ref.id));
  const refs = inputIds([control]);
  const bodies = [...new Set(cells.flatMap((c) => sourcesOf(index.cell(c)?.attrs ?? {})))].sort();
  return {
    op: "trim_by_plane",
    targets: [],
    params: {
      control: { run, face: faceName(control), locator: pointOf(control), normal: plane ? [...plane.n] : null },
      bodies,
      remove_side: { cells: cells.map((c) => ({ run, cell: entityId({ kind: "solid", id: c }), locator: [...(index.cell(c)?.point ?? [0, 0, 0])] })) },
      ...(refs.length ? { input_refs: refs } : {}),
    },
  };
}
