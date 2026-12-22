// In the Hex mesh pane of a run without a mesh: the button that makes one, how far the server is, and
// why it failed.

import React from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { useSelectionRunStore } from "@/state/partition/selectionRunStore";
import { createMesh, openMeshedRun } from "@/utils/feaSetup/createMesh";

const btn = "px-1.5 rounded border border-gray-600 bg-gray-800 hover:bg-gray-700 disabled:opacity-50 disabled:hover:bg-gray-800";

export default function CreateMesh() {
  const key = usePartitionStore((s) => s.key);
  const known = useSelectionRunStore((s) => key !== null && !!s.runs[key]);
  const request = useSelectionRunStore((s) => (key === null ? undefined : s.meshes[key]));
  if (key === null) return null;
  if (request?.ready) {
    return (
      <button className={btn} onClick={() => void openMeshedRun(key)} data-testid="mesh-show" title="The mesh is ready. Opening it replaces this partition, with the edits and notes made on it">
        Show mesh
      </button>
    );
  }
  if (request && !request.error) {
    const percent = request.progress === null ? "" : ` ${Math.round(Math.min(1, Math.max(0, request.progress)) * 100)}%`;
    return (
      <span className="text-cyan-200" role="status" data-testid="mesh-progress">
        meshing: {request.stage}
        {percent}
      </span>
    );
  }
  return (
    <>
      {request?.error ? (
        <span className="text-red-300 break-words" role="alert" data-testid="mesh-error">
          {request.error}
        </span>
      ) : null}
      <button
        className={btn}
        disabled={!known}
        onClick={() => void createMesh(key)}
        data-testid="mesh-create"
        title={known ? "Partition and mesh the same bodies on the server. Edits made here are not part of it" : "Only a partition opened with Open in FEA Studio can be meshed from here"}
      >
        {request?.error ? "Try again" : "Create mesh"}
      </button>
    </>
  );
}
