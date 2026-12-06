/**
 * The P&ID (DEXPI) import, in the Systems tab.
 *
 * Owns: picking a DEXPI file, reviewing what it binds -- each P&ID equipment and the model
 * equipment it is bound to (a dropdown to bind what the tags do not match), each line wired or
 * unbound with the reason -- and applying it. Reading the file changes nothing; Apply is one
 * undo step. The model's last binding is summarised when no import is open.
 */

import React from "react";

import {useCellBuilderStore} from "@/state/cellBuilderStore";
import type {DexpiBindingBlock} from "@/state/cellbuilder/dexpiImport";
import {inputCls, isReadOnly} from "./chrome";

const dn = (m: number | null | undefined): string => (m ? `DN ${Math.round(m * 1000)}` : "");

export const DexpiImportPanel: React.FC = () => {
  const s = useCellBuilderStore();
  const fileRef = React.useRef<HTMLInputElement>(null);
  const imp = s.dexpiImport;
  const last = s.docExtras.dexpi as DexpiBindingBlock | undefined;
  const modelEquipment = Object.values(s.cells)
    .filter((c) => c.kind === "equipment")
    .map((c) => c.name)
    .sort();

  if (isReadOnly(s)) return null;
  const binding = imp?.result?.binding.binding;

  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center gap-1 flex-wrap">
        <button
          className="px-1.5 py-0.5 rounded-sm bg-gray-700 text-gray-200 hover:bg-gray-600 disabled:opacity-40"
          disabled={!!imp?.busy}
          title="Bind a P&ID (DEXPI / Proteus XML) to this model: its nozzles become equipment ports and its piping lines systems, routed on compile"
          onClick={() => fileRef.current?.click()}
        >
          Import P&ID (DEXPI)…
        </button>
        <input
          ref={fileRef}
          type="file"
          accept=".xml,.dexpi,application/xml,text/xml"
          aria-label="DEXPI file"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0];
            e.target.value = "";
            if (f) void s.importDexpiFile(f);
          }}
        />
        {!imp && last?.binding && (
          <span className="text-gray-400 truncate" title={last.source ?? undefined}>
            P&ID {last.source ?? ""}: {last.binding.summary}
          </span>
        )}
      </div>
      {imp && (
        <div role="dialog" aria-label="P&ID import" className="rounded-sm border border-sky-700/60 p-1 flex flex-col gap-1">
          <div className="flex items-center gap-1">
            <span className="font-semibold truncate">{imp.fileName}</span>
            {imp.busy && <span className="text-gray-400">reading…</span>}
            {binding && <span className="ml-auto text-gray-300">{binding.summary}</span>}
          </div>
          {imp.error && <div className="text-red-300 break-words">{imp.error}</div>}
          {binding && (
            <>
              <div className="text-gray-400">Equipment</div>
              {binding.equipment.map((eq) => (
                <div key={eq.name} className="flex items-center gap-1 pl-2">
                  <span className={"truncate " + (eq.bound_to ? "" : "text-amber-300")} title={eq.dexpi_class ?? undefined}>
                    {eq.name}
                  </span>
                  <span className="text-gray-500 truncate">{eq.dexpi_class}</span>
                  <span className="text-gray-400">→</span>
                  <select
                    className={`${inputCls} ml-auto`}
                    aria-label={`Bind ${eq.name}`}
                    value={eq.bound_to ?? ""}
                    disabled={imp.busy}
                    onChange={(e) => void s.setDexpiMapping(eq.name, e.target.value || null)}
                  >
                    <option value="">— not bound —</option>
                    {modelEquipment.map((n) => (
                      <option key={n} value={n}>
                        {n}
                      </option>
                    ))}
                  </select>
                </div>
              ))}
              <div className="text-gray-400">Lines</div>
              {binding.lines.length === 0 && <div className="italic text-gray-500 pl-2">No piping lines.</div>}
              {binding.lines.map((line) => (
                <div key={line.name} className="flex flex-col pl-2">
                  <div className="flex items-center gap-1">
                    <span
                      className={
                        "inline-block w-2 h-2 rounded-full " + (line.status === "wired" ? "bg-emerald-400" : "bg-amber-400")
                      }
                    />
                    <span className="truncate">{line.name}</span>
                    <span className="text-gray-500">{dn(line.nominal_diameter)}</span>
                    <span className="ml-auto text-gray-400 truncate">
                      {line.ends.map((e) => (e.site ? `⌗${e.site}` : `${e.equipment}.${e.port}`)).join(" → ")}
                    </span>
                  </div>
                  {line.reason && <span className="text-amber-300/90 pl-3 break-words">{line.reason}</span>}
                </div>
              ))}
              {binding.unmatched_model_equipment.length > 0 && (
                <div className="text-gray-500">Not on the P&ID: {binding.unmatched_model_equipment.join(", ")}</div>
              )}
            </>
          )}
          <div className="flex items-center gap-1 justify-end">
            <button
              className="px-1.5 py-0.5 rounded-sm bg-gray-700 text-gray-200 hover:bg-gray-600"
              onClick={() => s.cancelDexpiImport()}
            >
              Cancel
            </button>
            <button
              className="px-1.5 py-0.5 rounded-sm bg-sky-700 text-white hover:bg-sky-600 disabled:opacity-40"
              disabled={!imp.result || imp.busy}
              title="Put the bound nozzles on the equipment and add the wired lines as systems (one undo step)"
              onClick={() => s.applyDexpiImport()}
            >
              Apply P&ID
            </button>
          </div>
        </div>
      )}
    </div>
  );
};
