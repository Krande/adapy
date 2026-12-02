// Which STEP reader the browser's loaders use, under real pyodide with the ada-cpp wasm wheel and
// the adapy pyodide wheel installed as the browser worker installs them.
//
// Checks:
//   - the wasm wheel carries adacpp's streaming C++ STEP parser (adacpp.cad.StepNgeomStream), and
//     adapy sees it (native_adacpp_step_available);
//   - both browser loaders -- the conversion dispatcher (ada.cadit.wasm_convert) and the shared
//     source loader the browser's core jobs use (ada_load._load_with_ada) -- read STEP through
//     that parser, with reader "kernel_free", and never reach the whole-file OCC/OCAF reader;
//   - a conversion that loads the model (STEP -> Genie XML through wasm_convert.run) reads it
//     through that parser too, and STEP -> GLB (adacpp's own native leg) still writes a GLB.
//
//   node test_pyodide_step_reader.js
//
// Wheels: $ADACPP_WHEEL and $ADAPY_WHEEL, as in test_pyodide_genie_curved_shell.js.

const fs = require("fs");
const path = require("path");
const {loadPyodide} = require("pyodide");

const REPO = path.resolve(__dirname, "..", "..", "..");
const FIXTURE = path.join(REPO, "files", "step_files", "as1-oc-214.stp");

function resolveWheel(envVar, dir, label) {
    const explicit = process.env[envVar];
    if (explicit) {
        if (!fs.existsSync(explicit)) throw new Error(`${envVar}=${explicit} does not exist`);
        return explicit;
    }
    if (!fs.existsSync(dir)) throw new Error(`No ${dir} for ${label}; build the wheel first or set ${envVar}`);
    const wheels = fs.readdirSync(dir).filter((f) => f.endsWith(".whl")).sort();
    if (!wheels.length) throw new Error(`No .whl in ${dir} for ${label}`);
    return path.join(dir, wheels[wheels.length - 1]);
}

const CHECK = `
import json, sys
import adacpp
import ada
import ada.cad.doc as doc
from ada.cadit import wasm_convert
from ada.cadit.step.read import native_reader
from ada.cadit.step.read.runtime import runtime_step_reader
from ada.comms.rest.converters.ada_load import _load_with_ada
import pathlib

out = {"platform": sys.platform}
out["has_StepNgeomStream"] = hasattr(adacpp.cad, "StepNgeomStream")
out["native_available"] = native_reader.native_adacpp_step_available()
out["runtime_reader"] = runtime_step_reader()
out["native_solids"] = sum(1 for _ in adacpp.cad.StepNgeomStream("/in/model.stp"))

def _forbidden(*_a, **_k):
    raise AssertionError("reached the whole-file OCC/OCAF reader")

doc.active_doc_backend = _forbidden

native_calls = []
_real_blobs = native_reader.native_stream_read_step_blobs

def _spy(p):
    native_calls.append(str(p))
    yield from _real_blobs(p)

native_reader.native_stream_read_step_blobs = _spy

def _n_shapes(a):
    return sum(len(p.shapes) for p in a.get_all_parts_in_assembly(include_self=True))

out["dispatcher_shapes"] = _n_shapes(wasm_convert._load_assembly("step", "/in/model.stp"))
out["dispatcher_native"] = len(native_calls)
native_calls.clear()
out["loader_shapes"] = _n_shapes(_load_with_ada(pathlib.Path("/in/model.stp"), ".stp"))
out["loader_native"] = len(native_calls)
native_calls.clear()
xml = wasm_convert.run("step", "stp", "xml", "/in/model.stp")
out["xml_bytes"] = len(xml)
out["xml_native"] = len(native_calls)
glb = wasm_convert.run("step", "stp", "glb", "/in/model.stp")
out["glb_magic"] = bytes(glb[:4]).decode("latin1")
out["glb_bytes"] = len(glb)
json.dumps(out)
`;

(async () => {
    const adacppWheel = resolveWheel("ADACPP_WHEEL", path.resolve(REPO, "..", "adacpp", "dist"), "adacpp");
    const adapyWheel = resolveWheel("ADAPY_WHEEL", path.join(REPO, "dist_pyodide"), "adapy");
    console.log(`adacpp wheel: ${adacppWheel}`);
    console.log(`adapy  wheel: ${adapyWheel}`);

    const py = await loadPyodide();
    py.FS.mkdirTree("/dist");
    py.FS.mkdirTree("/in");
    for (const w of [adacppWheel, adapyWheel]) py.FS.writeFile("/dist/" + path.basename(w), fs.readFileSync(w));
    py.FS.writeFile("/in/model.stp", fs.readFileSync(FIXTURE));

    // The worker's core stack (pyodide_worker.js), then the wheels without their (undeclared) deps.
    await py.loadPackage(["micropip", "numpy", "Pillow", "pydantic", "sqlite3"]);
    const mp = py.pyimport("micropip");
    await mp.install(["trimesh", "pyquaternion"]);
    for (const w of [adacppWheel, adapyWheel]) await mp.install("emfs:/dist/" + path.basename(w), false);

    const r = JSON.parse(py.runPython(CHECK));
    console.log(JSON.stringify(r, null, 2));

    const failures = [];
    const check = (label, ok) => {
        console.log(`${ok ? "PASS" : "FAIL"} ${label}`);
        if (!ok) failures.push(label);
    };
    check("running under emscripten", r.platform === "emscripten");
    check("adacpp.cad.StepNgeomStream is bound in the wasm wheel", r.has_StepNgeomStream === true);
    check("adapy sees the native STEP parser", r.native_available === true);
    check("the browser's STEP reader is kernel_free", r.runtime_reader === "kernel_free");
    check("the native parser yields solids", r.native_solids > 0);
    check("wasm_convert reads STEP through the native parser", r.dispatcher_native === 1);
    check("_load_with_ada reads STEP through the native parser", r.loader_native === 1);
    check("both loaders read the same solids", r.dispatcher_shapes === r.native_solids && r.loader_shapes === r.native_solids);
    check("STEP -> XML reads the model through the native parser", r.xml_bytes > 0 && r.xml_native === 1);
    check("STEP -> GLB writes a GLB", r.glb_magic === "glTF");
    if (failures.length) throw new Error(`${failures.length} check(s) failed`);
})().catch((e) => {
    console.error(e);
    process.exit(1);
});
