// Ignored input bodies (DEV feed only): mark the selected input bodies "Ignore" / "Un-ignore"
// (here, the I key, or the right-click menu over the panes), see each body's run state, and edit
// the feed's `excludes.json` -- entries with their reasons, those no input body matches included.
// Ignored bodies are drawn see-through in the input pane and are not picked unless "Select
// ignored" is on (`studioBinding.ts`).

import React, { useEffect, useState } from "react";

import { getExcludes, putExcludes } from "@/services/partitionFeed";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useMeStore } from "@/state/meStore";
import { applyChange, bodyRunState, entryKey, ignoreChange, isIgnored, unignoreChange, unmatchedEntries, type ExcludesChange } from "@/utils/partition/excludes";

import { inputBodyNames } from "./studioBinding";

const btn = "px-1.5 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";

/** Send a change; the store shows it at once and then the server's merged document. */
export async function changeExcludes(change: ExcludesChange): Promise<void> {
  const st = usePartitionStore.getState();
  if (!change.upsert.length && !change.remove.length) return;
  const me = useMeStore.getState();
  st.set({ excludes: applyChange(st.excludes ?? [], change, me.email ?? me.sub ?? "") });
  const doc = await putExcludes(change);
  usePartitionStore.getState().set({ excludes: doc.entries });
}

/** Ignore the selected input bodies, or un-ignore them when they all are. */
export async function toggleIgnoreSelected(reason = ""): Promise<void> {
  const { inputSelection, excludes } = usePartitionStore.getState();
  if (!inputSelection.length || excludes === null) return;
  const all = inputSelection.every((n) => isIgnored(excludes, n));
  await changeExcludes(all ? unignoreChange(excludes, inputSelection) : ignoreChange(excludes, inputSelection, reason));
}

export default function IgnorePanel() {
  const excludes = usePartitionStore((s) => s.excludes);
  const selection = usePartitionStore((s) => s.inputSelection);
  const feed = usePartitionStore((s) => s.feed);
  const [reason, setReason] = useState("");
  const [note, setNote] = useState<string | null>(null);

  useEffect(() => {
    let stop = false;
    getExcludes()
      .then((doc) => !stop && usePartitionStore.getState().set({ excludes: doc ? doc.entries : null }))
      .catch((e) => !stop && setNote(e instanceof Error ? e.message : String(e)));
    return () => {
      stop = true;
    };
  }, [feed?.runId]);

  if (excludes === null) return <div className="p-2 text-xs text-gray-500">No run feed here: ignoring bodies needs the feed's excludes.json.</div>;
  const run = (p: Promise<void>) => p.then(() => setNote(null)).catch((e) => setNote(e instanceof Error ? e.message : String(e)));
  const bodies = inputBodyNames();
  const reportBodies = feed?.report?.bodies;
  const unmatched = new Set(unmatchedEntries(excludes, bodies).map(entryKey));
  const allIgnored = selection.length > 0 && selection.every((n) => isIgnored(excludes, n));
  return (
    <div className="flex flex-col gap-2 p-2 text-xs" data-testid="ignore-panel">
      <div className="flex flex-col gap-1">
        <div className="text-gray-400">{selection.length ? `${selection.length} input bod${selection.length === 1 ? "y" : "ies"} selected` : "Select bodies in the input pane (a tree branch selects all under it)."}</div>
        {selection.slice(0, 12).map((n) => {
          const state = bodyRunState(n, excludes, reportBodies);
          return (
            <div key={n} className="flex gap-2">
              <span className="truncate" title={n}>{n}</span>
              {state ? <span className="text-amber-300 whitespace-nowrap" data-testid="body-run-state">{state}</span> : null}
            </div>
          );
        })}
        <div className="flex items-center gap-1">
          <input className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 flex-1 min-w-0" placeholder="Reason (optional)" value={reason} onChange={(e) => setReason(e.target.value)} />
          <button className={btn} disabled={!selection.length} onClick={() => run(toggleIgnoreSelected(reason))} data-testid="ignore-toggle" title="Ignore / un-ignore the selected bodies (I)">
            {allIgnored ? "Un-ignore" : "Ignore"}
          </button>
        </div>
      </div>
      <div className="border-t border-gray-700 pt-1">
        <div className="text-gray-400 mb-1">excludes.json: {excludes.length} entr{excludes.length === 1 ? "y" : "ies"}</div>
        {excludes.map((e) => (
          <div key={entryKey(e)} className="flex items-center gap-1 py-0.5" data-testid="exclude-entry">
            <span className="text-gray-500 w-14 shrink-0">{e.match}</span>
            <span className="truncate flex-1 min-w-0" title={JSON.stringify(e.value)}>{typeof e.value === "string" ? e.value : JSON.stringify(e.value)}</span>
            {unmatched.has(entryKey(e)) ? <span className="text-gray-500" title="No input body of this run matches it">unmatched</span> : null}
            <input
              className="bg-gray-800 border border-gray-600 rounded px-1 w-28"
              defaultValue={e.reason}
              placeholder="reason"
              title={e.added_by ? `added by ${e.added_by}${e.added_at ? ` at ${e.added_at}` : ""}` : undefined}
              onBlur={(ev) => ev.target.value !== e.reason && run(changeExcludes({ upsert: [{ match: e.match, value: e.value, reason: ev.target.value }], remove: [] }))}
            />
            <button className={btn} onClick={() => run(changeExcludes({ upsert: [], remove: [{ match: e.match, value: e.value }] }))} title="Remove this entry (un-ignore)">
              ✕
            </button>
          </div>
        ))}
      </div>
      {note ? <div className="text-red-300">{note}</div> : null}
    </div>
  );
}
