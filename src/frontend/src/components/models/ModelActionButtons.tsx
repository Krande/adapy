// The selected model's plugin action buttons (plugin API 1.46.0): one per action, disabled with the
// plugin's reason shown beside it and as its tooltip. No scene and no server here: ModelActionsBar
// feeds it.

import React from "react";

import type { ModelActionState } from "@/services/api/modelActions";

/** The buttons alone: one per action, disabled with its reason shown beside it. */
export const ModelActionButtons: React.FC<{
  actions: ModelActionState[];
  busy: string | null;
  stage?: string | null;
  showLast?: boolean;
  onRun: (a: ModelActionState) => void;
  onOpenReport: (key: string) => void;
}> = ({ actions, busy, stage = null, showLast = true, onRun, onOpenReport }) => (
      <div className="flex flex-wrap items-center gap-2 px-2 py-1.5 border-t border-gray-700">
        {actions.map((a) => (
          <div key={`${a.plugin_id}:${a.id}`} className="flex items-center gap-1.5 min-w-0">
            <button
              type="button"
              className="px-2 py-0.5 text-xs rounded-sm bg-blue-700 hover:bg-blue-600 disabled:bg-gray-700 disabled:text-gray-400 disabled:cursor-not-allowed"
              disabled={!a.enabled || busy !== null}
              title={a.enabled ? (a.title ?? a.label) : (a.reason ?? "")}
              data-model-action={a.id}
              data-enabled={a.enabled ? "true" : "false"}
              onClick={() => onRun(a)}
            >
              {busy === a.id ? `${a.label}...` : a.label}
            </button>
            {!a.enabled && a.reason && (
              <span className="text-[11px] text-gray-400 truncate" data-model-action-reason={a.id}>
                {a.reason}
              </span>
            )}
            {a.reports.length > 0 && showLast && (
              <button
                type="button"
                className="text-[11px] underline text-blue-300"
                onClick={() => onOpenReport(a.reports[0])}
                data-model-action-last={a.id}
              >
                last result
              </button>
            )}
          </div>
        ))}
        {stage && <span className="text-[11px] text-gray-400">{stage}</span>}
      </div>
);

