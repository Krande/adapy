// Expandable Storage Explorer row for an ADA FEA Object (`.adafea`):
//   - Collapsed: single clean row (all managed assets live under hidden `_fea_objects/`).
//   - Expanded: indented read-only tree of raw CAD (with provider provenance), partitioning
//     results, volume mesh, and solver runs (.odb / .rmed / .sin) — safe Open / Download actions
//     only, so dependent files can never be accidentally deleted out from under the object.

import React, { useState } from "react";

import { RowKebabMenu } from "@/components/common/RowKebabMenu";
import InlineNameInput from "@/components/common/InlineNameInput";
import type { KebabMenuItem } from "@/components/common/PositionedMenu";
import { Mode } from "@/layout/modes";
import { setShellMode } from "@/layout/shellModes";
import type { ScopeUrl } from "@/services/api/client";
import { filesApi } from "@/services/api/files";
import { getFeaObject, type FeaObject } from "@/services/simulations/feaObject";
import type { ServerFileEntry } from "@/state/serverInfoStore";
import { openFeaObjectInStudio, openFeaObjectLatest } from "@/utils/feaSetup/openFeaObject";
import { localDateTime } from "@/utils/time";
import { currentScope } from "@/utils/systems/systems";

import FileTypeIcon from "../../icons/FileTypeIcon";
import DownloadFeaObjectDialog from "./DownloadFeaObjectDialog";
import { Spinner, formatRelative, parseLastModifiedMs } from "./helpers";

export interface FeaObjectRowProps {
  file: ServerFileEntry;
  displayName: string;
  indentLevel: number;
  isSelected: boolean;
  onSelectToggle: (name: string, shiftKey?: boolean) => void;
  menuItems: KebabMenuItem[] | (() => KebabMenuItem[]);
  onOpenContextMenu?: (e: { clientX: number; clientY: number; preventDefault?: () => void; stopPropagation?: () => void }) => void;
  rowKey?: string;
  focused?: boolean;
  draggable?: boolean;
  onDragStartRow?: (e: React.DragEvent) => void;
  onDragEndRow?: () => void;
  onDropAt?: (e: React.DragEvent) => void;
  dimmed?: boolean;
  renaming?: boolean;
  onRenameCommit?: (newBasename: string) => void;
  onRenameCancel?: () => void;
  showModified?: boolean;
}

const childBtn =
  "rounded px-1.5 py-0.5 text-[10px] border border-gray-700 bg-gray-800/80 text-gray-200 hover:border-cyan-500 hover:text-white disabled:opacity-40";
const childBtnPrimary =
  "rounded px-1.5 py-0.5 text-[10px] border border-cyan-600/80 bg-cyan-900/70 text-cyan-100 hover:bg-cyan-800 disabled:opacity-40";

function fmtMb(bytes?: number): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes)) return "";
  return bytes >= 1_000_000 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

const FeaObjectRow: React.FC<FeaObjectRowProps> = ({
  file: f,
  displayName,
  indentLevel,
  isSelected,
  onSelectToggle,
  menuItems,
  onOpenContextMenu,
  rowKey,
  focused,
  draggable,
  onDragStartRow,
  onDragEndRow,
  onDropAt,
  dimmed,
  renaming,
  onRenameCommit,
  onRenameCancel,
  showModified,
}) => {
  const [expanded, setExpanded] = useState(false);
  const [obj, setObj] = useState<FeaObject | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showDownloadModal, setShowDownloadModal] = useState(false);

  const scope = (currentScope() || "shared") as ScopeUrl;
  const indentPx = indentLevel * 12;
  const childIndentPx = (indentLevel + 1) * 12 + 12;

  const toggleExpand = async (e: React.MouseEvent) => {
    e.stopPropagation();
    const next = !expanded;
    setExpanded(next);
    if (next && !obj && !loading) {
      setLoading(true);
      setError(null);
      try {
        const res = await getFeaObject(scope, f.name);
        setObj(res.object);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setLoading(false);
      }
    }
  };

  const runAction = async (tag: string, fn: () => Promise<void>) => {
    setBusyKey(tag);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const openResultInViewer = async (resultKey: string) => {
    setShellMode(Mode.FemResults);
    const { load_fea_with_defaults } = await import("@/utils/scene/handlers/load_fea_streaming");
    await load_fea_with_defaults(resultKey);
  };

  const downloadKey = async (key: string, downloadScope?: string) => {
    const filename = key.split("/").pop() || "file";
    await filesApi.downloadBlob((downloadScope as ScopeUrl) || scope, key, filename);
  };

  const openLatest = () => {
    void runAction("open-latest", async () => {
      const loaded = await openFeaObjectLatest(scope, f.name);
      setObj(loaded);
    });
  };

  return (
    <li
      data-rowkey={rowKey}
      data-testid={`fea-object-row-${f.name}`}
      className={
        "flex flex-col pr-1 py-1 text-xs rounded select-none " +
        (dimmed ? "opacity-40 " : "") +
        (focused ? "ring-1 ring-blue-400/70 " : "") +
        (isSelected ? "bg-amber-700/30 " : "hover:bg-gray-800/60 ")
      }
      style={{ paddingLeft: `${8 + indentPx}px` }}
      draggable={draggable || undefined}
      onDragStart={draggable && onDragStartRow ? (e) => onDragStartRow(e) : undefined}
      onDragEnd={onDragEndRow}
      onDragOver={onDropAt ? (e) => e.preventDefault() : undefined}
      onDrop={
        onDropAt
          ? (e) => {
              e.preventDefault();
              e.stopPropagation();
              onDropAt(e);
            }
          : undefined
      }
      onContextMenu={onOpenContextMenu}
      onClick={(e) => {
        if (e.shiftKey || e.ctrlKey || e.metaKey) {
          onSelectToggle(f.name, e.shiftKey);
        } else {
          openLatest();
        }
      }}
    >
      <div className="flex items-center justify-between gap-1.5 cursor-pointer">
        <button
          type="button"
          onClick={(e) => void toggleExpand(e)}
          className="h-5 w-5 shrink-0 flex items-center justify-center rounded hover:bg-gray-700 text-gray-300"
          title={expanded ? "Collapse FEA object contents" : "Expand FEA object contents (CAD, partition, mesh, solver runs)"}
          aria-expanded={expanded}
          data-testid={`fea-object-expand-${f.name}`}
        >
          <span className="text-[11px] leading-none">{expanded ? "▾" : "▸"}</span>
        </button>
        <FileTypeIcon name={f.name} />
        {renaming && onRenameCommit && onRenameCancel ? (
          <InlineNameInput initial={displayName} selectStem onCommit={onRenameCommit} onCancel={onRenameCancel} />
        ) : (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              if (e.shiftKey || e.ctrlKey || e.metaKey) {
                onSelectToggle(f.name, e.shiftKey);
              } else {
                openLatest();
              }
            }}
            className="flex-1 min-w-0 text-left truncate text-cyan-200 font-medium"
            title={`${f.name} — click to open latest FEA results (Shift/Ctrl+click to multi-select)`}
          >
            {displayName}
          </button>
        )}
        <div className="flex items-center gap-1 shrink-0">
          {busyKey === "open-latest" ? <Spinner /> : null}
          {showModified && parseLastModifiedMs(f.lastModified) > 0 && (
            <span
              className="hidden sm:inline text-[10px] text-gray-400 tabular-nums whitespace-nowrap"
              title={localDateTime(f.lastModified)}
            >
              {formatRelative(f.lastModified)}
            </span>
          )}
          {(typeof menuItems === "function" || menuItems.length > 0) && (
            <span onClick={(e) => e.stopPropagation()}>
              <RowKebabMenu
                ariaLabel={`Actions for ${displayName}`}
                buttonClassName="h-7 w-7 text-gray-200 hover:bg-gray-700"
                header={
                  <span className="font-mono" title={f.name}>
                    {f.name}
                  </span>
                }
                items={menuItems}
              />
            </span>
          )}
        </div>
      </div>

      {expanded && (
        <div
          className="mt-1 mb-0.5 space-y-1 border-l border-cyan-800/70 pl-2 text-[11px] text-gray-300"
          style={{ marginLeft: `${Math.max(8, childIndentPx - indentPx - 8)}px` }}
          onClick={(e) => e.stopPropagation()}
          data-testid={`fea-object-children-${f.name}`}
        >
          {loading ? <div className="text-gray-400 italic">Loading FEA object contents…</div> : null}
          {error ? <div className="text-red-300 break-words">{error}</div> : null}

          {obj && (
            <>
              {/* Quick workspace openers */}
              <div className="flex items-center gap-1 flex-wrap">
                <span className="text-[10px] text-gray-400">rev {obj.revision}</span>
                {obj.partition?.topo_key || obj.source_cad?.partition_key ? (
                  <button
                    type="button"
                    className={childBtn}
                    disabled={busyKey !== null}
                    onClick={() =>
                      void runAction("open-partition", async () => {
                        await openFeaObjectInStudio(scope, f.name, Mode.FemPartition);
                      })
                    }
                  >
                    {busyKey === "open-partition" ? "Opening…" : "Open in Partition"}
                  </button>
                ) : null}
                <button
                  type="button"
                  className={childBtnPrimary}
                  disabled={busyKey !== null}
                  onClick={() =>
                    void runAction("open-setup", async () => {
                      await openFeaObjectInStudio(scope, f.name, Mode.FemSetup);
                    })
                  }
                >
                  {busyKey === "open-setup" ? "Opening…" : "Open in FEA Setup"}
                </button>
                <button
                  type="button"
                  className={childBtn}
                  disabled={busyKey !== null}
                  title="Download self-contained .adafea archive (choose mesh & results options)"
                  onClick={() => setShowDownloadModal(true)}
                  data-testid={`fea-object-download-${f.name}`}
                >
                  ↓ .adafea
                </button>
              </div>

              {/* 1. Raw CAD & Provider Provenance */}
              {obj.source_cad && (
                <div className="space-y-0.5">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className="text-[10px] uppercase tracking-wide text-gray-400">Raw CAD</span>
                    {obj.source_cad.kind === "provider" && obj.source_cad.provider ? (
                      <span className="rounded bg-cyan-950/70 border border-cyan-700/70 px-1 text-[10px] text-cyan-200">
                        {obj.source_cad.provider}
                        {obj.source_cad.collection ? ` / ${obj.source_cad.collection}` : ""}
                        {obj.source_cad.subject ? ` / ${obj.source_cad.subject}` : ""}
                        {obj.source_cad.revision ? ` @ ${obj.source_cad.revision}` : ""}
                      </span>
                    ) : null}
                    {obj.source_cad.url ? (
                      <a href={obj.source_cad.url} target="_blank" rel="noreferrer" className="text-[10px] text-cyan-300 underline">
                        Source ↗
                      </a>
                    ) : null}
                  </div>
                  <div className="flex items-center gap-1 flex-wrap pl-1">
                    {obj.source_cad.key ? (
                      <button
                        type="button"
                        className={childBtn}
                        disabled={busyKey !== null}
                        title={`Download ${obj.source_cad.key}`}
                        onClick={() => void runAction("dl-raw", () => downloadKey(obj.source_cad!.key!))}
                      >
                        {obj.source_cad.key.split("/").pop()} {fmtMb(obj.source_cad.size)}
                      </button>
                    ) : null}
                    {obj.source_cad.adjusted_step_key ? (
                      <button
                        type="button"
                        className={childBtn}
                        disabled={busyKey !== null}
                        title={`Download ${obj.source_cad.adjusted_step_key}`}
                        onClick={() => void runAction("dl-adj", () => downloadKey(obj.source_cad!.adjusted_step_key!))}
                      >
                        {obj.source_cad.adjusted_step_key.split("/").pop()}
                      </button>
                    ) : null}
                  </div>
                </div>
              )}

              {/* 2. Partitioning Results */}
              {obj.partition && (
                <div className="flex items-center gap-1.5 flex-wrap">
                  <span className="text-[10px] uppercase tracking-wide text-gray-400">Partition</span>
                  <span className="text-gray-200">
                    {typeof obj.partition.cell_count === "number" ? `${obj.partition.cell_count} cells` : "stored"}
                    {typeof obj.partition.coverage === "number" ? ` · ${Math.round(obj.partition.coverage * 1000) / 10}%` : ""}
                  </span>
                  {obj.partition.partition_doc_key ? (
                    <button
                      type="button"
                      className={childBtn}
                      disabled={busyKey !== null}
                      onClick={() => void runAction("dl-pdoc", () => downloadKey(obj.partition!.partition_doc_key!))}
                    >
                      partition.json
                    </button>
                  ) : null}
                  {obj.partition.report_key ? (
                    <button
                      type="button"
                      className={childBtn}
                      disabled={busyKey !== null}
                      onClick={() => void runAction("dl-rep", () => downloadKey(obj.partition!.report_key!))}
                    >
                      report.json
                    </button>
                  ) : null}
                </div>
              )}

              {/* 3. Final Volume Mesh */}
              <div className="flex items-center gap-1.5 flex-wrap">
                <span className="text-[10px] uppercase tracking-wide text-gray-400">Mesh</span>
                <button
                  type="button"
                  className={childBtn}
                  disabled={busyKey !== null}
                  title={`Download ${obj.mesh.key}`}
                  onClick={() => void runAction("dl-mesh", () => downloadKey(obj.mesh.key))}
                >
                  {obj.mesh.key.split("/").pop()} {fmtMb(obj.mesh.size)}
                </button>
              </div>

              {/* 4. Solver Runs & Results */}
              {obj.runs && obj.runs.length > 0 && (
                <div className="space-y-1">
                  <div className="text-[10px] uppercase tracking-wide text-gray-400">
                    Solver Runs ({obj.runs.length})
                  </div>
                  {obj.runs.map((r) => {
                    const st0 = (r.summary as { steps?: { max_u_mm?: number }[] } | undefined)?.steps?.[0];
                    const uTxt = typeof st0?.max_u_mm === "number" ? ` · |U|=${st0.max_u_mm.toFixed(3)} mm` : "";
                    const ext = r.result_format ? `.${r.result_format}` : "";
                    return (
                      <div key={r.id} className="flex items-center gap-1 flex-wrap pl-1">
                        <span className="uppercase font-medium text-cyan-300 text-[10px]">{r.solver}</span>
                        <span className="text-[10px] text-gray-400">
                          {fmtMb(r.size_bytes)}
                          {uTxt}
                        </span>
                        {r.result_key ? (
                          <>
                            <button
                              type="button"
                              className={childBtnPrimary}
                              disabled={busyKey !== null}
                              title={`Open ${r.result_key} in FEM > Results`}
                              onClick={() => void runAction(`res-${r.id}`, () => openResultInViewer(r.result_key!))}
                            >
                              {busyKey === `res-${r.id}` ? "Opening…" : `Results ${ext}`}
                            </button>
                            <button
                              type="button"
                              className={childBtn}
                              disabled={busyKey !== null}
                              title={`Download ${r.result_key}`}
                              onClick={() => void runAction(`dl-${r.id}`, () => downloadKey(r.result_key!, r.scope))}
                            >
                              ↓
                            </button>
                          </>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          )}
        </div>
      )}
      {showDownloadModal && (
        <DownloadFeaObjectDialog
          scope={scope}
          objectKey={f.name}
          initialObject={obj}
          onClose={() => setShowDownloadModal(false)}
        />
      )}
    </li>
  );
};

export default FeaObjectRow;
