"""Without a CAD kernel: what needs no geometry works, the rest stops with one message.

Building a model, writing and reading IFC, and writing default STEP need neither adacpp nor
pythonocc. A solid, a GLB of beams and plates, the B-rep STEP writer, Genie XML and a mesh do:
they raise the same ImportError, which says what to install, instead of leaving every object out
one by one.

The first test asks a fresh interpreter that cannot import either package. It costs seconds to start,
so it answers for all of these at once; the rest run here, with stand-ins for the two backends.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import subprocess
import sys
import textwrap

import pytest
import trimesh

import ada
import ada.cad
from ada.cad import registry
from ada.geom import Geometry
from ada.geom.curves import PolyLine
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.geom.surfaces import (
    AdvancedFace,
    FaceBound,
    Plane,
    PolyLoop,
    TriangulatedFaceSet,
)
from ada.visit.colors import Color

MESSAGE = "Geometry needs the adacpp CAD kernel: install the conda-forge package `ada-cpp`."

_WITHOUT_KERNEL = """
import json, pathlib, sys

class _NoKernel:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("adacpp", "OCC"):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None

sys.meta_path.insert(0, _NoKernel())

import ada

out = pathlib.Path(sys.argv[1])
beam = ada.Beam("bm", (0, 0, 0), (1, 0, 0), "IPE300")
plate = ada.Plate("pl", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01)
part = ada.Part("p") / [beam, plate]
model = ada.Assembly("a") / part

model.to_ifc(out / "model.ifc")
back = ada.from_ifc(out / "model.ifc")
bm, pl = back.get_by_name("bm"), back.get_by_name("pl")
step_stats = model.to_stp(out / "model.stp")
result = {"read": [bm.name, bm.section.name, pl.name, pl.t], "step": step_stats, "raised": {}}

for name, call in {
    "beam solid": beam.solid_occ,
    "plate solid": plate.solid_occ,
    "glb": lambda: model.to_gltf(out / "model.glb"),
    "step occ": lambda: model.to_stp(out / "model_occ.stp", writer="occ"),
    "genie xml": lambda: model.to_genie_xml(out / "model.xml"),
    "mesh": lambda: part.to_fem_obj(0.5),
}.items():
    try:
        call()
        result["raised"][name] = None
    except ImportError as e:
        result["raised"][name] = str(e)
result["files"] = sorted(p.name for p in out.iterdir())
print(json.dumps(result))
"""


def test_model_and_ifc_work_without_a_kernel_and_the_rest_says_what_is_missing(tmp_path):
    src = pathlib.Path(ada.__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items() if k not in ("ADAPY_CAD_BACKEND", "ADAPY_DOC_BACKEND")}
    env["PYTHONPATH"] = os.pathsep.join([str(src), env.get("PYTHONPATH", "")])
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(_WITHOUT_KERNEL), str(tmp_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    result = json.loads(done.stdout.strip().splitlines()[-1])

    assert result["read"] == ["bm", "IPE300", "pl", pytest.approx(0.01)]
    assert result["step"] == {"emitted": 2, "skipped": 0, "writer": "stream"}
    cases = ("beam solid", "plate solid", "glb", "step occ", "genie xml", "mesh")
    assert result["raised"] == dict.fromkeys(cases, MESSAGE)
    assert result["files"] == ["model.ifc", "model.stp"]


class _NoPythonOcc:
    def __init__(self):
        raise ModuleNotFoundError("No module named 'OCC'", name="OCC")


class _PythonOcc:
    name = "stand-in"


@pytest.fixture
def fresh_selection(monkeypatch):
    """No backend chosen yet, none asked for, and none of what a test chooses is kept."""
    for var in ("ADAPY_CAD_BACKEND", "ADAPY_DOC_BACKEND", "ADA_GLB_WRITER", "ADA_STREAM_TESS_PIPELINE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("ada.cad._ACTIVE_BACKEND", None)
    monkeypatch.setattr("ada.cad._SCOPED_BACKENDS", {})
    monkeypatch.setattr("ada.cad._BODY_BACKENDS", {})
    monkeypatch.setattr("ada.cad.doc._ACTIVE_DOC_BACKEND", None)
    monkeypatch.setattr("ada.cad.adacpp_caps._CACHED_CAPS", None)
    # "Is it installed?" is remembered for the process: ask again here, and leave the answer behind.
    monkeypatch.setattr("ada.cad.registry._module_available", registry._module_available.__wrapped__)
    return monkeypatch


def _hide_adacpp(monkeypatch):
    for name in [m for m in sys.modules if m.split(".")[0] == "adacpp"]:
        monkeypatch.delitem(sys.modules, name)


def _pythonocc_is(monkeypatch, backend):
    monkeypatch.setattr("ada.occ.backend.OccBackend", backend)
    monkeypatch.setattr("ada.occ.doc_backend.OccDocBackend", backend)


@pytest.fixture
def no_adacpp(fresh_selection):
    _hide_adacpp(fresh_selection)
    fresh_selection.setitem(sys.modules, "adacpp", None)  # the import system's "not there"
    return fresh_selection


@pytest.fixture
def no_kernel(no_adacpp):
    _pythonocc_is(no_adacpp, _NoPythonOcc)
    no_adacpp.setattr("ada.cad.registry._module_available", lambda name: False)
    return no_adacpp


@pytest.fixture
def broken_adacpp(fresh_selection, tmp_path):
    """adacpp is installed, but a library it links to is not; pythonocc is not installed."""
    package = tmp_path / "site" / "adacpp"
    package.mkdir(parents=True)
    reason = "libnotthere.so.1: cannot open shared object file"
    (package / "__init__.py").write_text(f"raise ImportError({reason!r})\n")
    _hide_adacpp(fresh_selection)
    fresh_selection.syspath_prepend(str(package.parent))
    _pythonocc_is(fresh_selection, _NoPythonOcc)
    return reason


def _select_doc_backend():
    from ada.cad.doc import select_doc_backend

    return select_doc_backend()


SELECTORS = pytest.mark.parametrize("select", [ada.cad.select_backend, _select_doc_backend], ids=["cad", "document"])


def _ask_for(monkeypatch, backend: str):
    monkeypatch.setenv("ADAPY_CAD_BACKEND", backend)
    monkeypatch.setenv("ADAPY_DOC_BACKEND", backend)


@SELECTORS
@pytest.mark.parametrize("asked", [None, "adacpp"])
def test_no_kernel_is_one_error(no_kernel, select, asked):
    from ada.cad.no_kernel import NoCadKernelError

    if asked is not None:
        _ask_for(no_kernel, asked)
    with pytest.raises(NoCadKernelError) as raised:
        select()
    assert str(raised.value) == MESSAGE


@SELECTORS
@pytest.mark.skipif(ada.cad.backend_available(ada.cad.CadBackendName.OCC), reason="pythonocc is installed")
def test_no_kernel_is_the_same_error_where_pythonocc_is_asked_for(no_adacpp, select):
    _ask_for(no_adacpp, "occ")
    with pytest.raises(ImportError) as raised:
        select()
    assert str(raised.value) == MESSAGE


@SELECTORS
def test_an_adacpp_that_does_not_load_tells_its_own_reason(broken_adacpp, select):
    with pytest.raises(ImportError) as raised:
        select()
    assert str(raised.value) == f"{MESSAGE} adacpp is installed here, but failed to load: {broken_adacpp}"


@SELECTORS
def test_pythonocc_alone_is_still_selected(no_adacpp, select):
    _pythonocc_is(no_adacpp, _PythonOcc)
    assert isinstance(select(), _PythonOcc)


def _curved_plate() -> ada.PlateCurved:
    corners = [Point(0, 0, 0), Point(1, 0, 0), Point(1, 1, 0), Point(0, 1, 0)]
    plane = Plane(Axis2Placement3D(Point(0, 0, 0), Direction(0, 0, 1), Direction(1, 0, 0)))
    face = AdvancedFace(bounds=[FaceBound(PolyLoop(corners), True)], face_surface=plane, same_sense=True)
    plate = ada.PlateCurved("curved", Geometry("curved", face), 0.01)
    plate._flat_fallback_pts = [tuple(p) for p in corners]
    return plate


OBJECTS = {
    "beam": lambda: ada.Beam("bm", (0, 0, 0), (1, 0, 0), "IPE300"),
    "plate": lambda: ada.Plate("pl", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01),
    "curved plate": _curved_plate,
    "primitive": lambda: ada.PrimBox("box", (0, 0, 0), (1, 1, 1)),
}


@pytest.mark.parametrize("make", OBJECTS.values(), ids=OBJECTS)
@pytest.mark.parametrize("writer", [None, "python"])
def test_glb_of_a_body_stops_and_leaves_no_file(no_kernel, tmp_path, make, writer):
    model = ada.Assembly("a") / (ada.Part("p") / [make()])
    with pytest.raises(ImportError, match="Geometry needs the adacpp CAD kernel"):
        model.to_gltf(tmp_path / "model.glb", writer=writer)
    assert list(tmp_path.iterdir()) == []


def test_glb_stops_where_adacpp_does_not_load(broken_adacpp, tmp_path):
    model = ada.Assembly("a") / (ada.Part("p") / [OBJECTS["beam"]()])
    with pytest.raises(ImportError, match=broken_adacpp):
        model.to_gltf(tmp_path / "model.glb")
    assert not (tmp_path / "model.glb").exists()


def test_show_stops_instead_of_trying_the_static_page(no_kernel):
    from ada.visit.renderer_manager import RendererManager

    no_kernel.setattr("ada.visit.local_runtime.resolve_runtime", lambda runtime: "local")
    no_kernel.setattr(RendererManager, "is_in_notebook", lambda self: False)
    no_kernel.setattr(RendererManager, "_serve_static", lambda *a, **k: pytest.fail("served a page"))
    no_kernel.setattr("ada.visit.local_runtime.show_glb", lambda *a, **k: pytest.fail("showed a GLB"))
    warned = []
    no_kernel.setattr("ada.config.logger.warning", lambda msg, *a: warned.append(msg))
    with pytest.raises(ImportError, match="Geometry needs the adacpp CAD kernel"):
        (ada.Assembly("a") / (ada.Part("p") / [OBJECTS["beam"]()])).show()
    assert not [m for m in warned if "static page" in m]


def _streamed_glb(step_file) -> bytes:
    from ada.visit.scene_converter import SceneConverter
    from ada.visit.scene_handling.scene_from_step_stream import StepStreamSource

    return SceneConverter(source=StepStreamSource(step_file)).build_glb()


def test_streamed_step_file_stops(tmp_path, request):
    (ada.Assembly("a") / (ada.Part("p") / [OBJECTS["primitive"]()])).to_stp(tmp_path / "model.stp")
    request.getfixturevalue("no_kernel")
    with pytest.raises(ImportError, match="Geometry needs the adacpp CAD kernel"):
        _streamed_glb(tmp_path / "model.stp")


def _mesh():
    face = TriangulatedFaceSet([Point(0, 0, 0), Point(1, 0, 0), Point(0, 1, 0)], [], [1, 2, 3])
    return ada.Part("p") / [ada.Shape("mesh", Geometry("mesh", face))]


def _line():
    curve = PolyLine([Point(0, 0, 0), Point(1, 0, 0)])
    return ada.Part("p") / [ada.Shape("line", Geometry("line", curve, Color(1, 0, 0)))]


def _fe_mesh():
    part = ada.Part("p")
    nodes = [part.fem.nodes.add(ada.Node(p, i + 1)) for i, p in enumerate([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)])]
    part.fem.add_elem(ada.fem.Elem(1, nodes, "QUAD"))
    return part


@pytest.mark.parametrize("make", [_mesh, _line, _fe_mesh])
def test_what_needs_no_kernel_is_still_drawn(no_kernel, make):
    glb = io.BytesIO()
    (ada.Assembly("a") / make()).to_gltf(glb)
    scene = trimesh.load(io.BytesIO(glb.getvalue()), file_type="glb")
    assert scene.geometry
    assert scene.extents[:2].max() == pytest.approx(1.0)


def test_a_model_with_nothing_to_draw_is_still_an_empty_glb(no_kernel):
    from ada.visit.glb_export import EMPTY_GLB

    glb = io.BytesIO()
    (ada.Assembly("a") / ada.Part("p")).to_gltf(glb)
    assert glb.getvalue() == EMPTY_GLB
