/**
 * A P&ID (DEXPI) bound to the open model -- the pure half, testable without Pyodide.
 *
 * The binding itself is core's Python (ada.cadit.dexpi.bind, run in the browser through
 * ada.topo_model.wasm_io "bind_dexpi"): it reads the file, matches the P&ID's equipment to the
 * model's by tag (or an explicit mapping), puts each bound item's nozzles on that equipment as
 * `PORTS` (placed on the model's own box) and makes a system per piping line whose two ends are
 * both bound. What it hands back is a whole document; this module turns that into the few edits
 * the builder makes (`boundDocEdits`), and reads a row's `PORTS` back for the Systems & I/O view
 * (`equipmentPorts`).
 */

import type {TypePortSummary} from "@/services/api/proceduralCatalog";
import type {BuilderCell} from "./types";

/** One P&ID equipment and the model equipment it was bound to (null: unbound). */
export interface DexpiEquipmentBinding {
  name: string;
  tag: string | null;
  dexpi_id: string | null;
  dexpi_class: string | null;
  description: string | null;
  bound_to: string | null;
  match: "mapping" | "exact" | "normalized" | null;
  ports: string[];
}

/** One P&ID line and what became of it. */
export interface DexpiLineBinding {
  name: string;
  type: string;
  status: "wired" | "unbound";
  ends: {equipment: string | null; port: string | null; site: string | null; bound_to: string | null}[];
  line_number: string | null;
  nominal_diameter: number | null;
  piping_class: string | null;
  reason: string | null;
}

/** `doc.dexpi` as the binding writes it. */
export interface DexpiBindingBlock {
  mode: "bind";
  source: string | null;
  flavour: string;
  reader_warnings: string[];
  report: {issues: {kind: string; name: string; stage: string; reason: string}[]; stats: Record<string, number>};
  mapping: Record<string, string | null>;
  binding: {
    equipment: DexpiEquipmentBinding[];
    lines: DexpiLineBinding[];
    unmatched_model_equipment: string[];
    summary: string;
  };
}

/** What wasm_io "bind_dexpi" answers. */
export interface DexpiBindResult {
  doc: {equipments?: Record<string, unknown>[]; systems?: Record<string, unknown>[]; dexpi?: DexpiBindingBlock};
  binding: DexpiBindingBlock;
}

/** The import in progress: the file (kept so a changed mapping can re-run it), the mapping the
 * user has chosen so far and the last answer. */
export interface DexpiImportState {
  fileName: string;
  /** The model it was read against: the answer applies to that model only. */
  modelId: string | null;
  bytes: Uint8Array;
  mapping: Record<string, string | null>;
  result: DexpiBindResult | null;
  busy: boolean;
  error: string | null;
}

/** A port as an equipment row's `PORTS` holds it (catalog port shape). */
export interface InstancePort {
  name: string;
  direction?: string;
  category?: string;
  position?: [number, number, number];
  direction_vector?: [number, number, number];
  nominal_diameter?: number | null;
  tag?: string | null;
  source?: string;
}

/** A row's `PORTS`, keeping only well-formed entries. */
export function instancePorts(value: unknown): InstancePort[] {
  if (!Array.isArray(value)) return [];
  return value.filter(
    (p): p is InstancePort => !!p && typeof p === "object" && typeof (p as {name?: unknown}).name === "string",
  );
}

/** An equipment's ports as the Systems & I/O view lists them: its type's, then its own (an own
 * port named like a type port replaces it, as the compiler does). `fromPid` marks a P&ID's. */
export function equipmentPorts(
  typePorts: readonly TypePortSummary[],
  own: unknown,
): (TypePortSummary & {fromPid?: boolean; nominalDiameter?: number | null})[] {
  const mine = instancePorts(own);
  const names = new Set(mine.map((p) => p.name));
  return [
    ...typePorts.filter((p) => !names.has(p.name)),
    ...mine.map((p) => ({
      name: p.name,
      direction: (String(p.direction ?? "INOUT").toUpperCase() as TypePortSummary["direction"]),
      category: (p.category ?? "process") as TypePortSummary["category"],
      position: p.position,
      direction_vector: p.direction_vector,
      fromPid: p.source === "dexpi",
      nominalDiameter: p.nominal_diameter ?? null,
    })),
  ];
}

/** One equipment cell's change: its new `PORTS` and `METADATA` (undefined removes the key). */
export interface DexpiCellEdit {
  cellId: string;
  PORTS: unknown;
  METADATA: unknown;
}

const same = (a: unknown, b: unknown): boolean => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

/** The equipment edits that turn the builder's model into the bound document: for each
 * equipment cell whose row's `PORTS` / `METADATA` differ, the new values. Cells the document
 * does not name are left alone. */
export function boundDocEdits(cells: Record<string, BuilderCell>, doc: DexpiBindResult["doc"]): DexpiCellEdit[] {
  const rows = new Map((doc.equipments ?? []).map((r) => [String(r.NAME ?? ""), r] as const));
  const out: DexpiCellEdit[] = [];
  for (const cell of Object.values(cells)) {
    if (cell.kind !== "equipment") continue;
    const row = rows.get(cell.name);
    if (!row) continue;
    const ports = row.PORTS ?? undefined;
    const meta = row.METADATA ?? undefined;
    if (same(ports, cell.params.PORTS) && same(meta, cell.params.METADATA)) continue;
    out.push({cellId: cell.id, PORTS: ports, METADATA: meta});
  }
  return out;
}

/** The mapping a re-import starts from: the choices the model's last binding recorded. */
export function initialDexpiMapping(docExtras: Record<string, unknown>): Record<string, string | null> {
  const block = docExtras.dexpi as Partial<DexpiBindingBlock> | undefined;
  const mapping = block?.mapping;
  if (!mapping || typeof mapping !== "object") return {};
  const out: Record<string, string | null> = {};
  for (const [k, v] of Object.entries(mapping)) out[k] = typeof v === "string" && v ? v : null;
  return out;
}
