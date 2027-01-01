// The selected model's plugin actions and the report one answers (plugin API 1.46.0).
//
// "The selected model" is the procedural model being edited, else the loaded model file. For it the
// server lists every action a backend plugin declared (services/api/modelActions): a button each,
// disabled with the plugin's reason when it cannot run yet. A report action's answer -- and any
// earlier one -- opens in ReportView: the counts, the findings (click: select and frame the element),
// the failing elements coloured in the scene, the downloads and the run history. Core names no
// plugin and no checked system here: all of that is the report's own text.

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useCellBuilderStore } from "@/state/cellBuilderStore";
import { useModelState } from "@/state/modelState";
import { scopeUrlPart, useScopeStore } from "@/state/scopeStore";
import { filesApi } from "@/services/api/files";
import { modelActionsApi, type ModelActionState } from "@/services/api/modelActions";
import { ModelActionButtons } from "./ModelActionButtons";
import { highlightObjects, type SceneHighlight } from "@/plugins/sceneHighlights";
import { useStoredSource } from "@/utils/groups/localSources";
import { findObjectsByName } from "@/utils/tree_view/modelSource";
import { selectInOtherModel } from "@/utils/scene/crossModelSelect";
import { frameSelection } from "@/utils/tree_view/sceneTreeActions";
import {
  modelRefOf,
  namesToColour,
  rankedFindings,
  severityOf,
  SEVERITY_COLOR,
  type AdaReport,
  type ReportFinding,
  type ReportSection,
} from "@/utils/reports/adaReport";

const HIGHLIGHT_OWNER = "core:model-report";

export function useSelectedModelRef(): string | null {
  const active = useCellBuilderStore((s) => s.active?.modelId ?? null);
  const loaded = useStoredSource(useModelState((s) => s.loadedSourceName));
  return modelRefOf(active, loaded);
}

/** Select the finding's element in whichever loaded model has it, and frame it. */
async function selectFinding(f: ReportFinding): Promise<boolean> {
  for (const name of f.select ?? []) {
    const hits = findObjectsByName([name]);
    const first = hits.find((h) => h.sourceName);
    if (!first?.sourceName) continue;
    await selectInOtherModel({ file: first.sourceName, nodeNames: [name] });
    frameSelection();
    return true;
  }
  return false;
}

const StatusDot: React.FC<{ report: AdaReport; status?: string }> = ({ report, status }) => (
  <span
    className="inline-block h-2 w-2 rounded-full shrink-0"
    style={{ background: SEVERITY_COLOR[severityOf(report, status)] }}
  />
);

const SectionView: React.FC<{
  report: AdaReport;
  section: ReportSection;
  scope: string;
  onOpenReport: (key: string) => void;
}> = ({ report, section, scope, onOpenReport }) => {
  const [note, setNote] = useState<string | null>(null);
  const findings = useMemo(() => rankedFindings(report, section), [report, section]);
  return (
    <div className="border border-gray-700 rounded-sm p-2 flex flex-col gap-1.5" data-report-section={section.id}>
      <div className="flex items-center gap-1.5">
        <StatusDot report={report} status={section.status} />
        <span className="text-sm font-semibold truncate">{section.title}</span>
      </div>
      {section.subtitle && <div className="text-[11px] text-gray-400">{section.subtitle}</div>}
      {section.table && (
        <table className="text-[11px] w-full" data-report-table>
          <thead>
            <tr>
              <th className="text-left font-normal text-gray-400"></th>
              {section.table.columns.map((c) => (
                <th key={c} className="text-right font-normal px-1" style={{ color: SEVERITY_COLOR[severityOf(report, c)] }}>
                  {report.statuses?.[c]?.label ?? c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {section.table.rows.map((r) => (
              <tr key={r.label} data-report-row={r.label}>
                <td className="text-gray-300">{r.label}</td>
                {section.table!.columns.map((c) => (
                  <td key={c} className="text-right px-1 tabular-nums">{r.values[c] ?? 0}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {(section.notes ?? []).map((n, i) => (
        <div key={i} className="text-[11px] text-gray-400">{n}</div>
      ))}
      {findings.length > 0 && (
        <div className="max-h-64 overflow-auto flex flex-col" data-report-findings>
          {findings.map((f) => (
            <button
              key={f.id}
              type="button"
              className="flex items-start gap-1.5 text-left text-[11px] px-1 py-0.5 hover:bg-gray-700/60 rounded-sm"
              title={f.select?.length ? "Select and frame this element" : "Not an element of the model"}
              data-finding-status={f.status}
              onClick={() =>
                void selectFinding(f).then((ok) => setNote(ok ? null : `${f.label ?? f.id} is not in the loaded model`))
              }
            >
              <StatusDot report={report} status={f.status} />
              <span className="font-mono shrink-0">{f.label ?? f.id}</span>
              <span className="text-gray-400">
                [{report.statuses?.[f.status]?.label ?? f.status}] {f.detail}
              </span>
            </button>
          ))}
        </div>
      )}
      {note && <div className="text-[11px] text-amber-400">{note}</div>}
      {(section.downloads ?? []).length > 0 && (
        <div className="flex flex-wrap gap-2 text-[11px]">
          {section.downloads!.map((d) => (
            <button
              key={d.key}
              type="button"
              className="underline text-blue-300 hover:text-blue-200"
              data-report-download={d.label}
              onClick={() => void filesApi.downloadBlob(scope, d.key, d.label)}
            >
              {d.label}
            </button>
          ))}
        </div>
      )}
      {(section.history ?? []).length > 0 && (
        <details className="text-[11px]">
          <summary className="cursor-pointer text-gray-300">History ({section.history!.length})</summary>
          {section.history!.map((h) => (
            <div key={h.id} className="flex items-center gap-1.5" data-report-history={h.id}>
              <StatusDot report={report} status={h.status === "ok" ? "ok" : h.status === "error" ? "error" : "warning"} />
              <span>{h.label ?? h.id}</span>
              {h.user && <span className="text-gray-400">{h.user}</span>}
              {h.report_key && (
                <button type="button" className="underline text-blue-300" onClick={() => onOpenReport(h.report_key!)}>
                  open
                </button>
              )}
            </div>
          ))}
        </details>
      )}
    </div>
  );
};

export const ReportView: React.FC<{ report: AdaReport; scope: string; onClose: () => void; onOpenReport: (key: string) => void }> = ({
  report,
  scope,
  onClose,
  onOpenReport,
}) => {
  // The failing elements, coloured for as long as the report is open.
  const [coloured, setColoured] = useState(true);
  const marks = useRef<SceneHighlight[]>([]);
  useEffect(() => {
    marks.current.forEach((m) => m.remove());
    marks.current = [];
    if (!coloured) return;
    for (const [color, names] of namesToColour(report)) {
      const refs = findObjectsByName(names).map(({ model, id }) => ({ model, id }));
      if (refs.length) marks.current.push(highlightObjects(HIGHLIGHT_OWNER, refs, { color }));
    }
    return () => {
      marks.current.forEach((m) => m.remove());
      marks.current = [];
    };
  }, [report, coloured]);
  return (
    <div className="flex flex-col gap-2 p-2 border-t border-gray-700" data-model-report data-report-status={report.status}>
      <div className="flex items-center gap-1.5">
        <StatusDot report={report} status={report.status} />
        <span className="text-sm font-semibold">{report.title}</span>
        <span className="text-[11px] text-gray-400 truncate">{report.subtitle}</span>
        <label className="ml-auto text-[11px] flex items-center gap-1" title="Colour the failing elements in the 3D view">
          <input type="checkbox" checked={coloured} onChange={(e) => setColoured(e.target.checked)} />
          colour
        </label>
        <button type="button" className="text-[11px] text-gray-300 hover:text-white" onClick={onClose} aria-label="Close the report">
          x
        </button>
      </div>
      {report.sections.map((s) => (
        <SectionView key={s.id} report={report} section={s} scope={scope} onOpenReport={onOpenReport} />
      ))}
    </div>
  );
};

/** The buttons of the selected model's plugin actions, and the report one answered. */
export const ModelActionsBar: React.FC = () => {
  const modelRef = useSelectedModelRef();
  const scope = scopeUrlPart(useScopeStore((s) => s.current));
  const [actions, setActions] = useState<ModelActionState[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [stage, setStage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<AdaReport | null>(null);

  const refresh = useCallback(async () => {
    if (!modelRef) {
      setActions([]);
      return;
    }
    try {
      setActions(await modelActionsApi.list(scope, modelRef));
    } catch {
      setActions([]); // a server without model actions: no buttons
    }
  }, [modelRef, scope]);

  useEffect(() => {
    setReport(null);
    setError(null);
    void refresh();
  }, [refresh]);

  const openReport = useCallback(
    (key: string) => {
      setError(null);
      modelActionsApi.report(scope, key).then(setReport, (e) => setError(String(e?.message ?? e)));
    },
    [scope],
  );

  const run = async (a: ModelActionState) => {
    setBusy(a.id);
    setError(null);
    setStage("queued");
    try {
      const { report: rep } = await modelActionsApi.run(scope, a, { onStage: setStage });
      if (rep) setReport(rep);
      await refresh();
    } catch (e) {
      setError(String((e as Error)?.message ?? e));
    } finally {
      setBusy(null);
      setStage(null);
    }
  };

  if (!modelRef || actions.length === 0) return null;
  return (
    <div className="flex flex-col" data-model-actions={modelRef}>
      <ModelActionButtons
        actions={actions}
        busy={busy}
        stage={stage}
        showLast={!report}
        onRun={(a) => void run(a)}
        onOpenReport={openReport}
      />
      {error && <div className="px-2 text-[11px] text-red-400" data-model-action-error>{error}</div>}
      {report && <ReportView report={report} scope={scope} onClose={() => setReport(null)} onOpenReport={openReport} />}
    </div>
  );
};

export default ModelActionsBar;
