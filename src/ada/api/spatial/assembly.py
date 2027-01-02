from __future__ import annotations

import os
import pathlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Literal, Union

from ada.api.spatial.part import Part
from ada.api.user import User
from ada.base.ifc_types import SpatialTypes
from ada.base.types import GeomRepr
from ada.base.units import Units
from ada.config import Config, logger
from ada.fem import (
    Connector,
    Csys,
    FemSet,
    StepEigen,
    StepExplicit,
    StepImplicitStatic,
    StepSteadyState,
)

_step_types = Union[StepSteadyState, StepEigen, StepImplicitStatic, StepExplicit]

if TYPE_CHECKING:
    import xml.etree.ElementTree as ET

    import ifcopenshell
    import ifcopenshell.validate

    from ada.cadit.ifc.store import IfcStore
    from ada.fem.formats.general import FEATypes, FemConverters
    from ada.fem.results.common import FEAResult


class FormatNotSupportedException(Exception):
    pass


@dataclass
class FemJob:
    """An analysis ``Assembly.to_fem`` wrote: the model, the deck and how to run it. The result ``to_fem`` returns
    keeps it, so :meth:`FEAResult.execute <ada.fem.results.common.FEAResult.execute>` can run it later."""

    assembly: "Assembly"
    name: str
    fem_format: "FEATypes"
    scratch_dir: pathlib.Path
    #: ``to_fem``'s keyword arguments other than ``execute`` and ``overwrite``.
    options: dict = field(default_factory=dict)
    #: The digests of the model kept beside the deck (``ada.fem.formats.model_digest``), empty when there are none.
    model_digests: frozenset[str] = frozenset()

    def run(self, overwrite: bool = False, **options) -> "FEAResult":
        """Run the analysis and read its results: the deck already written, or with ``overwrite`` the model
        written again first. ``options`` replace the execution options for this run."""
        run_options = {**self.options, **options}
        if overwrite:
            return self.assembly.to_fem(
                self.name, self.fem_format, scratch_dir=self.scratch_dir, execute=True, overwrite=True, **run_options
            )
        from ada.fem.formats.execute import execute_fem
        from ada.fem.formats.model_digest import read_record

        analysis_dir = self.scratch_dir / self.name
        if self.model_digests and read_record(analysis_dir, self.fem_format) != self.model_digests:
            raise FileExistsError(
                f'The deck in "{analysis_dir}" has been replaced since this analysis was written. Pass '
                '"overwrite=True" to write the model again and run it.'
            )

        execute_fem(
            self.name,
            self.fem_format,
            self.scratch_dir,
            run_options.get("cpus", 1),
            run_options.get("gpus"),
            run_options.get("run_ext", False),
            run_options.get("metadata"),
            True,
            run_options.get("exit_on_complete", True),
            run_options.get("run_in_shell", False),
            timeout=run_options.get("timeout"),
        )
        return self.read(executed=True)

    def read(self, executed: bool) -> "FEAResult":
        """The result of the job: its result file read when it has one, else an empty result (``executed``
        says whether the analysis ran)."""
        from ada.fem.formats.postprocess import postprocess
        from ada.fem.formats.utils import default_fem_res_path
        from ada.fem.results.common import FEAResult

        res_path = default_fem_res_path(self.name, scratch_dir=self.scratch_dir).get(self.fem_format)
        if executed and self.options.get("return_fea_results", True) and res_path is not None and res_path.exists():
            if self.options.get("lazy"):
                from ada.fem.results.open_result import open_result

                res = open_result(res_path)
            else:
                res = postprocess(res_path, fem_format=self.fem_format)
        else:
            res = FEAResult(
                self.name,
                software=self.fem_format,
                results=[],
                mesh=None,
                results_file_path=res_path,
                executed=executed,
            )
        try:
            res.executed = executed
            res.job = self
        except AttributeError:  # a lazy result of a reader of its own (Abaqus' SQLite dump)
            pass
        return res


class Assembly(Part):
    """The Assembly object. A top level container of parts, beams, plates, shapes and FEM."""

    def __init__(
        self,
        name="Ada",
        project="AdaProject",
        user: User = User(),
        schema="IFC4X3_add2",
        metadata=None,
        units: Units | str = Units.M,
        ifc_class: SpatialTypes = SpatialTypes.IfcSite,
        cad_config=None,
    ):
        metadata = dict() if metadata is None else metadata
        metadata["project"] = project
        metadata["schema"] = schema
        super(Assembly, self).__init__(name=name, metadata=metadata, units=units)
        self.fem.parent = self
        user.parent = self
        self._user = user

        self._cad_config = cad_config  # ada.cad.CadConfig | None (lazy default on first access)
        # Logical service systems (ada.api.systems.System) registered on the model;
        # the IFC writer turns these into IfcDistributionSystem groupings.
        self.systems: list = []
        self._ifc_class = ifc_class
        self._ifc_store = None
        self._ifc_file = None
        self._ifc_sections = None
        self._ifc_materials = None
        self._source_ifc_files = dict()
        # The IFC file a native read came from. The native reader needs no IfcStore, so the path is
        # kept here and handed to the store only when something asks for one (see ``ifc_store``).
        self._ifc_source_path: pathlib.Path | None = None

    @property
    def ifc_source_path(self) -> pathlib.Path | None:
        """The IFC file this assembly was read from, or None. Set by every reader, without opening
        an IfcStore (so a native read stays free of ifcopenshell)."""
        store = self.__dict__.get("_ifc_store")
        if store is not None and getattr(store, "ifc_file_path", None) is not None:
            return pathlib.Path(store.ifc_file_path)
        return self.__dict__.get("_ifc_source_path")

    @property
    def cad_config(self):
        """CAD backend + tessellation-path config (:class:`ada.cad.CadConfig`).

        Defaults lazily to the best path available in the environment — libtess2 when adacpp is
        installed (OCC-free, step2glb-parity), else OCC. Set it to pick a path explicitly; pass
        it on to factory functions, e.g. ``stream_step_to_glb(..., cad_config=asm.cad_config)``."""
        if self._cad_config is None:
            from ada.cad import CadConfig

            self._cad_config = CadConfig.default()
        return self._cad_config

    @cad_config.setter
    def cad_config(self, value):
        self._cad_config = value

    def __getstate__(self):
        # ifcopenshell.file and ifcopenshell.geom.settings are C-bound and
        # don't pickle. Both _ifc_store and _source_ifc_files are caches over
        # lazily generated state; clearing them lets the assembly cross a
        # process boundary cleanly and the caches rebuild on next access.
        state = self.__dict__.copy()
        state["_ifc_store"] = None
        state["_ifc_file"] = None
        state["_source_ifc_files"] = {}
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)

    def read_ifc(
        self,
        ifc_file: str | os.PathLike | ifcopenshell.file,
        data_only=False,
        elements2part=None,
        reader: Literal["ifcopenshell", "native"] | None = None,
    ):
        """Import from IFC file.

        ``reader="native"`` uses adacpp's pure-C++ IFC reader (IfcNgeomStream) to build a
        geometry-shapes Part/ShapeProxy tree (no ifcopenshell/OCC) — colour + spatial hierarchy from
        the C++ resolver. Beams and plates whose member data the native member scan can read come
        back as Beam / Plate (section, cuts, material, property sets), as the ifcopenshell reader
        rebuilds them; every other product is a ShapeProxy. Default (``ifcopenshell``) is the full
        typed reader.

        ``reader=None`` asks ``ada.cadit.ifc.backend.select_ifc_backend`` for a backend that reads
        every element kind (ifcopenshell where it is installed, the native reader otherwise or when
        ``ADAPY_IFC_BACKEND=native``).
        """
        from ada.cadit.ifc.backend import (
            CAP_READ_FILE_OBJECT,
            CAP_READ_TYPED,
            OP_READ,
            select_ifc_backend,
        )

        require = {CAP_READ_TYPED}
        if not isinstance(ifc_file, (str, os.PathLike)):
            require.add(CAP_READ_FILE_OBJECT)
        backend = select_ifc_backend(reader, operation=OP_READ, require=require)
        if backend.name == "native":
            backend.read(self, ifc_file)
            if isinstance(ifc_file, (str, os.PathLike)):
                # No IfcStore here: it imports ifcopenshell, which the native path must not need.
                # ``ifc_store`` builds one on first use and hands it this path.
                self._ifc_source_path = pathlib.Path(ifc_file)
                if self._ifc_store is not None:
                    self._ifc_store.ifc_file_path = self._ifc_source_path
            return
        backend.read(self, ifc_file, data_only=data_only, elements2part=elements2part)

    def read_fem(
        self,
        fem_file: str | os.PathLike,
        fem_format: FEATypes | str = None,
        name: str = None,
        fem_converter: FemConverters | str = "default",
        report_file: str | os.PathLike | None = None,
    ):
        """Import a Finite Element model. Currently supported FEM formats: Abaqus, Sesam and Calculix

        :param report_file: Write what the reader could not carry into the model to this path as
            a JSON conversion report (``ada.fem.formats.conversion_report``). Always written.
        """
        from ada.fem.formats import conversion_report

        with conversion_report.to_file(
            report_file, input=str(pathlib.Path(fem_file).resolve()), from_format=_format_name(fem_format)
        ):
            self._read_fem(fem_file, fem_format, name, fem_converter)

    def _read_fem(self, fem_file, fem_format, name, fem_converter) -> None:
        from ada.fem.formats.general import get_fem_converters

        fem_file = pathlib.Path(fem_file)
        if fem_file.exists() is False:
            raise FileNotFoundError(fem_file)

        fem_importer, _ = get_fem_converters(fem_file, fem_format, fem_converter)
        if fem_importer is None:
            suffix = fem_file.suffix
            raise FormatNotSupportedException(f'File "{fem_file.name}" [{suffix}] is not a supported FEM format.')

        temp_assembly: Assembly = fem_importer(fem_file, name)
        self.__add__(temp_assembly)

    def to_fem(
        self,
        name: str,
        fem_format: FEATypes | str,
        scratch_dir=None,
        metadata=None,
        execute=False,
        run_ext=False,
        cpus=1,
        gpus=None,
        overwrite=False,
        fem_converter="default",
        exit_on_complete=True,
        run_in_shell=False,
        make_zip_file=False,
        return_fea_results=True,
        model_data_only=False,
        write_input_files_only=False,
        report_file: str | os.PathLike | None = None,
        formulations=None,
        lazy: bool = False,
        timeout: float | None = None,
    ) -> FEAResult:
        """
        Create a FEM input file deck for executing fem analysis in a specified FEM format.

        Always returns an :class:`~ada.fem.results.common.FEAResult`: the results read, when the analysis ran (here
        with ``execute``, or before: a finished run's result file is reused unless ``overwrite``); else one with
        ``executed`` False and no fields, whose ``execute()`` runs the deck written here (``execute(overwrite=True)``
        writes the model again and runs it again).

        With ``overwrite`` False and a result file already there:

        * the result of a finished run of this model is read, without writing or solving;
        * the result of another model is refused (``FileExistsError``). A digest of the model, kept beside the deck,
          tells them apart (``ada.fem.formats.model_digest``). A result without one is read with a warning;
        * ``return_fea_results=False`` or ``write_input_files_only=True``, which ask for the model to be written, are
          refused (``FileExistsError``);
        * a failed run is written and run again with ``execute``, else refused (``FEASolveFailed``). One that left
          no word on how it ended is refused in both cases.

        ``lazy``: the results read case by case, as ``ada.from_fem_res(path, lazy=True)`` reads them -- the mesh,
        the model data a structural check reads and ``FEAResult.cases`` (Sesam and Code_Aster) -- instead of every
        step read up front.
        Currently there is limited write support for the following FEM formats:

        Open Source

        * Calculix
        * Code_Aster

        not open source

        * Abaqus
        * Usfos
        * Sesam


        Write support is added on a need-only-basis. Any contributions are welcomed!

        :param name: Name of FEM analysis input deck
        :param fem_format: Desired fem format
        :param scratch_dir: Output directory for analysis input deck
        :param metadata: Parse additional commands to FEM solver not supported by the generalized classes
        :param execute: Execute analysis on complete
        :param run_ext: Run analysis externally or wait for complete
        :param cpus: Number of cpus for running the analysis
        :param gpus: Number of gpus for running the analysis (wherever relevant)
        :param overwrite: Replace the analysis folder of this name: an earlier deck and its results
        :param fem_converter: Set desired fem converter. Use either 'default' or 'meshio'.
        :param exit_on_complete:
        :param run_in_shell:
        :param make_zip_file:
        :param return_fea_results: Automatically import the result mesh into
        :param model_data_only: Only write the model data (nodes, elements, etc.) to the FEM file
        :param write_input_files_only: Only write the input files, do not execute the analysis
        :param report_file: Write what the writer could not carry into the input deck -- constructs
            the format has no form for, and what it approximated -- to this path as a JSON
            conversion report (``ada.fem.formats.conversion_report``). Always written, also when
            nothing was lost.
        :param timeout: Seconds the solver may run (None, the default: no limit). On the timeout, Ctrl-C or any
            other exception while it runs, its whole process tree is killed and the exception raised
            (``subprocess.TimeoutExpired`` for the timeout), so no solver is left running.
        :param formulations: How to choose each element's type in the target format, ahead of the
            element's own source formulation and the writer's defaults: a mapping (keyed by the
            source ``Formulation``, a ``(family, name)`` pair, a bare source type name, or the
            element shape), a function ``fn(elem, source, target_format) -> type name | None``,
            or a list of them tried in order. See ``ada.fem.formulations``.

            Note! Meshio implementation currently only supports reading & writing elements and nodes.

        Abaqus Metadata:

            'ecc_to_mpc': Runs the method :func:`~ada.fem.FEM.convert_ecc_to_mpc` . Default is True
            'hinges_to_coupling': Runs the method :func:`~ada.fem.FEM.convert_hinges_2_couplings` . Default is True

            Important Note! The ecc_to_mpc and hinges_to_coupling will make permanent modifications to the model.
            If this proves to create issues regarding performance this should be evaluated further.

        """
        from ada.fem import formulations as fem_formulations
        from ada.fem.exceptions.fea_execution import FEASolveFailed
        from ada.fem.formats import conversion_report, model_digest
        from ada.fem.formats.execute import check_previous_run, execute_fem
        from ada.fem.formats.general import (
            FEATypes,
            get_fem_converters,
            get_fem_exports,
            write_to_fem,
        )
        from ada.fem.formats.utils import default_fem_res_path

        requested = fem_format
        if isinstance(fem_format, str):
            fem_format = FEATypes.from_str(fem_format)

        scratch_dir = Config().fea_scratch_dir if scratch_dir is None else pathlib.Path(scratch_dir)
        report_header = dict(output=str(scratch_dir / name), name=name, to_format=_format_name(fem_format or requested))

        # One report for every way out of the writing step -- a refused format, a failed earlier run, a
        # reused result, a written deck -- so a stale report from an earlier call is never left standing
        # as if it described this one, and a failure is recorded in it.
        with conversion_report.to_file(report_file, **report_header) as report:
            if fem_format is None or get_fem_converters("", fem_format, fem_converter)[1] is None:
                raise ValueError(
                    f'No FEM writer for format "{getattr(requested, "value", requested)}" using "{fem_converter}". '
                    f"Formats with a writer: {[x.value for x in get_fem_exports()]}"
                )

            if execute and fem_format == FEATypes.USFOS:
                raise NotImplementedError(
                    "Usfos runs are not supported: Usfos input decks can be written, not executed"
                )

            job = FemJob(
                self,
                name,
                fem_format,
                scratch_dir,
                dict(
                    metadata=metadata,
                    run_ext=run_ext,
                    cpus=cpus,
                    gpus=gpus,
                    fem_converter=fem_converter,
                    exit_on_complete=exit_on_complete,
                    run_in_shell=run_in_shell,
                    make_zip_file=make_zip_file,
                    return_fea_results=return_fea_results,
                    model_data_only=model_data_only,
                    report_file=report_file,
                    formulations=formulations,
                    lazy=lazy,
                    timeout=timeout,
                ),
            )

            # Gather results
            fem_res_files = default_fem_res_path(name, scratch_dir=scratch_dir)
            res_path = fem_res_files.get(fem_format, None)

            has_result = res_path is not None and res_path.exists()  # meshio can write formats with no result file
            analysis_dir = scratch_dir / name
            digest_options = dict(
                metadata=metadata,
                formulations=formulations,
                fem_converter=str(getattr(fem_converter, "value", fem_converter)),
                model_data_only=model_data_only,
            )
            reuse = False
            if has_result and not overwrite and not write_input_files_only:
                # A failed run can leave a result file (a partial MED file, a .frd header): reused only when the
                # run that wrote it said it finished. Otherwise the model is written and run again, or, not to be
                # run, refused.
                try:
                    check_previous_run(name, fem_format, scratch_dir)
                except FEASolveFailed as err:
                    if return_fea_results and not execute:
                        raise
                    if err.verdict_unknown:
                        raise FileExistsError(
                            f'Whether the run that wrote "{res_path}" finished is unknown ({err.message}). Pass '
                            '"overwrite=True" to replace its deck and result.'
                        ) from err
                    if execute:
                        logger.warning(
                            f"The run that wrote {res_path} did not finish (<{err.code}>): writing and running again"
                        )
                        overwrite = True
                else:
                    reuse = return_fea_results is True

            if reuse:
                job.model_digests = model_digest.read_record(analysis_dir, fem_format)
                digest = model_digest.try_model_digest(self, **digest_options) if job.model_digests else None
                if digest is None:
                    logger.warning(
                        f"Reading the existing result {res_path}: there is no record of the model it was solved for, so "
                        'it may be of another one. Pass "overwrite=True" to write and solve this model'
                    )
                elif digest not in job.model_digests:
                    raise FileExistsError(
                        f'"{res_path}" is the result of another model than this one, or of this one with other writing '
                        'options. Pass "overwrite=True" to replace it, or use another name or "scratch_dir". '
                        "ada.from_fem_res reads it as it is."
                    )
                logger.info(f"FEM result file already exists: {res_path}")
                if report_file is not None:
                    report.note(
                        "to_fem",
                        "reused result",
                        name,
                        "the result of a finished run was reused; the model was not written again",
                        result=str(res_path),
                    )
            else:
                # A deck that is only written is handed on, and takes no record with it.
                size = model_digest.model_size(self)
                digests = [] if write_input_files_only else [model_digest.try_model_digest(self, **digest_options)]
                with fem_formulations.use(formulations):
                    write_to_fem(
                        self,
                        name,
                        fem_format,
                        overwrite,
                        fem_converter,
                        scratch_dir,
                        metadata,
                        make_zip_file,
                        model_data_only,
                    )
                if digests and model_digest.model_size(self) != size:
                    # The Abaqus writer replaces beam offsets and hinges by constraints in the model itself: with the
                    # result, the model is known by what it was and by what it is now.
                    digests.append(model_digest.try_model_digest(self, **digest_options))
                if digests and None not in digests:
                    model_digest.write_record(analysis_dir, fem_format, digests)
                    job.model_digests = frozenset(digests)

        if reuse:
            return job.read(executed=True)

        if write_input_files_only or not execute:
            # Written, not run: the result says so, and runs it on ``execute()``.
            return job.read(executed=False)

        execute_fem(
            name,
            fem_format,
            scratch_dir,
            cpus,
            gpus,
            run_ext,
            metadata,
            execute,
            exit_on_complete,
            run_in_shell,
            timeout=timeout,
        )

        if res_path.exists() is False and return_fea_results:
            raise FileNotFoundError(f"FEM result file does not exist: {res_path}")
        # return_fea_results=False is honoured even when the solver DID produce a
        # result file: callers that pass it (e.g. a build that only publishes the
        # .rmed) don't want the in-memory read, and postprocessing here would
        # force a result-parse they never asked for (and can trip an unsupported
        # field-profile branch on an otherwise-successful solve). The result is
        # then an empty one that says the analysis ran (``FemJob.read``).
        return job.read(executed=True)

    def shapes_losing_geometry_on_pickle(self) -> list[str]:
        """Names of the shapes that would come back from a pickle with no geometry (see
        :meth:`ada.api.primitives.base.Shape.loses_geometry_on_pickle`)."""
        return [
            obj.name
            for obj in self.get_all_physical_objects()
            if getattr(obj, "loses_geometry_on_pickle", None) is not None and obj.loses_geometry_on_pickle()
        ]

    def to_pickle(self, pickle_file: str | pathlib.Path) -> pathlib.Path:
        """Serialize this Assembly to a pickle file (round-trips via :func:`ada.from_pickle`).

        adapy objects are kept picklable on purpose — backend CAD bodies live in the transient
        ``_occ_cache`` slot, not on the object — so the parametric model round-trips cleanly. Lets
        a source parsed once be reused for many exports without re-reading/re-parsing it.
        """
        import pickle
        import tempfile

        from ada.config import logger

        lost = self.shapes_losing_geometry_on_pickle()
        if lost:
            logger.warning(
                "to_pickle: %d shape(s) hold only a raw CAD body, which is not pickled; they will have no "
                "geometry when loaded (e.g. %s)",
                len(lost),
                ", ".join(repr(n) for n in lost[:5]),
            )

        pickle_file = pathlib.Path(pickle_file)
        pickle_file.parent.mkdir(parents=True, exist_ok=True)
        # atomic write so a concurrent reader never sees a half-written pickle
        fd, tmp = tempfile.mkstemp(dir=str(pickle_file.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                pickle.dump(self, f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, pickle_file)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return pickle_file

    def to_ifc(
        self,
        destination=None,
        include_fem=False,
        file_obj_only=False,
        validate=False,
        progress_callback: Callable[[int, int], None] = None,
        geom_repr_override: dict[str, GeomRepr] = None,
        streaming=False,
        merge_strategy=None,
        writer: Literal["ifcopenshell", "native"] | None = None,
    ) -> ifcopenshell.file | None:
        """Write the assembly to IFC. Returns the IFC file object, or None from the streaming and native writers."""
        if validate:
            import ifcopenshell.validate

        if destination is None or file_obj_only is True:
            destination = "object"
        else:
            destination = pathlib.Path(destination).resolve().absolute()

        # Native pure-C++ writer (adacpp blobs_to_ifc): emit analytic IFC solids from each shape's
        # NGEOM blob — no ifcopenshell/OCC. Needs an on-disk destination + lazy ShapeProxy shapes
        # (pairs with from_ifc(reader="native")). Raises if no shape carries a blob.
        # ``writer=None`` asks select_ifc_backend for a writer of every element kind that also has
        # what this call asks for (``write_requirements``): an in-memory file, the streaming writer,
        # the FEM model, a representation override or IFC2X3 are the ifcopenshell writer's. The
        # native writer is picked first where ``native_caps`` declares it complete.
        from ada.cadit.ifc.backend import (
            OP_WRITE,
            select_ifc_backend,
            write_requirements,
        )

        schema = (self.metadata or {}).get("schema")
        require = write_requirements(
            file_object=destination == "object",
            streaming=bool(streaming),
            include_fem=bool(include_fem),
            geom_repr_override=geom_repr_override is not None,
            schema=schema,
        )
        backend = select_ifc_backend(writer, operation=OP_WRITE, require=require)
        if backend.name == "native" and writer is None and destination == "object":
            backend = select_ifc_backend("ifcopenshell", operation=OP_WRITE)
        # The native writer was picked for this model by default, not asked for by the caller.
        native_by_default = (
            backend.name == "native" and writer is None and os.environ.get("ADAPY_IFC_BACKEND", "") == ""
        )
        if native_by_default:
            # The default writer, chosen for this model: what the native records cannot state yet
            # keeps the ifcopenshell writer where it is installed.
            from ada.cadit.ifc.backend import IfcOpenShellBackend
            from ada.cadit.ifc.plan.model import native_writer_gaps

            if IfcOpenShellBackend().available():
                gaps = native_writer_gaps(self)
                if gaps:
                    logger.info(f"to_ifc: the ifcopenshell writer writes this model ({', '.join(gaps)})")
                    backend = select_ifc_backend("ifcopenshell", operation=OP_WRITE)
        if backend.name == "native":
            from ada.cadit.ngeom.export import NativeExportUnsupported

            kwargs = (
                {"schema": str(schema).upper()} if schema and str(schema).upper() in ("IFC4", "IFC4X3_ADD2") else {}
            )
            try:
                backend.write(self, destination, **kwargs)
            except NativeExportUnsupported as exc:
                # The native writer refuses a model it would write only in part (and writes nothing).
                # Asked for by name, that is the answer; picked by default, the ifcopenshell writer
                # writes the whole model where it is installed.
                from ada.cadit.ifc.backend import IfcOpenShellBackend

                if not native_by_default or not IfcOpenShellBackend().available():
                    raise
                logger.info(f"to_ifc: the ifcopenshell writer writes this model ({exc})")
                backend = select_ifc_backend("ifcopenshell", operation=OP_WRITE)
            else:
                if validate:
                    ifcopenshell.validate.validate(str(destination), logger)
                logger.info("IFC file creation complete (native)")
                return None

        logger.info(f'Beginning writing to IFC file "{destination}" using IfcOpenShell')

        # Memory-bounded path: hand-author Plate solids as SPF text instead of
        # holding the whole ifcopenshell.file in memory. It rebuilds the IFC
        # from the assembly's concept objects, so it's only correct for freshly
        # built models. Fall back to the in-memory writer when:
        #   * there is no on-disk destination / a geom_repr_override is set, or
        #   * the model was loaded from IFC — ifc_store.f then already holds the
        #     source products (objects are NOCHANGE) and the normal writer's
        #     passthrough is required; rebuilding them from scratch fails.
        if streaming and not file_obj_only and destination != "object" and geom_repr_override is None:
            if not self.ifc_store.f.by_type("IfcProduct"):
                from ada.cadit.ifc.write.stream_ifc import stream_assembly_to_ifc

                stream_assembly_to_ifc(
                    self,
                    destination,
                    include_fem=include_fem,
                    progress_callback=progress_callback,
                    merge_strategy=merge_strategy,
                )
                if validate:
                    ifcopenshell.validate.validate(destination, logger)
                logger.info("IFC file creation complete (streaming)")
                return None
            logger.info("to_ifc(streaming=True): model carries loaded IFC entities; using the in-memory writer")
        elif streaming:
            logger.warning(
                "to_ifc(streaming=True) needs an on-disk destination and no geom_repr_override; "
                "falling back to the in-memory writer."
            )

        self.ifc_store.sync(
            include_fem=include_fem, progress_callback=progress_callback, geom_repr_override=geom_repr_override
        )

        if file_obj_only is False:
            os.makedirs(destination.parent, exist_ok=True)
            self.ifc_store.save_to_file(destination)

        if validate:
            ifcopenshell.validate.validate(self.ifc_store.f if file_obj_only else destination, logger)

        logger.info("IFC file creation complete")
        return self.ifc_store.f

    def to_genie_xml(
        self,
        destination_xml,
        writer_postprocessor: Callable[[ET.Element, Part], None] = None,
        embed_sat: bool | None = None,
        streaming: bool = False,
        merge_strategy=None,
    ):
        """Write a Genie (DNV) concept XML.

        ``embed_sat`` embeds the plate geometry as a ready-built ACIS SAT body
        that each ``<flat_plate>`` references by face name. Without it the plates
        are written as bare polygons and Genie must rebuild — and imprint — the
        ACIS itself on import, which dominates load time on a large model. It
        needs a CAD backend (see ``CadBackend.imprint_planar_faces``).

        Defaults to ``None`` = on whenever it can be produced. It can't be with
        ``merge_strategy``, which sources plates from the FEM-shell face engine
        without ever materialising the ``Plate`` objects the SAT body is built
        from; asking for both explicitly is contradictory and raises rather than
        quietly dropping one.

        ``streaming`` emits the per-object ``<structure>`` entries straight to
        the file instead of building the whole DOM, cutting peak RSS on large
        FEM-derived models. It composes with ``embed_sat`` (the SAT body itself
        is inherently whole-model, so only the concept entries stream).

        ``merge_strategy`` (None | "none" | "coplanar" | ...) sources plates from
        the object-free vectorized FEM-shell face engine — streaming path only.
        """
        if merge_strategy is not None:
            from ada.cadit.gxml.write.stream_xml import _analytic_merge_strategy

            is_analytic = _analytic_merge_strategy(merge_strategy) is not None
            if is_analytic:
                # The analytic strategies (surface/panel/cylinder/analytic) author
                # their recognised cylinder/panel patches into the SAT body and
                # reference them as <curved_shell> — so embed_sat is not only
                # compatible, it is required for the curved faces. Default it on.
                if embed_sat is None:
                    embed_sat = True
            elif embed_sat:
                raise ValueError(
                    "to_genie_xml: embed_sat=True is incompatible with merge_strategy="
                    f"{merge_strategy!r} — the SAT body is built from Plate objects, which the "
                    "merge_strategy face source never materialises. Pass one or the other."
                )
            elif embed_sat is None:
                embed_sat = False
                logger.info("to_genie_xml: merge_strategy set, so plates are written as polygons (no SAT)")
        elif embed_sat is None:
            embed_sat = True

        if merge_strategy is not None and not streaming:
            raise ValueError(
                f"to_genie_xml: merge_strategy={merge_strategy!r} is only honoured on the streaming "
                "path; pass streaming=True (it was previously ignored here)."
            )

        if streaming:
            from ada.cadit.gxml.write.stream_xml import write_xml_stream

            write_xml_stream(
                self,
                destination_xml,
                writer_postprocessor=writer_postprocessor,
                merge_strategy=merge_strategy,
                embed_sat=embed_sat,
            )
        else:
            from ada.cadit.gxml.write.write_xml import write_xml

            write_xml(self, destination_xml, writer_postprocessor=writer_postprocessor, embed_sat=embed_sat)
        logger.info(f'Genie XML file "{destination_xml}" created')

        return destination_xml

    def to_gnx(
        self,
        destination_gnx,
        writer_postprocessor: Callable[[ET.Element, Part], None] = None,
        streaming: bool = False,
        merge_strategy=None,
        binary_acis: bool = False,
    ):
        """Write a Genie (DNV) workspace file (``.gnx``).

        The workspace is the concept XML ``to_genie_xml`` writes plus its ACIS
        body, zipped the way Genie saves one — so the OS association opens the
        model straight into Genie, with no import step. The SAT body is always
        built (this is ``embed_sat=True``; a workspace has no polygon-only mode
        because Genie stores the body beside the XML, never rebuilds it).

        ``streaming``/``merge_strategy`` take the streaming XML writer's route
        through a temporary XML and repack it, for large FEM-derived models.

        ``binary_acis`` stores the ACIS body as binary SAB (``acisGeometry.sab``),
        what GeniE V9.3 writes with its "Write ACIS files in binary format" option
        on, and sets that option in the workspace. The default is text, because
        GeniE before V9.3 opens a binary workspace as an empty model and says
        nothing (measured on V8.13-02); V9.3 reads either.
        """
        import pathlib
        import tempfile

        from ada.cadit.gxml.write.write_gnx import gnx_from_genie_xml, write_gnx

        destination_gnx = pathlib.Path(destination_gnx)
        if streaming or merge_strategy is not None:
            with tempfile.TemporaryDirectory() as td:
                tmp_xml = pathlib.Path(td) / (destination_gnx.stem + ".xml")
                self.to_genie_xml(
                    tmp_xml,
                    writer_postprocessor=writer_postprocessor,
                    streaming=True,
                    merge_strategy=merge_strategy,
                )
                gnx_from_genie_xml(tmp_xml, destination_gnx, binary_acis=binary_acis)
        else:
            write_gnx(self, destination_gnx, writer_postprocessor=writer_postprocessor, binary_acis=binary_acis)
        logger.info(f'Genie workspace "{destination_gnx}" created')
        return destination_gnx

    def get_ifc_source_by_name(self, ifc_file):
        from ada.cadit.ifc.read.reader_utils import open_ifc

        if ifc_file not in self._source_ifc_files.keys():
            ifc_f = open_ifc(ifc_file)
            self._source_ifc_files[ifc_file] = ifc_f
        else:
            ifc_f = self._source_ifc_files[ifc_file]

        return ifc_f

    @property
    def ifc_store(self) -> IfcStore:
        if self._ifc_store is None:
            from ada.cadit.ifc.store import IfcStore
            from ada.cadit.ifc.utils import assembly_to_ifc_file

            f = assembly_to_ifc_file(self)

            self._ifc_file = f
            self._ifc_store = IfcStore(assembly=self)
            source = self.__dict__.get("_ifc_source_path")
            if source is not None and self._ifc_store.ifc_file_path is None:
                # Only the path: the store keeps the assembly's own file (as after any read).
                self._ifc_store.ifc_file_path = source

        if self._ifc_store.units_changed:
            self._ifc_store.follow_units_of_assembly()
        return self._ifc_store

    @ifc_store.setter
    def ifc_store(self, value):
        self._ifc_store = value

    @property
    def user(self) -> User:
        return self._user

    def __add__(self, other: Assembly | Part):
        if other.units != self.units:
            other.units = self.units

        for interface_n in other.fem.interface_nodes:
            n = interface_n.node
            for p in self.get_all_parts_in_assembly(True):
                res = p.fem.nodes.get_by_volume(n.p)
                if res is not None and len(res) > 0:
                    replace_node = res[0]
                    for ref in n.refs:
                        if isinstance(ref, Connector):
                            if n == ref.n1:
                                ref.n1 = replace_node
                            elif n == ref.n2:
                                ref.n2 = replace_node
                            else:
                                logger.warning(f'No matching node found for either n1 or n2 of "{ref}"')
                        elif isinstance(ref, Csys):
                            index = ref.nodes.index(n)
                            ref.nodes.pop(index)
                            ref.nodes.insert(index, replace_node)
                        elif isinstance(ref, FemSet):
                            index = ref.members.index(n)
                            ref.members.pop(index)
                            ref.members.insert(index, replace_node)
                        else:
                            raise NotImplementedError(f'Unsupported type "{type(ref)}"')
                    break

        self.fem += other.fem

        for p in other.parts.values():
            p.parent = self
            self.add_part(p)

        for mat in other.materials:
            if mat not in self.materials:
                self.materials.add(mat)

        self.sections += other.sections
        self.shapes += other.shapes
        self.beams += other.beams
        self.plates += other.plates
        self.pipes += other.pipes
        self.walls += other.walls
        return self

    def __repr__(self):
        nbms = len([bm for p in self.get_all_subparts() for bm in p.beams]) + len(self.beams)
        npls = len([pl for p in self.get_all_subparts() for pl in p.plates]) + len(self.plates)
        nshps = len([shp for p in self.get_all_subparts() for shp in p.shapes]) + len(self.shapes)
        npipes = len(self.pipes) + len([pl for p in self.get_all_subparts() for pl in p.pipes])
        nels = len(self.fem.elements) + len([el for p in self.get_all_subparts() for el in p.fem.elements])
        nns = len(self.fem.nodes) + len([no for p in self.get_all_subparts() for no in p.fem.nodes])
        return (
            f'Assembly("{self.name}": Beams: {nbms}, Plates: {npls}, Pipes: {npipes}, '
            f"Shapes: {nshps}, Elements: {nels}, Nodes: {nns})"
        )


def _format_name(fem_format) -> str | None:
    """A format for a report header: the enum's value, the string as given, or None."""
    return getattr(fem_format, "value", fem_format)
