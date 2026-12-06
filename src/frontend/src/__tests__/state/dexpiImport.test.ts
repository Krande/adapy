// A P&ID bound to the open model (state/cellbuilder/dexpiImport + docCodec): an equipment row's
// own PORTS shown beside its type's, the bound document turned into the builder's few edits, a
// system row's line size and provenance surviving a load/commit, and the binding routed to the
// browser whatever engine compiles the model.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

// Modules below persist preferences to localStorage; a bare node process has none.
const memory = new Map<string, string>();
(globalThis as unknown as { localStorage: Storage }).localStorage = {
  getItem: (k: string) => (memory.has(k) ? (memory.get(k) as string) : null),
  setItem: (k: string, v: string) => void memory.set(k, String(v)),
  removeItem: (k: string) => void memory.delete(k),
  clear: () => memory.clear(),
  key: () => null,
  get length() {
    return memory.size;
  },
} as Storage;

const { boundDocEdits, equipmentPorts, initialDexpiMapping, instancePorts } = await import(
  "@/state/cellbuilder/dexpiImport"
);
const { systemToDoc, systemsFromDoc } = await import("@/state/cellbuilder/docCodec");
const { proceduralIoRoute } = await import("@/services/compute/proceduralIo");

import type { BuilderCell } from "@/state/cellbuilder/types";
import type { ProceduralDoc } from "@/services/viewerApi";

const cell = (id: string, name: string, params: Record<string, unknown> = {}): BuilderCell =>
  ({ id, name, kind: "equipment", origin: [0, 0, 0], size: [1, 1, 1], params }) as BuilderCell;

const TYPE_PORTS = [
  { name: "intake", direction: "IN" as const, category: "process" as const },
  { name: "power", direction: "IN" as const, category: "electrical" as const },
];
const PID_PORTS = [
  { name: "s", direction: "IN", category: "process", nominal_diameter: 0.1, source: "dexpi" },
  { name: "power", direction: "OUT", category: "electrical" },
];

describe("equipmentPorts", () => {
  it("lists the type's ports then the row's own, an own port replacing a type port of its name", () => {
    const ports = equipmentPorts(TYPE_PORTS, PID_PORTS);
    assert.deepEqual(
      ports.map((p) => [p.name, p.direction, !!p.fromPid]),
      [
        ["intake", "IN", false],
        ["s", "IN", true],
        ["power", "OUT", false],
      ],
    );
    assert.equal(ports[1].nominalDiameter, 0.1);
  });

  it("ignores a PORTS value that is not a list of named ports", () => {
    assert.deepEqual(instancePorts("nope"), []);
    assert.deepEqual(instancePorts([{ position: [0, 0, 0] }, null, { name: "a" }]), [{ name: "a" }]);
    assert.deepEqual(equipmentPorts(TYPE_PORTS, undefined).map((p) => p.name), ["intake", "power"]);
  });
});

describe("boundDocEdits", () => {
  it("edits only the equipment whose ports or metadata the binding changed", () => {
    const cells = {
      a: cell("a", "Pump"),
      b: cell("b", "Tank", { PORTS: [{ name: "n1" }], METADATA: { dexpi: { tag: "Tank" } } }),
      c: cell("c", "Switchboard", { PORTS: [{ name: "old", source: "dexpi" }] }),
      d: { ...cell("d", "Workshop"), kind: "cell" } as BuilderCell,
    };
    const edits = boundDocEdits(cells, {
      equipments: [
        { NAME: "Pump", PORTS: [{ name: "s" }], METADATA: { dexpi: { tag: "Pump" } } },
        { NAME: "Tank", PORTS: [{ name: "n1" }], METADATA: { dexpi: { tag: "Tank" } } },
        { NAME: "Switchboard" },
        { NAME: "Gone", PORTS: [{ name: "x" }] },
      ],
    });
    assert.deepEqual(edits, [
      { cellId: "a", PORTS: [{ name: "s" }], METADATA: { dexpi: { tag: "Pump" } } },
      { cellId: "c", PORTS: undefined, METADATA: undefined },
    ]);
  });
});

describe("initialDexpiMapping", () => {
  it("starts a re-import from the choices the last binding recorded", () => {
    assert.deepEqual(initialDexpiMapping({ dexpi: { mapping: { Tank: "T-900", Pump: null, X: "" } } }), {
      Tank: "T-900",
      Pump: null,
      X: null,
    });
    assert.deepEqual(initialDexpiMapping({}), {});
  });
});

describe("system rows round-trip", () => {
  it("keeps NOMINAL_DIAMETER and the keys the builder does not edit", () => {
    const row = {
      NAME: "100/1",
      TYPE: "piping",
      MEDIUM: "PW",
      NOMINAL_DIAMETER: 0.1,
      CONNECTIONS: [
        { EQUIPMENT: "Tank", PORT: "n1" },
        { EQUIPMENT: "Pump", PORT: "s" },
      ],
      METADATA: { dexpi: { line_number: "100" } },
      STRUCTURE_NAME: "S1",
    };
    const [sys] = Object.values(systemsFromDoc({ systems: [row] } as unknown as ProceduralDoc));
    assert.equal(sys.nominalDiameter, 0.1);
    assert.deepEqual(sys.extras, { METADATA: { dexpi: { line_number: "100" } }, STRUCTURE_NAME: "S1" });
    assert.deepEqual(systemToDoc(sys), row);
  });

  it("writes a plain system exactly as before (same keys, same order)", () => {
    const [sys] = Object.values(
      systemsFromDoc({
        systems: [{ NAME: "P", TYPE: "piping", CONNECTIONS: [{ EQUIPMENT: "A", PORT: "x" }] }],
      } as unknown as ProceduralDoc),
    );
    assert.deepEqual(Object.keys(systemToDoc(sys)), ["NAME", "TYPE", "MEDIUM", "CONNECTIONS"]);
  });
});

describe("bind_dexpi routing", () => {
  it("runs in the browser whatever engine compiles the model", () => {
    const manifest = { plugins: {} };
    for (const slug of [null, "adapy-default", "plugin-engine"]) {
      assert.deepEqual(
        proceduralIoRoute({ action: "bind_dexpi", slug, engines: [], manifest }),
        { kind: "browser", engine: null, engineId: null },
      );
    }
  });
});
