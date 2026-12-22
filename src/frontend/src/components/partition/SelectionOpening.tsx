// Over the partition panes while "Open in FEA Studio" loads its selection: what is being opened and
// how far the server is, or why it failed. It covers the run opened before, which is kept until the
// new one replaces it.

import React from "react";

import { endSelectionOpen, useSelectionOpenStore } from "@/state/partition/selectionOpenStore";

export default function SelectionOpening() {
  const opening = useSelectionOpenStore((s) => s.opening);
  if (!opening) return null;
  const { token, label, count, stage, progress, error } = opening;
  return (
    <div className="absolute inset-0 z-30 flex items-center justify-center bg-gray-900 pointer-events-auto" data-testid="selection-opening">
      <div className="w-96 max-w-[90%] space-y-2 rounded border border-gray-600 bg-gray-800 p-4 text-xs" role={error ? "alert" : "status"}>
        <div className="text-sm font-semibold">{error ? "The selection could not be opened" : "Partitioning the selection"}</div>
        <div className="text-gray-300">
          {count > 1 ? `${label}, ${count} selected items` : label}
        </div>
        {error ? (
          <div className="max-h-48 overflow-y-auto whitespace-pre-wrap break-words text-red-300">{error}</div>
        ) : (
          <>
            <div className="h-1.5 overflow-hidden rounded bg-gray-700">
              <div
                className={`h-full bg-cyan-500 ${progress === null ? "w-1/4 animate-pulse" : ""}`}
                style={progress === null ? undefined : { width: `${Math.round(Math.min(1, Math.max(0, progress)) * 100)}%` }}
              />
            </div>
            <div className="text-gray-400">{stage}</div>
          </>
        )}
        <button
          className="rounded border border-gray-600 px-2 py-0.5 hover:border-gray-400 hover:bg-gray-700"
          title={error ? undefined : "The server finishes the partition; opening the same selection again shows it"}
          onClick={() => endSelectionOpen(token)}
        >
          {error ? "Close" : "Stop waiting"}
        </button>
      </div>
    </div>
  );
}
