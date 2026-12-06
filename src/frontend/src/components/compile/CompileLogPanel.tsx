// Core's Compile log panel (`core:compile-log`): the state of the last procedural compile (queued,
// running, built, cached, failed with its error) and the engine's messages from it (`CompileLogView`,
// the same view the builder's Tools tab shows). Fed by core's compile job runner through the
// builder's store, never by a plugin. Found with Ctrl+K ("Compile log") or the panel menus; it opens
// in a window of its own and docks like any panel.

import React from "react";

import { PanelHeaderActions, usePanelHeaderActions } from "@/components/ui/PanelFrame";
import { CompileLogView } from "@/components/viewer/cellbuilder/panel/CompileLogSection";
import { useCellBuilderStore } from "@/state/cellBuilderStore";
import type { CompileJobState } from "@/state/cellbuilder/types";
import { useCompileLogPanelStore } from "@/state/compileLogPanelStore";

/** The line above the log: what the last compile is doing or did. */
export function compileStatusText(job: CompileJobState | null): { text: string; tone: "muted" | "busy" | "ok" | "fail" } {
  if (!job) return { text: "No compile has run in this session.", tone: "muted" };
  switch (job.status) {
    case "queued":
      return { text: "Compile queued…", tone: "busy" };
    case "running":
      return { text: "Compiling…", tone: "busy" };
    case "done":
      return { text: "The last compile built.", tone: "ok" };
    case "cached":
      return { text: "The last compile was a cache hit.", tone: "ok" };
    case "error":
      return { text: `The last compile failed${job.error ? `: ${job.error}` : "."}`, tone: "fail" };
  }
}

const TONE: Record<ReturnType<typeof compileStatusText>["tone"], string> = {
  muted: "text-gray-500",
  busy: "text-sky-300",
  ok: "text-green-300",
  fail: "text-red-300",
};

/** The panel's content: the status line, then the log, which fills the rest and scrolls itself. */
export const CompileLogBody: React.FC<{ bounded?: boolean }> = ({ bounded = false }) => {
  const job = useCellBuilderStore((s) => s.compileJob);
  const status = compileStatusText(job);
  return (
    <div className="flex h-full min-h-0 flex-col gap-1.5 text-xs text-white" data-core-compile-log="">
      <p className={`whitespace-pre-wrap break-words ${TONE[status.tone]}`} data-compile-status={job?.status ?? "none"}>
        {status.text}
      </p>
      <div className="min-h-0 flex-1 overflow-auto">
        <CompileLogView maxHeightClass={bounded ? "max-h-[50vh]" : "max-h-none"} />
      </div>
    </div>
  );
};

/** The classic frame: a dark card in the menu column, shown while the panel is open. */
const CompileLogPanel: React.FC = () => {
  const open = useCompileLogPanelStore((s) => s.panelOpen);
  const hosted = usePanelHeaderActions().length > 0;
  if (!open) return null;
  return (
    <div className="flex flex-col gap-2 text-white p-2 bg-gray-900/80 rounded-md w-[560px] max-w-[90vw]">
      {hosted && (
        <div className="flex items-center gap-2 text-xs">
          <span className="font-bold">Compile log</span>
          <PanelHeaderActions />
        </div>
      )}
      <CompileLogBody bounded />
    </div>
  );
};

export default CompileLogPanel;
