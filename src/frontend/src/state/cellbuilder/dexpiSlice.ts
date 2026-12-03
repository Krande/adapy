/**
 * Cellbuilder DEXPI slice: bind a P&ID to the open model.
 *
 * Owns: the import in progress (file, mapping, last answer) and applying it. Reading the file
 * never changes the model -- it shows what would be bound and wired; the user fixes the
 * mapping for anything whose tag does not match and applies, which lands as ONE undo step:
 * the bound equipment's ports, the P&ID's lines as systems, and `doc.dexpi` (what was read and
 * what became of it). The binding runs in the browser (ada.topo_model.wasm_io "bind_dexpi");
 * there is no server job for it yet. See ./dexpiImport for the pure half.
 */

import {runProceduralIo} from "@/services/compute/proceduralIo";
import {systemsFromDoc} from "./docCodec";
import {boundDocEdits, initialDexpiMapping, type DexpiBindResult, type DexpiImportState} from "./dexpiImport";
import {proceduralIoTask, runInBrowser} from "./proceduralIoSupport";
import type {CellBuilderSlice} from "./state";
import type {ProceduralDoc} from "@/services/viewerApi";

export interface DexpiSlice {
  /** The P&ID import being reviewed (null: none). */
  dexpiImport: DexpiImportState | null;
  /** Read a DEXPI file against the open model and show what it would bind (changes nothing). */
  importDexpiFile: (file: File) => Promise<void>;
  /** Bind P&ID equipment `dexpiName` to model equipment `target` (null: leave it unbound),
   * then read the file again with that mapping. */
  setDexpiMapping: (dexpiName: string, target: string | null) => Promise<void>;
  /** Apply the last answer to the model (one undo step) and close the import. */
  applyDexpiImport: () => void;
  cancelDexpiImport: () => void;
}

export const createDexpiSlice: CellBuilderSlice<DexpiSlice> = (set, get) => {
  const bind = async (state: DexpiImportState): Promise<void> => {
    set({dexpiImport: {...state, busy: true, error: null}});
    try {
      const doc = get().toDoc();
      const {value} = await runProceduralIo<DexpiBindResult>(await proceduralIoTask(get, "bind_dexpi", {doc}), {
        browser: async () => {
          // The bytes are transferred to the worker, so it gets a copy: the import keeps the
          // original to re-run when the mapping changes.
          const answer = await runInBrowser(
            "bind_dexpi",
            {doc, mapping: state.mapping, source_name: state.fileName},
            {data: state.bytes.slice()},
          );
          return JSON.parse(new TextDecoder().decode(answer)) as DexpiBindResult;
        },
        worker: async () => {
          throw new Error("P&ID import runs in the browser; there is no server job for it yet");
        },
      });
      // A newer request (another mapping change, a cancel) wins over this one.
      if (get().dexpiImport?.bytes !== state.bytes) return;
      set({dexpiImport: {...state, result: value, busy: false, error: null}});
    } catch (e) {
      if (get().dexpiImport?.bytes !== state.bytes) return;
      set({dexpiImport: {...state, busy: false, error: e instanceof Error ? e.message : String(e)}});
    }
  };

  return {
    dexpiImport: null,

    importDexpiFile: async (file) => {
      if (!get().active && Object.keys(get().cells).length === 0) return;
      const bytes = new Uint8Array(await file.arrayBuffer());
      await bind({
        fileName: file.name,
        modelId: get().active?.modelId ?? null,
        bytes,
        mapping: initialDexpiMapping(get().docExtras),
        result: null,
        busy: false,
        error: null,
      });
    },

    setDexpiMapping: async (dexpiName, target) => {
      const cur = get().dexpiImport;
      if (!cur) return;
      await bind({...cur, mapping: {...cur.mapping, [dexpiName]: target}});
    },

    applyDexpiImport: () => {
      const cur = get().dexpiImport;
      const result = cur?.result;
      if (!cur || !result) return;
      // Read against another model (one opened since): its answer does not apply here.
      if ((get().active?.modelId ?? null) !== cur.modelId) {
        set({dexpiImport: {...cur, result: null, error: "Another model was opened since; read the P&ID again"}});
        return;
      }
      const edits = boundDocEdits(get().cells, result.doc);
      get().beginTransaction();
      try {
        for (const e of edits) {
          get().setCellParam(e.cellId, "PORTS", e.PORTS);
          get().setCellParam(e.cellId, "METADATA", e.METADATA);
        }
        get().setSystems(systemsFromDoc(result.doc as ProceduralDoc));
        get().setDocExtra("dexpi", result.doc.dexpi ?? result.binding);
      } finally {
        get().endTransaction();
      }
      set({dexpiImport: null});
    },

    cancelDexpiImport: () => set({dexpiImport: null}),
  };
};
