// "Download input as STEP / IFC" in the run-feed bar: asks for the format and whether to include
// the bodies the run ignored (off by default, as the partition input), with the counts, then
// downloads the server's named export (`/api/dev/partition-feed/runs/<id>/export`).

import React, { useEffect, useState } from "react";

import {
  downloadInputExport,
  fetchInputExportCheck,
  includeIgnoredBlocked,
  inputCheckText,
  inputCountsText,
  inputExportName,
  type FeedRun,
  type InputExportCheck,
  type InputExportFormat,
} from "@/services/partitionFeed";

const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";

export interface DownloadInputPromptProps {
  run: Pick<FeedRun, "run_id" | "files" | "bodies" | "scope">;
  format: InputExportFormat;
  includeIgnored: boolean;
  busy?: boolean;
  note?: string | null;
  /** The bodies' health for this choice: the check, "checking", or null (none / failed). */
  check?: InputExportCheck | "checking" | null;
  onFormat: (f: InputExportFormat) => void;
  onIncludeIgnored: (v: boolean) => void;
  onDownload: () => void;
  onClose: () => void;
}

/** The prompt: format, include the ignored bodies (with why not when the run cannot), counts. */
export function DownloadInputPrompt({ run, format, includeIgnored, busy, note, check, onFormat, onIncludeIgnored, onDownload, onClose }: DownloadInputPromptProps) {
  const blocked = includeIgnoredBlocked(run);
  const counts = inputCountsText(run);
  const flagged = check && check !== "checking" && (check.faceted.length || check.invalid.length || check.surfaces.length);
  return (
    <div className="absolute z-50 mt-1 w-80 max-w-[90vw] p-2 rounded border border-gray-600 bg-gray-800 shadow-lg flex flex-col gap-2 text-xs" data-testid="download-input">
      <div className="text-sm text-gray-100">Download input</div>
      {counts ? (
        <div className="text-gray-400" data-testid="download-input-counts">
          {counts}
        </div>
      ) : null}
      <div className="flex items-center gap-3">
        {(["step", "ifc"] as const).map((f) => (
          <label key={f} className="flex items-center gap-1">
            <input type="radio" name="download-input-format" checked={format === f} onChange={() => onFormat(f)} data-testid={`download-input-${f}`} />
            {f.toUpperCase()}
          </label>
        ))}
      </div>
      <label className={`flex items-center gap-1 ${blocked ? "text-gray-500" : ""}`} title={blocked ?? "Every input body, the ignored ones too"}>
        <input
          type="checkbox"
          checked={includeIgnored && !blocked}
          disabled={!!blocked}
          onChange={(e) => onIncludeIgnored(e.target.checked)}
          data-testid="download-input-ignored"
        />
        Include the ignored bodies
      </label>
      {blocked ? <span className="text-gray-500">{blocked}.</span> : null}
      <span className="text-gray-400 font-mono break-all">{inputExportName(run.run_id, format, includeIgnored && !blocked)}</span>
      {check ? (
        <span className={check === "checking" ? "text-gray-500" : flagged ? "text-amber-300" : "text-gray-400"} data-testid="download-input-check">
          {check === "checking" ? "Checking the bodies…" : inputCheckText(check)}
        </span>
      ) : null}
      {note ? <span className="text-red-300">{note}</span> : null}
      <div className="flex justify-end gap-2">
        <button className={btn} disabled={busy} onClick={onDownload} data-testid="download-input-go">
          {busy ? "Preparing…" : "Download"}
        </button>
        <button className={btn} onClick={onClose}>
          Close
        </button>
      </div>
    </div>
  );
}

/** The run-feed bar's "Download input…" button and its prompt. */
export function DownloadInputButton({ run }: { run: FeedRun | undefined }) {
  const [open, setOpen] = useState(false);
  const [format, setFormat] = useState<InputExportFormat>("step");
  const [includeIgnored, setIncludeIgnored] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [check, setCheck] = useState<InputExportCheck | "checking" | null>(null);
  const hasInput = !!run && run.files.some((f) => f === "input.step" || f === "input_regularised.step" || f === "input_all.step");
  const withIgnored = !!run && includeIgnored && !includeIgnoredBlocked(run);
  const runId = run?.run_id;
  // The check also builds (and caches) the clean STEP, so the download after it is immediate.
  useEffect(() => {
    if (!open || !runId || !hasInput) return;
    let live = true;
    setCheck("checking");
    fetchInputExportCheck(runId, withIgnored)
      .then((c) => live && setCheck(c))
      .catch(() => live && setCheck(null));
    return () => {
      live = false;
    };
  }, [open, runId, hasInput, withIgnored]);
  return (
    <span className="relative">
      <button
        className={btn}
        disabled={!hasInput}
        title={!run ? "Open a partition run first" : hasInput ? "Download the run's input bodies as STEP or IFC" : "This run has no input STEP"}
        onClick={() => setOpen((v) => !v)}
        data-testid="download-input-open"
      >
        Download input…
      </button>
      {open && run ? (
        <DownloadInputPrompt
          run={run}
          format={format}
          includeIgnored={includeIgnored}
          busy={busy}
          note={note}
          check={check}
          onFormat={setFormat}
          onIncludeIgnored={setIncludeIgnored}
          onClose={() => setOpen(false)}
          onDownload={() => {
            setBusy(true);
            setNote(null);
            downloadInputExport(run.run_id, format, includeIgnored && !includeIgnoredBlocked(run))
              .then(() => setOpen(false))
              .catch((e) => setNote(e instanceof Error ? e.message : String(e)))
              .finally(() => setBusy(false));
          }}
        />
      ) : null}
    </span>
  );
}
