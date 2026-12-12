// An ADA Studio FEA object (`.adafea`) in the FEA start form: what it is (its mesh, its settings
// revision), saving the form's settings to it, every run started from it by solver -- the latest first,
// each with its results to open and its log, a run of an older revision marked stale -- its decks for
// any solver, and deleting it (its runs are listed and kept unless the user chooses otherwise).

import React, { useCallback, useEffect, useState } from "react";

import type { ScopeUrl } from "@/services/api/client";
import { filesApi } from "@/services/api/files";
import type { SimulationRun } from "@/services/api/simulations";
import {
  FEA_EXPORT_FORMATS,
  deleteFeaObject,
  exportFeaObject,
  feaObjectRuns,
  readFeaObject,
  resultArtefacts,
  runsBySolver,
  saveFeaObject,
  type FeaObject,
} from "@/services/simulations/feaObject";
import { useSimulationSubjectStore } from "@/state/simulationSubjects";

const BUTTON =
  "rounded-sm bg-[var(--ada-panel-surface)] px-2 py-0.5 text-[var(--ada-panel-text)] hover:bg-[color-mix(in_srgb,var(--ada-panel-text)_20%,transparent)] disabled:opacity-40";
const MUTED = "text-[var(--ada-panel-text-muted)]";

async function openResult(key: string): Promise<void> {
  const { load_fea_with_defaults } = await import("@/utils/scene/handlers/load_fea_streaming");
  await load_fea_with_defaults(key);
}

function took(run: SimulationRun): string {
  if (!run.started_at || !run.finished_at) return "";
  const s = (Date.parse(run.finished_at) - Date.parse(run.started_at)) / 1000;
  return Number.isFinite(s) ? ` · ${s < 60 ? `${s.toFixed(1)} s` : `${(s / 60).toFixed(1)} min`}` : "";
}

export const FeaObjectCard: React.FC<{
  scope: ScopeUrl;
  objectKey: string;
  /** The form's settings, as the run parameters carry them: what "Save settings" writes. */
  setup: Readonly<Record<string, unknown>>;
  onLoaded: (obj: FeaObject) => void;
}> = ({ scope, objectKey, setup, onLoaded }) => {
  const [obj, setObj] = useState<FeaObject | null>(null);
  const [runs, setRuns] = useState<SimulationRun[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const withdraw = useSimulationSubjectStore((s) => s.withdraw);

  const reload = useCallback(async () => {
    try {
      const o = await readFeaObject(scope, objectKey);
      setObj(o);
      onLoaded(o);
      setRuns(await feaObjectRuns(scope, o));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [scope, objectKey]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setObj(null);
    setRuns(null);
    setError(null);
    void reload();
  }, [reload]);

  // The history follows runs that are still going.
  useEffect(() => {
    if (!obj || !runs?.some((r) => r.status === "queued" || r.status === "running")) return;
    const t = setTimeout(() => void feaObjectRuns(scope, obj).then(setRuns).catch(() => {}), 4000);
    return () => clearTimeout(t);
  }, [runs, obj, scope]);

  const act = async (what: string, fn: () => Promise<void>) => {
    setBusy(what);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  if (!obj) return <div className={MUTED}>{error ?? "Reading the FEA object…"}</div>;
  const groups = runsBySolver(runs ?? [], obj.revision);
  const results = (runs ?? []).reduce((n, r) => n + resultArtefacts(r).length, 0);

  return (
    <div className="flex flex-col gap-1 border border-[var(--ada-panel-border)] rounded-sm p-1" data-fea-object={obj.id}>
      <div className="flex items-center gap-2">
        <span className="font-medium text-[var(--ada-panel-text)] truncate">{obj.name}</span>
        <span className={MUTED} data-fea-object-revision>
          rev {obj.revision}
        </span>
        <span className={`${MUTED} truncate`} title={obj.mesh.key}>
          on {obj.mesh.key.split("/").pop()}
        </span>
        <span className="flex-1" />
        <button
          type="button"
          className={BUTTON}
          disabled={busy !== null}
          title="Write the settings above to this FEA object (a new revision when they changed)"
          data-fea-object-save
          onClick={() =>
            void act("save", async () => {
              const saved = await saveFeaObject(scope, { key: objectKey, setup });
              setObj(saved.object);
              onLoaded(saved.object);
            })
          }
        >
          {busy === "save" ? "Saving…" : "Save settings"}
        </button>
      </div>

      {/* RAW CAD PROVENANCE */}
      {obj.source_cad && (
        <div className="flex items-center gap-1.5 flex-wrap text-[11px]" data-fea-object-source-cad>
          <span className={MUTED}>Source CAD:</span>
          {obj.source_cad.kind === "provider" && obj.source_cad.provider ? (
            <span className="rounded-sm bg-cyan-950/60 border border-cyan-700/60 px-1.5 py-0.25 text-cyan-200">
              {obj.source_cad.provider}
              {obj.source_cad.collection ? ` / ${obj.source_cad.collection}` : ""}
              {obj.source_cad.subject ? ` / ${obj.source_cad.subject}` : ""}
              {obj.source_cad.revision ? ` @ ${obj.source_cad.revision}` : ""}
            </span>
          ) : null}
          {obj.source_cad.key ? (
            <button
              type="button"
              className={`${BUTTON} ${MUTED}`}
              title={`Download raw CAD ${obj.source_cad.key}`}
              onClick={() =>
                void act(`cad ${obj.source_cad!.key}`, () =>
                  filesApi.downloadBlob(scope, obj.source_cad!.key!, obj.source_cad!.key!.split("/").pop() ?? "cad").then(() => {}),
                )
              }
            >
              {obj.source_cad.label || obj.source_cad.key.split("/").pop()}
            </button>
          ) : obj.source_cad.label ? (
            <span className="text-[var(--ada-panel-text)]">{obj.source_cad.label}</span>
          ) : null}
          {obj.source_cad.url ? (
            <a
              href={obj.source_cad.url}
              target="_blank"
              rel="noreferrer"
              className="text-cyan-300 underline hover:text-cyan-200"
            >
              Source link
            </a>
          ) : null}
        </div>
      )}

      {/* PARTITIONING RESULTS */}
      {obj.partition && (
        <div className="flex items-center gap-1.5 flex-wrap text-[11px]" data-fea-object-partition>
          <span className={MUTED}>Partition:</span>
          <span className="text-[var(--ada-panel-text)]">
            {typeof obj.partition.cell_count === "number" ? `${obj.partition.cell_count} cells` : "stored"}
            {typeof obj.partition.coverage === "number" ? ` · ${Math.round(obj.partition.coverage * 1000) / 10}% mesh` : ""}
            {obj.partition.build ? ` · ${obj.partition.build.slice(0, 8)}` : ""}
          </span>
          {obj.partition.partition_doc_key ? (
            <button
              type="button"
              className={`${BUTTON} ${MUTED}`}
              title={`Download ${obj.partition.partition_doc_key}`}
              onClick={() =>
                void act(`part ${obj.partition!.partition_doc_key}`, () =>
                  filesApi.downloadBlob(scope, obj.partition!.partition_doc_key!, "partition.json").then(() => {}),
                )
              }
            >
              partition.json
            </button>
          ) : null}
        </div>
      )}

      {/* EMBEDDED SOLVER RUNS (e.g. local bridge Abaqus / Code_Aster / Sestra) */}
      {obj.runs && obj.runs.length > 0 && (
        <div className="flex flex-col gap-0.5" data-fea-object-embedded-runs>
          <div className={MUTED}>Recorded solver runs ({obj.runs.length})</div>
          {obj.runs.map((r) => (
            <div key={r.id} className="flex items-center gap-1 flex-wrap pl-2">
              <span className="text-[var(--ada-panel-text)] uppercase">{r.solver}</span>
              <span className={MUTED}>
                rev {r.revision}
                {typeof r.solve_s === "number" ? ` · ${r.solve_s.toFixed(1)} s` : ""}
              </span>
              {r.result_key ? (
                <>
                  <button
                    type="button"
                    className={BUTTON}
                    title={`Open ${r.result_key}`}
                    onClick={() => void act(`open ${r.result_key}`, () => openResult(r.result_key!))}
                  >
                    Open .{r.result_format ?? "result"}
                  </button>
                  <button
                    type="button"
                    className={`${BUTTON} ${MUTED}`}
                    title={`Download ${r.result_key}`}
                    onClick={() =>
                      void act(`dl ${r.result_key}`, () =>
                        filesApi.downloadBlob((r.scope as ScopeUrl) || scope, r.result_key!, r.result_key!.split("/").pop() ?? "result").then(() => {}),
                      )
                    }
                  >
                    Download
                  </button>
                </>
              ) : null}
            </div>
          ))}
        </div>
      )}

      {/* RUN HISTORY, by solver */}
      <div className="flex flex-col gap-0.5" data-fea-object-runs>
        <div className={MUTED}>
          {runs === null ? "Listing its runs…" : runs.length === 0 ? "No runs yet: start one below." : `${runs.length} run${runs.length === 1 ? "" : "s"}`}
        </div>
        {groups.map((g) => (
          <div key={g.provider} className="flex flex-col gap-0.5" data-fea-object-solver={g.provider}>
            <div className="text-[var(--ada-panel-text)]">{g.provider}</div>
            {g.runs.map(({ run, stale, revision }, i) => (
              <div key={run.run_id} className="flex items-center gap-1 flex-wrap pl-2" data-run-id={run.run_id}>
                <span className={run.status === "error" ? "text-[var(--ada-fail)]" : "text-[var(--ada-panel-text)]"}>
                  {i === 0 ? "latest" : "earlier"} · {run.status}
                </span>
                <span className={MUTED}>
                  {revision !== null ? `rev ${revision}` : "rev ?"}
                  {took(run)}
                </span>
                {stale && (
                  <span className="text-[var(--ada-warn)]" title="Run on older settings than the object's" data-fea-run-stale>
                    stale
                  </span>
                )}
                {resultArtefacts(run).map((a) => (
                  <button
                    key={a.key}
                    type="button"
                    className={BUTTON}
                    title={`Open ${a.name}`}
                    data-fea-open-result={a.name}
                    onClick={() => void act(`open ${a.key}`, () => openResult(a.key))}
                  >
                    Open {resultArtefacts(run).length > 1 ? a.name.split("/")[0] : "result"}
                  </button>
                ))}
                {run.artefacts
                  .filter((a) => a.role === "log" && /log\.txt$|\.(mess|msg|mlg|lis)$/i.test(a.name))
                  .slice(0, 2)
                  .map((a) => (
                    <button
                      key={a.key}
                      type="button"
                      className={`${BUTTON} ${MUTED}`}
                      title={`Download ${a.name}`}
                      onClick={() => void act(`log ${a.key}`, () => filesApi.downloadBlob(scope, a.key, a.name.split("/").pop() ?? a.name).then(() => {}))}
                    >
                      {a.name.split("/").pop()}
                    </button>
                  ))}
                {run.status === "error" && run.error && (
                  <span className="text-[var(--ada-fail)] truncate w-full" title={run.error}>
                    {run.error}
                  </span>
                )}
              </div>
            ))}
          </div>
        ))}
      </div>

      {/* EXPORT */}
      <div className="flex items-center gap-1 flex-wrap" data-fea-object-export>
        <span className={MUTED}>Export decks:</span>
        {FEA_EXPORT_FORMATS.map((f) => (
          <button
            key={f.id}
            type="button"
            className={BUTTON}
            disabled={busy !== null}
            title={`Write the ${f.label} input deck(s) of this object and download them`}
            data-fea-export={f.id}
            onClick={() =>
              void act(`export ${f.id}`, async () => {
                const zip = await exportFeaObject(scope, objectKey, f.id);
                await filesApi.downloadBlob(scope, zip, `${obj.name}-${f.id}.zip`);
              })
            }
          >
            {busy === `export ${f.id}` ? "Writing…" : f.label}
          </button>
        ))}
      </div>

      {/* DELETE: the runs are listed; nothing goes with the object unless chosen */}
      {!confirmDelete ? (
        <div>
          <button type="button" className={`${BUTTON} text-[var(--ada-fail)]`} onClick={() => setConfirmDelete(true)} data-fea-object-delete>
            Delete FEA object…
          </button>
        </div>
      ) : (
        <div className="flex flex-col gap-1" data-fea-object-delete-confirm>
          <div className="text-[var(--ada-panel-text)]">
            Delete {obj.name}? It has {runs?.length ?? 0} run{runs?.length === 1 ? "" : "s"} with {results} result file
            {results === 1 ? "" : "s"}:
          </div>
          <ul className={`${MUTED} pl-2`}>
            {(runs ?? []).map((r) => (
              <li key={r.run_id}>
                {r.provider.id} · {r.status} · {r.run_id.slice(0, 8)}
              </li>
            ))}
          </ul>
          <div className="flex items-center gap-1 flex-wrap">
            <button
              type="button"
              className={BUTTON}
              disabled={busy !== null}
              onClick={() =>
                void act("delete", async () => {
                  await deleteFeaObject(scope, objectKey);
                  withdraw(objectKey, scope);
                })
              }
            >
              Delete the object only (keep its runs)
            </button>
            {(runs?.length ?? 0) > 0 && (
              <button
                type="button"
                className={`${BUTTON} text-[var(--ada-fail)]`}
                disabled={busy !== null}
                onClick={() =>
                  void act("delete", async () => {
                    await deleteFeaObject(scope, objectKey, runs ?? []);
                    withdraw(objectKey, scope);
                  })
                }
              >
                Delete the object and its {runs?.length} runs
              </button>
            )}
            <button type="button" className={BUTTON} onClick={() => setConfirmDelete(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {error && <div className="text-[var(--ada-fail)] break-words">{error}</div>}
    </div>
  );
};

export default FeaObjectCard;
