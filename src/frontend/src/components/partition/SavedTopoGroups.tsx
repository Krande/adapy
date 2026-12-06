// Saved display groups of the partition: the scope's ordinary saved groups whose members are
// topology locators (`topo/displayGroups.ts`). Save the selection as one; show one again (its
// locators resolved against this build, an ambiguous one reported with its candidates).

import React, { useEffect, useState } from "react";

import { changeGroups, readGroupsDoc } from "@/services/savedGroups";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { applyDisplayOp, topoLocatorsOf, topoMember, isTopoMember } from "@/topo/displayGroups";
import { locatorOf } from "@/topo/model";
import { locate, type TopoRef } from "@/topo/ref";
import { useTopoSelection } from "@/topo/selectionStore";
import { newGroupId, type GroupMemberTarget, type SavedGroup } from "@/utils/groups/savedGroups";
import { currentScope } from "@/utils/systems/systems";

const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";

export function SavedTopoGroups() {
  const index = usePartitionStore((s) => s.index);
  const doc = usePartitionStore((s) => s.doc);
  const key = usePartitionStore((s) => s.key);
  const items = useTopoSelection((s) => s.items);
  const [groups, setGroups] = useState<SavedGroup[]>([]);
  const [name, setName] = useState("");
  const [note, setNote] = useState<string | null>(null);

  const refresh = () =>
    readGroupsDoc(currentScope())
      .then((d) => setGroups(d.groups.filter((g) => g.members.some(isTopoMember))))
      .catch((e) => setNote(`groups could not be read: ${e instanceof Error ? e.message : String(e)}`));
  useEffect(() => {
    void refresh();
  }, [key]);

  if (!index || !key) return null;
  const owner = index.model.owner;
  const mine = items.filter((r) => r.owner === owner);
  const target: GroupMemberTarget = (doc?.inputs.source as GroupMemberTarget | undefined) ?? { kind: "file", source_key: key };

  const save = async () => {
    const members = mine.map((r) => locatorOf(index, r)).filter((l) => l !== null).map((l) => topoMember(target, l!));
    if (!members.length || !name.trim()) return;
    try {
      await changeGroups(currentScope(), { kind: "put", group: { id: newGroupId(), name: name.trim(), created_at: new Date().toISOString(), members } });
      setName("");
      setNote(`saved "${name.trim()}" (${members.length})`);
      await refresh();
    } catch (e) {
      setNote(`could not save: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const show = (g: SavedGroup) => {
    const refs: TopoRef[] = [];
    const problems: string[] = [];
    for (const loc of topoLocatorsOf(g.members)) {
      const r = locate(index, loc, index.tol);
      if (r.status === "ok") refs.push({ owner, kind: loc.kind, id: r.id });
      else problems.push(`${loc.kind} ${r.status}${r.candidates.length ? ` (${r.candidates.join(", ")})` : ""}`);
    }
    useTopoSelection.getState().select(refs);
    const cells = refs.flatMap((r) => (r.kind === "solid" ? [Number(r.id)] : r.kind === "face" ? [...(index.face(Number(r.id))?.cells ?? [])] : []));
    if (cells.length) {
      const st = usePartitionStore.getState();
      st.setView(applyDisplayOp(index.model.cells.map((c) => c.id), st.view, cells, "replace"));
    }
    setNote(problems.length ? `"${g.name}": ${problems.length} not found in this build -- ${problems.slice(0, 4).join("; ")}` : null);
  };

  return (
    <div className="flex flex-col gap-1 border-t border-gray-700 pt-2">
      <div className="flex items-center gap-2">
        <span className="text-gray-300">Saved groups</span>
        <input className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 w-32" placeholder="Name" value={name} onChange={(e) => setName(e.target.value)} />
        <button className={btn} disabled={!mine.length || !name.trim()} onClick={() => void save()}>
          Save selection ({mine.length})
        </button>
      </div>
      {groups.map((g) => (
        <button key={g.id} className={`${btn} text-left`} onClick={() => show(g)} title="Select and display this group">
          {g.name} <span className="text-gray-400">({topoLocatorsOf(g.members).length})</span>
        </button>
      ))}
      {note ? <div className="text-amber-200">{note}</div> : null}
    </div>
  );
}
