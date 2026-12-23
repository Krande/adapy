// "Extracted from ...": the document a group's members, or a model loaded at a node below its top,
// come from -- named as the attribute index names it, with its provider and revision.

import React, { useEffect, useState } from "react";

import { formatRevision } from "@/components/asset_browser/format";
import { useProviderName } from "@/state/providerNamesStore";
import { nodeDisplayName, nodeNames } from "@/utils/groups/groupLoad";
import { documentOf } from "@/utils/groups/groupSourceLoad";
import type { GroupMemberTarget } from "@/utils/groups/savedGroups";

export const SourceModelLine: React.FC<{ scope: string; target: GroupMemberTarget; count?: number }> = ({ scope, target, count }) => {
  const pn = useProviderName();
  const [name, setName] = useState<string | null>(null);
  const node = target.kind === "node" ? target : null;
  const id = node ? `${node.collection}\u0000${node.subject}` : null;
  useEffect(() => {
    let live = true;
    setName(null);
    if (node && id) {
      const known = nodeDisplayName({ ...node, node: null });
      if (known) setName(known);
      else void nodeNames(scope, [{ target: documentOf(node), element: null, path: [] }]).then((names) => live && setName(names.get(id) ?? null));
    }
    return () => {
      live = false;
    };
  }, [scope, id]); // eslint-disable-line react-hooks/exhaustive-deps
  const members = count === undefined ? "" : ` · ${count} member${count === 1 ? "" : "s"}`;
  if (!node) {
    const key = (target as Extract<GroupMemberTarget, { kind: "file" }>).source_key;
    return <div className="break-all" title={key} data-source-model>{(key.split("/").pop() ?? key) + members}</div>;
  }
  return (
    <div className="break-words" title={`${node.collection}/${node.subject}`} data-source-model>
      {name ?? node.subject}
      <span className="text-gray-400">
        {" · "}
        {pn(node.provider)}
        {node.revision ? ` · ${formatRevision(node.revision)}` : ""}
        {members}
      </span>
    </div>
  );
};
