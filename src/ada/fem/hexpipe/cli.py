"""Command-line entry point for the hexpipe partition and meshing pipeline.

Loads specs (from a synthetic gate fixture, a JSON/pickle specs file or a STEP file), builds a frozen
:class:`~ada.fem.hexpipe.config.HexPipeConfig` (optionally overlaying legacy environment switches
through :meth:`~ada.fem.hexpipe.config.HexPipeConfig.from_env`), runs :func:`.pipeline.run`, and
optionally publishes the run to a :class:`~ada.fem.hexpipe.store.DirFeedStore`.
"""

from __future__ import annotations

import argparse
import json
import pickle
import sys
from pathlib import Path
from typing import Any, Sequence

from .config import HexPipeConfig
from .fixtures import GATE_CASES, gate_case
from .geom.facade import Kernel
from .input.step_model import read_model, write_model
from .models import PlateSpec, SolidSpec, WeldSpec
from .pipeline import run
from .report.publish import publish_run
from .store import DirFeedStore


def _coerce_plate(obj: Any) -> PlateSpec:
    if isinstance(obj, PlateSpec):
        return obj
    if isinstance(obj, dict):
        return PlateSpec.from_dict(obj)
    return PlateSpec(
        name=str(obj.name),
        origin=tuple(float(x) for x in obj.origin),
        xdir=tuple(float(x) for x in obj.xdir),
        normal=tuple(float(x) for x in obj.normal),
        thickness=float(obj.thickness),
        corners=tuple(tuple(float(x) for x in c) for c in obj.corners),
        holes=tuple(tuple(tuple(float(x) for x in c) for c in h) for h in (getattr(obj, "holes", ()) or ())),
        z_offset=float(getattr(obj, "z_offset", 0.0) or 0.0),
        cutters=tuple(str(c) for c in (getattr(obj, "cutters", ()) or ())),
        metadata=dict(getattr(obj, "metadata", None) or {}),
    )


def _coerce_solid(obj: Any) -> SolidSpec:
    if isinstance(obj, SolidSpec):
        return obj
    if isinstance(obj, dict):
        return SolidSpec.from_dict(obj)
    sdir = getattr(obj, "sweep_dir", None)
    return SolidSpec(
        name=str(obj.name),
        brep=str(obj.brep),
        sweep_dir=None if sdir is None else tuple(float(x) for x in sdir),
        metadata=dict(getattr(obj, "metadata", None) or {}),
    )


def load_specs(path: str | Path) -> tuple[list[PlateSpec], list[SolidSpec]]:
    """Load ``(plates, solids)`` from a JSON document (``{"plates": [...], "solids": [...]}``)
    or a pickle file storing ``(plates, solids)``."""
    p = Path(path)
    if p.suffix.lower() == ".json":
        doc = json.loads(p.read_text(encoding="utf-8"))
        plates = [_coerce_plate(x) for x in doc.get("plates", ())]
        solids = [_coerce_solid(x) for x in doc.get("solids", ())]
        return plates, solids
    raw = pickle.loads(p.read_bytes())
    raw_plates, raw_solids = raw
    return [_coerce_plate(x) for x in raw_plates], [_coerce_solid(x) for x in raw_solids]


def load_welds(path: str | Path) -> list[WeldSpec]:
    """The ``"welds"`` of a JSON specs document (a pickle has none)."""
    p = Path(path)
    if p.suffix.lower() != ".json":
        return []
    return [WeldSpec.from_dict(x) for x in json.loads(p.read_text(encoding="utf-8")).get("welds", ())]


def load_source(path: str | Path, kernel: Kernel) -> tuple[list[PlateSpec], list[SolidSpec]]:
    """The members a STEP file was written from: a specs document, or the STEP file written from it."""
    if Path(path).suffix.lower() in (".step", ".stp"):
        model = read_model(kernel, path)
        return model.plates, model.solids
    return load_specs(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hexpipe",
        description="Run the hexpipe partition and hex-meshing pipeline.",
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--fixture", choices=GATE_CASES, help="Run one of the synthetic gate fixtures.")
    src.add_argument("--specs", type=Path, help="Path to a JSON or pickle specs file.")
    src.add_argument(
        "--step", type=Path, help="Path to a STEP file, one body per member (any length unit); see --source."
    )
    parser.add_argument(
        "--source",
        type=Path,
        help="With --step: the specs file, or the STEP file, the model was written from before it went through "
        "another CAD program. A member's description is used where it still builds the body in the file.",
    )
    parser.add_argument(
        "--export-step",
        type=Path,
        help="Write the members as given to this STEP file (one named product each, with its member data) and stop.",
    )
    parser.add_argument("--config", type=Path, help="Optional JSON file overriding HexPipeConfig sections.")
    parser.add_argument(
        "--from-env",
        action="store_true",
        help="Overlay legacy environment switches via HexPipeConfig.from_env().",
    )
    parser.add_argument("--backend", choices=("adacpp", "occ"), help="CAD backend override.")
    parser.add_argument("--input", dest="input_mode", choices=("reconstructed", "asgiven"), help="Input mode override.")
    parser.add_argument("--element-size", type=float, help="Target hex element size (metres).")
    parser.add_argument("--rounds", type=int, help="Maximum refine rounds.")
    parser.add_argument("--procs", type=int, help="Worker process count (1 = single-process).")
    parser.add_argument("--subset", help="Comma-separated body names (short or full) to run.")
    parser.add_argument("--no-mesh", action="store_true", help="Skip the meshing and refine stages.")
    parser.add_argument(
        "--feed-dir", type=Path, help="Feed directory (reads excludes/journal; publishes if --publish)."
    )
    parser.add_argument("--publish", action="store_true", help="Publish the run into --feed-dir.")
    parser.add_argument("--tag", default="run", help="Run tag for publishing and output filenames.")
    parser.add_argument("--validate-step", action="store_true", help="Run input_validity@2 on published STEP files.")
    parser.add_argument("--no-step", action="store_true", help="Skip STEP export when publishing.")
    parser.add_argument("--no-glb", action="store_true", help="Skip GLB export when publishing.")
    parser.add_argument("--out", type=Path, help="Optional output directory for run_result.json and mesh .inp.")
    parser.add_argument("--inp", type=Path, help="Optional path for Abaqus orphan mesh (.inp).")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    cfg = HexPipeConfig()
    if args.config is not None:
        cfg = HexPipeConfig.from_dict(json.loads(args.config.read_text(encoding="utf-8")))
    if args.from_env:
        cfg = HexPipeConfig.from_env(base=cfg)

    updates: dict[str, dict[str, Any]] = {}
    if args.backend:
        updates.setdefault("kernel", {})["backend"] = args.backend
    if args.input_mode:
        updates.setdefault("reconstruct", {})["input"] = args.input_mode
    if args.element_size is not None:
        updates.setdefault("mesh", {})["element_size"] = float(args.element_size)
    if args.rounds is not None:
        updates.setdefault("refine", {})["rounds"] = int(args.rounds)
    if args.procs is not None:
        updates.setdefault("partition", {})["procs"] = int(args.procs)
    if updates:
        cfg = cfg.replace(**updates)

    if args.source is not None and args.step is None:
        parser.error("--source requires --step")
    kernel = Kernel(cfg.kernel.backend)
    step_input: dict[str, Any] | None = None
    if args.fixture:
        plates = gate_case(args.fixture, kernel=kernel)
        solids: list[SolidSpec] = []
        welds: list[WeldSpec] = []
    elif args.step is not None:
        source = load_source(args.source, kernel) if args.source is not None else None
        model = read_model(kernel, args.step, source, cfg)
        plates, solids = model.plates, model.solids
        step_input = model.report()
        # A CAD program carries bodies, not welds: they come from the source document.
        welds = load_welds(args.source) if args.source is not None else []
    else:
        plates, solids = load_specs(args.specs)
        welds = load_welds(args.specs)

    if args.export_step is not None:
        rec = write_model(kernel, plates, solids, args.export_step, cfg=cfg)
        written = {k: rec.get(k) for k in ("ok", "products", "members", "conditioned", "failed")}
        if welds:
            written["welds_not_in_file"] = [x.name for x in welds]
        print(json.dumps({"step": str(args.export_step), **written}, indent=2))
        return 0 if rec.get("ok") and not rec.get("failed") else 1

    subset = [s.strip() for s in args.subset.split(",") if s.strip()] if args.subset else None
    store = DirFeedStore(args.feed_dir) if args.feed_dir is not None else None

    inp_path = args.inp
    if inp_path is None and args.out is not None and not args.no_mesh:
        args.out.mkdir(parents=True, exist_ok=True)
        inp_path = args.out / f"{args.tag}.inp"

    output = run(
        plates,
        solids,
        cfg,
        kernel=kernel,
        journal=store,
        subset=subset,
        mesh=not args.no_mesh,
        inp_path=inp_path,
        procs=args.procs,
        welds=welds,
    )

    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / f"{args.tag}.run_result.json").write_text(
            output.result.to_json(indent=2),
            encoding="utf-8",
        )
        if step_input is not None:
            (args.out / f"{args.tag}.step_input.json").write_text(json.dumps(step_input, indent=2), encoding="utf-8")

    summary: dict[str, Any] = {
        "tag": args.tag,
        "backend": kernel.name,
        "cells": sum(len(pc.cells) for pc in output.result.cells),
        "interfaces": len(output.result.interfaces),
        "interfaces_mismatched": sum(1 for iface in output.result.interfaces if not iface.matched),
        "meshed_fraction": output.result.mesh.meshed_fraction if output.result.mesh is not None else None,
        "kept_round": output.result.kept_round,
        "timings": output.timings,
    }
    if step_input is not None:
        summary["step_input"] = {k: v for k, v in step_input.items() if k != "rows"}

    if args.publish:
        if store is None:
            parser.error("--publish requires --feed-dir")
        scope_kind = "subset" if subset else "full"
        pub = publish_run(
            output,
            store,
            args.tag,
            kernel=kernel,
            write_step=not args.no_step,
            write_glb=not args.no_glb,
            validate_step=args.validate_step,
            scope_kind=scope_kind,
        )
        summary["published"] = {"run_id": pub["run_id"], "files": pub["files"]}

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
