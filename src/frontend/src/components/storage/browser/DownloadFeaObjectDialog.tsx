import React, { useEffect, useMemo, useState } from "react";

import type { ScopeUrl } from "@/services/api/client";
import {
  downloadFeaObjectBundle,
  feaObjectMeshBoundConditions,
  getFeaObject,
  type FeaObject,
  type MeshBoundCondition,
} from "@/services/simulations/feaObject";

export interface DownloadFeaObjectDialogProps {
  scope: ScopeUrl;
  objectKey: string;
  initialObject?: FeaObject | null;
  onClose: () => void;
}

function fmtSize(bytes?: number): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes <= 0) return "";
  return bytes >= 1_000_000 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

export const DownloadFeaObjectDialog: React.FC<DownloadFeaObjectDialogProps> = ({
  scope,
  objectKey,
  initialObject,
  onClose,
}) => {
  const [obj, setObj] = useState<FeaObject | null>(initialObject ?? null);
  const [serverBound, setServerBound] = useState<MeshBoundCondition[] | null>(null);
  const [loading, setLoading] = useState(!initialObject);
  const [includeMesh, setIncludeMesh] = useState(true);
  const [includeResults, setIncludeResults] = useState(true);
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    void getFeaObject(scope, objectKey)
      .then((res) => {
        if (!alive) return;
        setObj(res.object);
        setServerBound(res.mesh_bound_conditions ?? null);
      })
      .catch((err) => {
        if (!alive) return;
        setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [scope, objectKey]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !downloading) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [downloading, onClose]);

  const meshBound = useMemo(() => {
    if (serverBound) return serverBound;
    return obj ? feaObjectMeshBoundConditions(obj) : [];
  }, [obj, serverBound]);

  const showMeshWarning = !includeMesh && meshBound.length > 0;
  const runCount = obj?.runs?.length ?? 0;
  const resultsTotalBytes = useMemo(
    () => (obj?.runs ?? []).reduce((acc, r) => acc + (typeof r.size_bytes === "number" ? r.size_bytes : 0), 0),
    [obj],
  );
  const filename = objectKey.split("/").pop() || "analysis.adafea";

  const handleDownload = async () => {
    setDownloading(true);
    setError(null);
    try {
      await downloadFeaObjectBundle(scope, objectKey, { includeMesh, includeResults });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setDownloading(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
      onClick={() => {
        if (!downloading) onClose();
      }}
      data-testid="download-adafea-dialog"
    >
      <div
        className="w-full max-w-md rounded-lg border border-gray-700 bg-gray-900 text-gray-100 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-gray-800 px-4 py-3">
          <div className="min-w-0">
            <h3 className="text-sm font-semibold text-white truncate">Download self-contained .adafea</h3>
            <p className="text-[11px] font-mono text-cyan-300 truncate" title={objectKey}>
              {filename}
            </p>
          </div>
          <button
            type="button"
            disabled={downloading}
            onClick={onClose}
            className="rounded px-1.5 py-0.5 text-gray-400 hover:bg-gray-800 hover:text-white disabled:opacity-40"
            aria-label="Close"
          >
            ✕
          </button>
        </div>

        <div className="space-y-3 px-4 py-3 text-xs">
          {loading ? (
            <div className="text-gray-400 italic">Loading FEA object metadata…</div>
          ) : null}

          <div className="rounded border border-gray-800 bg-gray-950/60 px-3 py-2 text-[11px] text-gray-300 space-y-0.5">
            <div className="font-medium text-gray-200">Always included</div>
            <div>• Original &amp; adjusted CAD geometry, partition settings, excludes &amp; topology</div>
            <div>• FEA setup (all loads, boundary conditions, couplings, load cases &amp; materials)</div>
          </div>

          <div className="space-y-2">
            <label className="flex items-start gap-2 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={includeMesh}
                disabled={downloading}
                onChange={(e) => setIncludeMesh(e.target.checked)}
                className="mt-0.5 accent-cyan-500"
                data-testid="adafea-toggle-mesh"
              />
              <span className="flex-1">
                <span className="font-medium text-gray-100">Include mesh</span>
                {obj?.mesh.size ? <span className="ml-1.5 text-gray-400">({fmtSize(obj.mesh.size)})</span> : null}
                <span className="block text-[11px] text-gray-400">
                  Embeds volume mesh ({obj?.mesh.key.split("/").pop() || "mesh.vol.bin"}) so the exact mesh and any
                  mesh-referenced BCs/loads are immediately available.
                </span>
              </span>
            </label>

            <label className="flex items-start gap-2 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={includeResults}
                disabled={downloading}
                onChange={(e) => setIncludeResults(e.target.checked)}
                className="mt-0.5 accent-cyan-500"
                data-testid="adafea-toggle-results"
              />
              <span className="flex-1">
                <span className="font-medium text-gray-100">Include solver results</span>
                {runCount > 0 ? (
                  <span className="ml-1.5 text-gray-400">
                    ({runCount} run{runCount === 1 ? "" : "s"}
                    {resultsTotalBytes > 0 ? `, ${fmtSize(resultsTotalBytes)}` : ""})
                  </span>
                ) : (
                  <span className="ml-1.5 text-gray-500">(no runs attached)</span>
                )}
                <span className="block text-[11px] text-gray-400">
                  Embeds solver result files (.odb / .rmed / .sin) and exported decks.
                </span>
              </span>
            </label>
          </div>

          {showMeshWarning && (
            <div
              className="rounded border border-amber-600/80 bg-amber-950/60 px-3 py-2 text-[11px] text-amber-200 space-y-1"
              role="alert"
              data-testid="adafea-mesh-bound-warning"
            >
              <div className="font-semibold text-amber-100">
                Warning: {meshBound.length} FEA condition{meshBound.length === 1 ? "" : "s"} applied directly to the mesh
              </div>
              <div>
                Excluding the mesh means node/element-based conditions cannot be restored directly without re-meshing
                and re-assigning them:
              </div>
              <ul className="list-disc pl-4 space-y-0.5 text-amber-100/90">
                {meshBound.slice(0, 6).map((c, idx) => (
                  <li key={`${c.category}-${c.name}-${idx}`}>
                    <span className="font-medium">{c.category}</span> &ldquo;{c.name}&rdquo; ({c.detail})
                  </li>
                ))}
                {meshBound.length > 6 ? <li>…and {meshBound.length - 6} more</li> : null}
              </ul>
            </div>
          )}

          {error && (
            <div className="rounded border border-red-700/80 bg-red-950/60 px-3 py-2 text-[11px] text-red-200 break-words">
              {error}
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-gray-800 px-4 py-2.5">
          <button
            type="button"
            disabled={downloading}
            onClick={onClose}
            className="rounded border border-gray-700 bg-gray-800 px-3 py-1 text-xs text-gray-200 hover:bg-gray-700 disabled:opacity-40"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={downloading || loading}
            onClick={() => void handleDownload()}
            className="rounded border border-cyan-500 bg-cyan-700 px-3 py-1 text-xs font-medium text-white hover:bg-cyan-600 disabled:opacity-40"
            data-testid="adafea-confirm-download"
          >
            {downloading ? "Packaging…" : "Download .adafea"}
          </button>
        </div>
      </div>
    </div>
  );
};

export default DownloadFeaObjectDialog;
