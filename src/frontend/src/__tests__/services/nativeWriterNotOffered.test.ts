// The reconvert dropdowns render what the worker advertises. A worker still offers adacpp's native
// module as the browser's IFC -> STEP writer; the browser does not use it for that, so the row must
// not offer it either. Other rows keep it.
import {test} from "node:test";
import assert from "node:assert/strict";

import {normalizeSelection, serializerSchemaFor} from "../../services/conversion/serializerMatrix";

const options = [
    {
        name: "serializer",
        type: "enum",
        default: "cpp",
        enum: ["cpp", "python", "wasm"],
        runtime: {cpp: "server", python: "server", wasm: "client"},
    },
    {
        name: "tessellator",
        type: "enum",
        default: "native",
        enum: ["native", "occ", "wasm-native"],
        labels: {native: "Native", occ: "OCC", "wasm-native": "Native (WASM)"},
        enum_by: {cpp: ["native"], python: ["occ"], wasm: ["wasm-native"]},
        depends_on: "serializer",
    },
];
(globalThis as Record<string, unknown>).window = globalThis;
(globalThis as Record<string, unknown>).CONVERSION_MATRIX = [
    {from: ".ifc", to: ["step"], options: {step: options}},
    {from: ".step", to: ["ifc", "glb"], options: {ifc: options, glb: options}},
];

test("the browser's writer of IFC to STEP is Python, and of STEP to IFC the native module", () => {
    const pick = (ext: string, target: string) => {
        const schema = serializerSchemaFor(ext, target);
        assert.ok(schema);
        return normalizeSelection(schema, {serializer: "wasm", tessellator: "wasm-native"}, ext).tessellator;
    };
    assert.equal(pick(".ifc", "step"), "pyodide");
    assert.equal(pick(".step", "ifc"), "wasm-native");

    const shown = serializerSchemaFor(".ifc", "step")!.tessellator;
    assert.deepEqual(shown.enum, ["native", "occ", "pyodide"]);
    assert.equal("wasm-native" in (shown.labels ?? {}), false);
    assert.ok(shown.labels?.pyodide);
    assert.deepEqual(shown.enum_by?.cpp, ["native"]);
});

test("an extension is one with its dot and without", () => {
    const native = (ext: string, target: string) =>
        serializerSchemaFor(ext, target)!.tessellator.enum!.includes("wasm-native");
    for (const ext of ["step", ".step", "STEP"]) {
        assert.equal(native(ext, "glb"), true, `${ext} to glb`);
        assert.equal(native(ext, "ifc"), true, `${ext} to ifc`);
    }
    for (const ext of ["ifc", ".ifc"]) assert.equal(native(ext, "step"), false, ext);
    assert.deepEqual(serializerSchemaFor("step", "ifc"), serializerSchemaFor(".step", "ifc"));
});
