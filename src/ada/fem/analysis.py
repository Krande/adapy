"""The ADA Studio FEA object: a finite element mesh plus everything that makes it an analysis.

``ada.fea/analysis@1``, stored as its own small JSON object ``<name>.adafea``. It is format-neutral:
no solver's deck is inside it, so one object is solved by, or exported to, any FEA solver adapy writes
(Abaqus, Sesam/Sestra, Code_Aster, CalculiX).

What it holds:

* ``id`` -- a stable id (uuid hex), so what refers to the object (its runs) survives renames and moves;
* ``revision`` -- bumped on every change of the settings: each run records the revision it ran, so a
  result older than the settings shows as stale and stays attached;
* ``mesh`` -- a REFERENCE to the mesh: its storage key and the sha256 of its bytes. Not embedded: a
  mesh can be large, an embedded copy would drift from the file the user meshed, and keeping it in its
  own format is what lets any mesh adapy reads (``.FEM``, ``.inp``, ``.med``) be the model. The hash
  says when the mesh changed since the settings were made;
* ``setup`` -- the analysis, as the run-setup form and the FEA providers already take it (one shape,
  not a parallel model): ``steps`` (static / eigen / buckling), ``boundary_conditions`` (a node set or
  the nodes on a plane, and the DOFs held), ``loads`` (gravity, point), ``solver`` (cpus, time limit
  and a block per solver: ``code_aster``, ``abaqus``, ``sestra``, ``calculix``), plus ``materials``
  (overrides by material name: E, nu, rho, sig_y) and ``outputs`` (field output requests, carried
  for the writers that take them).

:func:`apply_setup` puts a setup on an assembly as adapy FEM concepts (``StepImplicitStatic``,
``StepEigen``, ``StepBuckling``, ``FemSet``, ``Bc``, ``LoadGravity``, ``LoadPoint``), which every writer
then writes in its own format; :func:`export_decks` does that for a solver's deck.

A Sesam deck holds ONE analysis (Sestra solves one per run). :func:`split_by_analysis` divides a setup
into the solves such a solver needs -- the static steps together, each eigen or buckling step alone --
so a mixed analysis is run (or exported) as several, never with a step silently left out.

Runs started from the object are linked to it by the API's indexed run batches: batch id
``fea-<object id>`` (:attr:`FeaAnalysis.batch`), so its runs are listed from the object without
copying run data into it.
"""

from __future__ import annotations

import pathlib
from collections.abc import Mapping
from typing import Any

from ada.simulation.fea_object import (  # noqa: F401 - the object's data model, re-exported here
    MEDIA_TYPE,
    MESH_FORMATS,
    ONE_ANALYSIS_SOLVERS,
    SCHEMA,
    SUFFIX,
    FeaAnalysis,
    FeaAnalysisError,
    FeaMeshRef,
    _steps,
    check_setup,
    file_sha256,
    is_fea_object_key,
    needs_split,
    safe_name,
    split_by_analysis,
)

__all__ = [
    "MEDIA_TYPE",
    "ONE_ANALYSIS_SOLVERS",
    "SCHEMA",
    "SUFFIX",
    "FeaAnalysis",
    "FeaAnalysisError",
    "FeaMeshRef",
    "apply_setup",
    "export_decks",
    "file_sha256",
    "is_fea_object_key",
    "load_mesh",
    "split_by_analysis",
]

#: Export formats, by the name adapy's writers take (``Assembly.to_fem``).
EXPORT_FORMATS = ("abaqus", "sesam", "code_aster", "calculix")


# -- onto adapy's FEM concepts ------------------------------------------------------------------
def _fem_part(a):
    from ada.fem.formats.utils import get_fem_model_from_assembly

    return get_fem_model_from_assembly(a)


def _node_set(a, target: Mapping[str, Any], name: str):
    from ada.fem import FemSet

    fem = _fem_part(a).fem
    if target.get("set"):
        try:
            return fem.sets.get_nset_from_name(target["set"])
        except ValueError:
            known = ", ".join(sorted(fem.sets.nodes)) or "none"
            raise FeaAnalysisError(f"{name}: the model has no node set {target['set']!r} (it has: {known})") from None
    axis = "xyz".index(target["axis"])
    coords = [(n, float(n.p[axis])) for n in fem.nodes]
    if not coords:
        raise FeaAnalysisError(f"{name}: the model has no nodes")
    at = target.get("at")
    if at == "min":
        at = min(c for _, c in coords)
    elif at == "max":
        at = max(c for _, c in coords)
    else:
        at = float(at)
    tol = float(target.get("tol", 1e-6))
    members = [n for n, c in coords if abs(c - at) <= tol]
    if not members:
        raise FeaAnalysisError(f"{name}: no node at {target['axis']} = {at:g} (tol {tol:g})")
    return fem.add_set(FemSet(safe_name(f"{name}_n"), members, FemSet.TYPES.NSET))


def _make_step(spec: Mapping[str, Any]):
    from ada.fem import StepBuckling, StepEigen, StepImplicitStatic

    name = safe_name(spec["name"])
    if spec["type"] == "eigen":
        return StepEigen(name, num_eigen_modes=int(spec.get("num_modes", 10)))
    if spec["type"] == "buckling":
        return StepBuckling(name, num_modes=int(spec.get("num_modes", 10)))
    return StepImplicitStatic(
        name,
        nl_geom=bool(spec.get("nl_geom", False)),
        total_time=float(spec.get("total_time", 1.0)),
        init_incr=float(spec.get("init_incr", 1.0)),
        max_incr=float(spec.get("max_incr", 1.0)),
        min_incr=float(spec.get("min_incr", 1e-8)),
        total_incr=int(spec.get("total_incr", 1000)),
    )


def _apply_materials(a, overrides: Mapping[str, Mapping[str, float]]) -> list[str]:
    done = []
    for part in a.get_all_parts_in_assembly(include_self=True):
        for mat in getattr(part, "materials", []) or []:
            props = overrides.get(mat.name)
            if not props:
                continue
            model = mat.model
            for key in ("E", "nu", "rho", "sig_y"):
                if key in props:
                    setattr(model, key, float(props[key]))
            done.append(mat.name)
    missing = sorted(set(overrides) - set(done))
    if missing:
        raise FeaAnalysisError(f"materials: the model has no material {', '.join(missing)}")
    return sorted(set(done))


def apply_setup(a, setup: Mapping[str, Any], solver: str | None = None) -> dict:
    """Put ``setup``'s steps, supports, loads and material overrides on ``a`` (adapy FEM concepts), and
    the solver's own options when ``solver`` is given. Returns a summary of what the model now holds."""
    from ada.fem import Bc, LoadGravity, LoadPoint

    setup = check_setup(setup)
    steps = _steps(setup)
    if steps and setup.get("replace_model_steps", True):
        a.fem.steps.clear()
    for spec in steps:
        a.fem.add_step(_make_step(spec))
    if not a.fem.steps:
        raise FeaAnalysisError("no analysis step: the model has none of its own and the setup gives none")
    for i, bc in enumerate(setup.get("boundary_conditions") or []):
        name = bc.get("name") or f"bc{i + 1}"
        fs = _node_set(a, bc["target"], name)
        a.fem.add_bc(Bc(safe_name(name), fs, sorted({int(d) for d in (bc.get("dofs") or [1, 2, 3, 4, 5, 6])})))
    by_name = {s.name: s for s in a.fem.steps}
    for i, ld in enumerate(setup.get("loads") or []):
        kind = ld.get("type", "gravity")
        name = ld.get("name") or f"{kind}{i + 1}"
        if ld.get("step"):
            targets = [by_name[safe_name(ld["step"])]]
        else:
            targets = [s for s in a.fem.steps if s.type in ("static", "buckling")]
        if not targets:
            raise FeaAnalysisError(f"load {name!r}: no static or buckling step to put it in")
        for step in targets:
            lname = safe_name(name if len(targets) == 1 else f"{name}_{step.name}")
            if kind == "gravity":
                step.add_load(LoadGravity(lname, float(ld.get("acceleration", -9.81))))
            else:
                fs = _node_set(a, ld["target"], name)
                step.add_load(LoadPoint(lname, float(ld["magnitude"]), fs, int(ld["dof"])))
    mats = _apply_materials(a, setup.get("materials") or {})
    opts = ((setup.get("solver") or {}).get("code_aster") or {}) if solver in (None, "code_aster") else {}
    if opts:
        ca = a.fem.options.CODE_ASTER
        if "linear_solver" in opts:
            ca.solver = opts["linear_solver"]
        if "resi_rela" in opts:
            ca.resi_rela = opts["resi_rela"]
        if "write_sin" in opts:
            ca.write_sin = bool(opts["write_sin"])
    part = _fem_part(a)
    return {
        "nodes": len(part.fem.nodes),
        "elements": len(part.fem.elements),
        "steps": [{"name": s.name, "type": s.type} for s in a.fem.steps],
        "bcs": [b.name for b in a.fem.bcs] + [b.name for b in part.fem.bcs],
        "materials": mats,
    }


def load_mesh(path: str | pathlib.Path, name: str = "fea"):
    import ada

    path = pathlib.Path(path)
    fmt = MESH_FORMATS.get(path.suffix.lower())
    if fmt is None:
        raise FeaAnalysisError(f"{path.name}: not a mesh adapy reads ({', '.join(sorted(MESH_FORMATS))})")
    return ada.from_fem(path, fem_format=fmt, name=name)


def export_decks(
    setup: Mapping[str, Any] | FeaAnalysis,
    mesh_path: str | pathlib.Path,
    fmt: str,
    out_dir: str | pathlib.Path,
    name: str = "fea",
) -> list[pathlib.Path]:
    """Write ``fmt``'s input deck(s) for the analysis on the mesh at ``mesh_path`` into ``out_dir``.

    ``fmt``: ``abaqus`` (``.inp``), ``sesam`` (``T1.FEM`` + ``sestra.inp``, one folder per analysis when
    the setup has several), ``code_aster`` (``.comm`` + ``.med`` + ``.export``), ``calculix`` (``.inp``).
    Returns the files written."""
    if isinstance(setup, FeaAnalysis):
        name = safe_name(setup.name) or name
        setup = setup.setup
    if fmt not in EXPORT_FORMATS:
        raise FeaAnalysisError(f"export format {fmt!r}: one of {', '.join(EXPORT_FORMATS)}")
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    parts = split_by_analysis(setup) if fmt in ONE_ANALYSIS_SOLVERS else [("", check_setup(setup))]
    written: list[pathlib.Path] = []
    for label, sub in parts:
        dest = out_dir / safe_name(label) if len(parts) > 1 else out_dir
        a = load_mesh(mesh_path, name=name)
        apply_setup(a, sub, solver=fmt)
        a.to_fem(name, fmt, scratch_dir=dest, overwrite=True, write_input_files_only=True, return_fea_results=False)
        if fmt == "code_aster":
            _write_code_aster_export(dest / name, name, sub)
        written += sorted(p for p in (dest / name).rglob("*") if p.is_file())
    return written


def _write_code_aster_export(folder: pathlib.Path, name: str, setup: Mapping[str, Any]) -> pathlib.Path:
    """The ``.export`` beside the ``.comm``/``.med`` (adapy writes it when it starts a run; a deck exported to
    be run elsewhere needs it too): ``run_aster <name>.export`` runs the set as it is."""
    from ada.fem.formats.code_aster.execute import write_export_file

    comm = (folder / f"{name}.comm").read_text(encoding="utf-8", errors="ignore")
    solver = setup.get("solver") or {}
    out = folder / f"{name}.export"
    out.write_text(
        write_export_file(
            name,
            int(solver.get("cpus", 1)),
            emits_modal_mass="UNITE=81" in comm,
            emits_buckling="UNITE=82" in comm,
            time_limit=solver.get("timeout_s"),
        ),
        encoding="utf-8",
    )
    return out
