// The feedback a save sends back for a feed run (`journal/<run_id>/<seq>.json`): the journal's
// operations (without the auto partition), the notes on entities -- each with its id, its
// LOCATOR (which survives a rebuild) and the text -- and the copy-reference text of the noted and
// selected entities. Nothing beyond what the partition asset holds.

import type { FeedFeedback } from "@/services/partitionFeed";
import { locatorOf, type TopoIndex } from "@/topo/model";
import { refKey, type TopoRef } from "@/topo/ref";

import type { JournalFeature } from "./journal";
import { copyReference, entityId } from "./reference";

export function feedbackBody(
  asset: string,
  index: TopoIndex,
  journal: readonly JournalFeature[],
  notes: Iterable<{ ref: TopoRef; text: string }>,
  selection: readonly TopoRef[],
): FeedFeedback {
  const owner = index.model.owner;
  const noteList = [...notes].filter((n) => n.ref.owner === owner && n.text.trim());
  const seen = new Set<string>();
  const refs: TopoRef[] = [];
  for (const r of [...noteList.map((n) => n.ref), ...selection.filter((r) => r.owner === owner)]) {
    const k = refKey(r);
    if (seen.has(k)) continue;
    seen.add(k);
    refs.push(r);
  }
  return {
    build: index.model.build,
    journal: journal.filter((f) => f.op !== "auto_partition").map(({ id, op, enabled, targets, params }) => ({ id, op, enabled, targets, params })),
    notes: noteList.map((n) => ({ entity: entityId(n.ref), kind: n.ref.kind, id: n.ref.id, locator: locatorOf(index, n.ref), text: n.text.trim() })),
    reference: refs.length ? copyReference(asset, index, refs) : "",
  };
}
