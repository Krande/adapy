// "Download input as STEP / IFC" in the run-feed bar: asks for the geometry (with the algorithmic
// adjustments, the default, or the raw input as given), the format and whether to include the
// bodies the run ignored (off by default, as the partition input), with the counts and the bodies'
// health, then downloads the server's named export (`/api/dev/partition-feed/runs/<id>/export`).

import React, { useEffect, useState } from "react";

import {
  adjustmentsText,
  downloadInputExport,
  fetchInputExportCheck,
  includeIgnoredBlocked,
  inputCheckText,
  inputCountsText,
  inputExportName,
  type FeedRun,
  type InputExportCheck,
  type InputExportFormat,
  type InputExportGeometry,
} from "@/services/partitionFeed";

const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";

/** The bodies' health for the current choice: the check, "checking", why it failed, or none. */
export type InputCheckState = InputExportCheck | "checking" | { readonly error: string } | null;

const GEOMETRIES: readonly { readonly value: InputExportGeometry; readonly label: string; readonly title: string }[] = [
  { value: "adjusted", label: "With adjustments", title: "The bodies as the partition used them: after reconstruction, snapping, projection, refit, sketch fill..." },
  { value: "raw", label: "Raw input", title: "The input bodies as given, before any algorithmic adjustment" },
];

export interface DownloadInputPromptProps {
  run: Pick<FeedRun, "run_id" | "files" | "bodies" | "scope">;
  format: InputExportFormat;
  geometry?: InputExportGeometry;
  includeIgnored: boolean;
  busy?: boolean;
  note?: string | null;
  check?: InputCheckState;
  onFormat: (f: InputExportFormat) => void;
  onGeometry?: (g: InputExportGeometry) => void;
  onIncludeIgnored: (v: boolean) => void;
  onDownload: () => void;
  onClose: () => void;
}

/** The prompt: geometry, format, include the ignored bodies (with why not when the run cannot), counts, health. */
export function DownloadInputPrompt({
  run,
  format,
  geometry = "adjusted",
  includeIgnored,
  busy,
  note,
  check,
  onFormat,
  onGeometry,
  onIncludeIgnored,
  onDownload,
  onClose,
}: DownloadInputPromptProps) {
  const blocked = includeIgnoredBlocked(run);
  const counts = inputCountsText(run);
  const withIgnored = includeIgnored && !blocked;
  const result = check && check !== "checking" && !("error" in check) ? check : null;
  const flagged = result && (result.faceted.length || result.invalid.length || result.surfaces.length);
  const adjustments = geometry === "adjusted" && result ? adjustmentsText(result) : "";
  return (
    <div className="absolute z-50 mt-1 w-80 max-w-[90vw] p-2 rounded border border-gray-600 bg-gray-800 shadow-lg flex flex-col gap-2 text-xs" data-testid="download-input">
      <div className="text-sm text-gray-100">Download input</div>
      {counts ? (
        <div className="text-gray-400" data-testid="download-input-counts">
          {counts}
        </div>
      ) : null}
      <div className="flex items-center gap-3 flex-wrap">
        <span className="text-gray-400">Geometry:</span>
        {GEOMETRIES.map((g) => (
          <label key={g.value} className="flex items-center gap-1" title={g.title}>
            <input
              type="radio"
              name="download-input-geometry"
              checked={geometry === g.value}
              onChange={() => onGeometry?.(g.value)}
              data-testid={`download-input-geometry-${g.value}`}
            />
            {g.label}
          </label>
        ))}
      </div>
      {adjustments ? (
        <span className="text-gray-400" data-testid="download-input-adjustments">
          {adjustments}
        </span>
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
        <input type="checkbox" checked={withIgnored} disabled={!!blocked} onChange={(e) => onIncludeIgnored(e.target.checked)} data-testid="download-input-ignored" />
        Include the ignored bodies
      </label>
      {blocked ? <span className="text-gray-500">{blocked}.</span> : null}
      {withIgnored ? (
        <span className="text-gray-500" data-testid="download-input-ignored-raw">
          The ignored bodies are never adjusted: they come as given.
        </span>
      ) : null}
      <span className="text-gray-400 font-mono break-all">{inputExportName(run.run_id, format, withIgnored, geometry)}</span>
      {check ? (
        <span
          className={check === "checking" ? "text-gray-500" : "error" in check ? "text-red-300" : flagged ? "text-amber-300" : "text-gray-400"}
          data-testid="download-input-check"
        >
          {check === "checking" ? "Checking the bodies…" : "error" in check ? check.error : inputCheckText(check)}
        </span>
      ) : null}
      {note ? <span className="text-red-300">{note}</span> : null}
      <div className="flex justify-end gap-2">
        <button className={btn} disabled={busy || (!!check && check !== "checking" && "error" in check)} onClick={onDownload} data-testid="download-input-go">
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
  const [geometry, setGeometry] = useState<InputExportGeometry>("adjusted");
  const [includeIgnored, setIncludeIgnored] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [check, setCheck] = useState<InputCheckState>(null);
  const hasInput = !!run && run.files.some((f) => f === "input.step" || f === "input_regularised.step" || f === "input_all.step");
  const withIgnored = !!run && includeIgnored && !includeIgnoredBlocked(run);
  const runId = run?.run_id;
  // The check also builds (and caches) the clean STEP, so the download after it is immediate.
  useEffect(() => {
    if (!open || !runId || !hasInput) return;
    let live = true;
    setCheck("checking");
    fetchInputExportCheck(runId, withIgnored, geometry)
      .then((c) => live && setCheck(c))
      .catch((e) => live && setCheck({ error: e instanceof Error ? e.message : String(e) }));
    return () => {
      live = false;
    };
  }, [open, runId, hasInput, withIgnored, geometry]);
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
          geometry={geometry}
          includeIgnored={includeIgnored}
          busy={busy}
          note={note}
          check={check}
          onFormat={setFormat}
          onGeometry={setGeometry}
          onIncludeIgnored={setIncludeIgnored}
          onClose={() => setOpen(false)}
          onDownload={() => {
            setBusy(true);
            setNote(null);
            downloadInputExport(run.run_id, format, withIgnored, geometry)
              .then(() => setOpen(false))
              .catch((e) => setNote(e instanceof Error ? e.message : String(e)))
              .finally(() => setBusy(false));
          }}
        />
      ) : null}
    </span>
  );
}
