from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Callable

from ada.base.types import BaseEnum
from ada.config import logger

from .utils import interpret_fem_format_from_path

if TYPE_CHECKING:
    from ada import Assembly


class FEATypes(BaseEnum):
    CODE_ASTER = "code_aster"
    CALCULIX = "calculix"
    ABAQUS = "abaqus"
    SESAM = "sesam"
    USFOS = "usfos"
    OPENCOURANT = "opencourant"
    GMSH = "gmsh"

    # formats only
    XDMF = "xdmf"

    @staticmethod
    def get_solvers_only():
        non_solvers = [FEATypes.XDMF, FEATypes.GMSH]
        return [x for x in FEATypes if x not in non_solvers]


def get_available_software() -> list[str]:
    """Return the list of solver names this machine can actually run.

    Calculix + Code_Aster are always considered available (they ship via
    the docs/test pixi envs in adapy). Abaqus + Sesam are listed when the
    same lookup the launcher uses finds them (`[fea] fem_exe_paths` in
    ada_config.toml first). A path set in `[fea] fem_exe_paths` with nothing at it raises; a stale
    default from the Sesam version manager just leaves sesam out.

    Used by reporting code (eg the verification report) to narrow the
    solver fanout to what the host can produce results for.
    """
    software = ["calculix", "code_aster"]

    from .abaqus.versions import get_abaqus_exe
    from .sesam.sesam_exe_locator import get_sestra_default_exe_path

    abaqus_exe = get_abaqus_exe()
    if abaqus_exe is not None:
        if not abaqus_exe.exists():
            raise FileNotFoundError(f"ABAQUS executable not found at {abaqus_exe}")
        software.append("abaqus")

    sestra_path_raw = get_sestra_default_exe_path()
    if sestra_path_raw is not None:
        import pathlib as _pathlib

        from ada.config import Config

        sestra_path = _pathlib.Path(sestra_path_raw)
        if sestra_path.exists():
            software.append("sesam")
        else:
            table = Config().fea_fem_exe_paths
            if table.get("sestra") is not None or table.get("sesam") is not None:
                # A mistyped path the user set must be reported, not quietly replaced.
                raise FileNotFoundError(f"SESTRA executable not found at {sestra_path}")
            # The version manager's default can name a version that is no longer installed: sesam
            # is then just not available here.
            logger.info("Sestra found at %s but nothing is there; sesam is not available", sestra_path)

    return software


def get_fem_imports() -> dict[FEATypes, Callable[..., Assembly]]:
    from . import abaqus, code_aster, sesam

    return {
        FEATypes.ABAQUS: abaqus.read_fem,
        FEATypes.SESAM: sesam.read_fem,
        FEATypes.CODE_ASTER: code_aster.read_fem,
    }


def get_fem_exports() -> dict[FEATypes, Callable[..., Assembly]]:
    from ada.fem.formats.abaqus.config import AbaqusSetup
    from ada.fem.formats.calculix.config import CalculixSetup
    from ada.fem.formats.code_aster.config import CodeAsterSetup
    from ada.fem.formats.opencourant.config import OpenCourantSetup
    from ada.fem.formats.sesam.config import SesamSetup
    from ada.fem.formats.usfos.config import UsfosSetup

    return {
        FEATypes.ABAQUS: AbaqusSetup.default_pre_processor,
        FEATypes.CALCULIX: CalculixSetup.default_pre_processor,
        FEATypes.CODE_ASTER: CodeAsterSetup.default_pre_processor,
        FEATypes.SESAM: SesamSetup.default_pre_processor,
        FEATypes.USFOS: UsfosSetup.default_pre_processor,
        FEATypes.OPENCOURANT: OpenCourantSetup.default_pre_processor,
    }


def get_fem_executable() -> dict[FEATypes, Callable[..., subprocess.CompletedProcess]]:
    from .abaqus.config import AbaqusSetup
    from .calculix.config import CalculixSetup
    from .code_aster.config import CodeAsterSetup
    from .opencourant.config import OpenCourantSetup
    from .sesam.config import SesamSetup

    return {
        FEATypes.ABAQUS: AbaqusSetup.default_executor,
        FEATypes.CALCULIX: CalculixSetup.default_executor,
        FEATypes.CODE_ASTER: CodeAsterSetup.default_executor,
        FEATypes.SESAM: SesamSetup.default_executor,
        FEATypes.OPENCOURANT: OpenCourantSetup.default_executor,
    }


fem_solver_map = {
    FEATypes.SESAM: "sestra",
    FEATypes.CALCULIX: "ccx",
    FEATypes.CODE_ASTER: "run_aster",
    FEATypes.OPENCOURANT: "starter_linux64_gf",
}


class FemConverters(BaseEnum):
    DEFAULT = "default"
    MESHIO = "meshio"


def get_fem_converters(fem_file, fem_format: str | FEATypes, fem_converter: str | FemConverters):
    from ada.fem.formats.mesh_io import meshio_read_fem, meshio_to_fem

    # None means "infer the format from the file suffix"; a string that names nothing is an error,
    # not a silent fall back to the suffix's format.
    if isinstance(fem_format, str):
        requested = fem_format
        fem_format = FEATypes.from_str(fem_format)
        if fem_format is None:
            raise ValueError(f'Unrecognized fem_format "{requested}". Valid values: {[x.value for x in FEATypes]}')
    if isinstance(fem_converter, str):
        requested = fem_converter
        fem_converter = FemConverters.from_str(fem_converter)
        if fem_converter is None:
            raise ValueError(
                f'Unrecognized fem_converter "{requested}". Valid values: {[x.value for x in FemConverters]}'
            )

    if fem_format is None:
        fem_format = interpret_fem_format_from_path(fem_file)

    if fem_converter == FemConverters.DEFAULT:
        fem_importer = get_fem_imports().get(fem_format, None)
        fem_exporter = get_fem_exports().get(fem_format, None)
    elif fem_converter == FemConverters.MESHIO:
        fem_importer = meshio_read_fem
        fem_exporter = meshio_to_fem
    else:
        raise ValueError(
            f'Unrecognized fem_converter "{fem_converter}". Valid values: {[x.value for x in FemConverters]}'
        )

    return fem_importer, fem_exporter


#: Formats whose writer writes a multi-part assembly as one (parts, instances, assembly-level
#: data), so the model is handed over as it is rather than merged into one part first.
_WRITES_ASSEMBLIES = frozenset({FEATypes.ABAQUS})

#: Formats whose writer writes a part FEM's own steps as well as the assembly's -- where ``Part.to_fem_obj`` puts the
#: step its concept load cases become. The other (Usfos: no step) leaves
#: it out, which is reported.
_WRITES_PART_STEPS = frozenset({FEATypes.ABAQUS, FEATypes.SESAM, FEATypes.CALCULIX, FEATypes.CODE_ASTER})


def write_to_fem(
    assembly: Assembly,
    name: str,
    fem_format: FEATypes | str,
    overwrite: bool,
    fem_converter: str,
    scratch_dir,
    metadata: dict,
    make_zip_file,
    model_data_only=False,
) -> None:
    from ada.fem.formats.utils import default_fem_res_path, folder_prep, should_convert

    if isinstance(fem_format, str):
        requested = fem_format
        fem_format = FEATypes.from_str(fem_format)
        if fem_format is None:
            raise ValueError(f'Unrecognized fem_format "{requested}". Valid values: {[x.value for x in FEATypes]}')

    fem_res_files = default_fem_res_path(name, scratch_dir=scratch_dir)

    res_path = fem_res_files.get(fem_format, None)
    metadata = dict() if metadata is None else metadata
    metadata["fem_format"] = fem_format.value

    if should_convert(res_path, overwrite):
        analysis_dir = folder_prep(scratch_dir, name, overwrite)
        _, fem_exporter = get_fem_converters("", fem_format, fem_converter)

        if fem_exporter is None:
            raise ValueError(f'FEM export for "{fem_format}" using "{fem_converter}" is currently not supported')

        # Multi-instance models: the single-part writers (Sesam/MED/Genie) need one merged FEM.
        # Build a TEMPORARY single-part assembly from a non-destructive merge and export that,
        # so the caller's assembly tree (and its per-part FEMs) is never mutated.
        #
        # Not for a writer that writes assemblies itself: Abaqus has parts, instances and
        # assembly-level data, and merging first renamed every part and dropped what the merge
        # does not carry (assembly-level amplitudes, interactions, reference points) -- so a
        # deck read and written back came out as a different model.
        #
        # The merge carries, re-keyed into the merged ids and set names, what the model's steps,
        # supports and the assembly's own FEM name; it refuses by name what it cannot re-key.
        from ada.fem.concept.loads_to_fem import report_unconverted_concept_loads

        report_unconverted_concept_loads(assembly)
        write_assembly = assembly
        fem_parts = [p for p in assembly.get_all_parts_in_assembly(include_self=True) if len(p.fem.nodes) > 0]
        from ada.fem.concat import carries_elements

        if (len(fem_parts) > 1 or carries_elements(assembly)) and fem_format not in _WRITES_ASSEMBLIES:
            from ada.fem.concat import single_part_assembly

            # The merge keeps the parts' steps, on the merged part's FEM (single_part_assembly).
            write_assembly = single_part_assembly(assembly)
        if fem_format not in _WRITES_PART_STEPS:
            # ... which only some writers write: the others leave a part's step out, merged or not.
            parts = write_assembly.get_all_parts_in_assembly(include_self=False)
            _report_part_steps_not_written([p for p in parts if p.fem.steps], fem_format)

        report_long_fem_names(write_assembly)
        fem_exporter(write_assembly, name, analysis_dir, metadata, model_data_only)

        if make_zip_file is True:
            import shutil

            shutil.make_archive(name, "zip", str(analysis_dir))
    else:
        # Returning here left the deck of an earlier model in place, and the caller then ran that one.
        raise FileExistsError(
            f'"{res_path}" is the result of an earlier run, so the model is not written. Pass "overwrite=True" to '
            'replace the earlier deck and result, or use another name or "scratch_dir".'
        )

    if res_path is None:
        logger.info("No Result file is created")


#: Name length above which some FEM software truncates or rejects a name.
LONG_FEM_NAME = 25


def report_long_fem_names(assembly: Assembly, max_examples: int = 3) -> list[str]:
    """Log one notice for every FEM name longer than :data:`LONG_FEM_NAME`; returns those names."""
    from ada.core.utils import _for_log

    seen: dict[str, None] = {}
    for part in assembly.get_all_parts_in_assembly(include_self=True):
        fem = part.fem
        named = [
            fem.sets,
            fem.sections,
            fem.steps,
            fem.bcs,
            fem.constraints.values(),
            fem.lcsys.values(),
            fem.amplitudes.values(),
            fem.surfaces.values(),
            fem.connector_sections.values(),
            fem.intprops.values(),
            fem.interactions.values(),
            fem.predefined_fields.values(),
        ]
        for objects in named:
            for obj in objects:
                name = getattr(obj, "name", None)
                if isinstance(name, str) and len(name) > LONG_FEM_NAME:
                    seen.setdefault(name)

    long_names = list(seen)
    if long_names:
        examples = ", ".join(f'"{_for_log(n)}"' for n in long_names[:max_examples])
        more = ", ..." if len(long_names) > max_examples else ""
        logger.info(
            f"{len(long_names)} FEM name(s) are longer than {LONG_FEM_NAME} characters, which some FEM "
            f"software truncates or rejects: {examples}{more}"
        )
    return long_names


def _report_part_steps_not_written(fem_parts, fem_format) -> None:
    """A writer that writes the assembly's steps only (or none) leaves a part FEM's step out -- the step its concept
    load cases became in ``Part.to_fem_obj`` -- and its loads with it."""
    from ada.fem.formats import conversion_report

    for p in fem_parts:
        for step in p.fem.steps:
            conversion_report.current().omitted(
                f"{fem_format.value} writer",
                "Step",
                step.name,
                "a step of a part's FEM; this writer writes no part's steps (at most the assembly's), so this step and "
                "its loads are not written",
                part=p.name,
                n_loads=len(step.loads),
            )
