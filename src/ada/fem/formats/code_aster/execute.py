import math
import os
import pathlib
import re
import subprocess
import time
from functools import wraps

from ada.config import logger

from ..utils import LocalExecute


def write_to_log(res_str, fname):
    with open(f'timeit_{fname.split(".")[0]}.log', "a") as d:
        d.write("\n" + res_str)


def run_code_aster(
    inp_path,
    cpus=2,
    gpus=None,
    run_ext=False,
    metadata=None,
    execute=True,
    return_bat_str=False,
    exit_on_complete=True,
    run_in_shell=False,
    timeout: float | None = None,
):
    """
    :param inp_path: Path to input file folder(s)
    :param cpus: Number of CPUs to run the analysis on. Default is 2.
    :param gpus: Number of GPUs to run the analysis on. Default is none.
    :param run_ext: If False the process will wait for the abaqus analysis to finish. Default is False
    :param metadata: Dictionary containing various metadata relevant for the analysis
    :param execute: Automatically starts Abaqus analysis. Default is True
    :param return_bat_str:
    :param exit_on_complete:
    :param run_in_shell:
    :param timeout: Seconds Code_Aster may run (None: no limit but its own ``time_limit``). On the timeout, Ctrl-C or
        any other exception while it runs, its whole process tree is killed and the exception raised
        (:class:`subprocess.TimeoutExpired` for the timeout).
    """

    name = pathlib.Path(inp_path).stem
    ca = CodeAsterExecute(
        inp_path,
        cpus=cpus,
        run_ext=run_ext,
        metadata=metadata,
        auto_execute=execute,
        timeout=timeout,
    )
    # Declare the modal-mass table output only when the .comm emits it
    # (eigen steps write IMPR_TABLE(... UNITE=81 ...)); avoids declaring a
    # result file the run never produces for non-eigen analyses.
    comm_path = pathlib.Path(inp_path).with_suffix(".comm")
    comm_text = comm_path.read_text(encoding="utf-8", errors="ignore") if comm_path.exists() else ""
    emits_modal_mass = "UNITE=81" in comm_text
    # a buckling step prints its critical load factors to unit 82 (write/steps/buckle.py)
    emits_buckling = "UNITE=82" in comm_text
    with open(inp_path, "w") as f:
        f.write(
            write_export_file(
                name, cpus, emits_modal_mass=emits_modal_mass, emits_buckling=emits_buckling, time_limit=timeout
            )
        )

    out = ca.run(exit_on_complete=exit_on_complete)
    if isinstance(out, subprocess.CompletedProcess):
        check_code_aster_run(pathlib.Path(inp_path).with_suffix(".mess"))
        # The writer puts the Sesam deck of the model beside the Code_Aster deck when the results are to be given as
        # a SIN as well (options.CODE_ASTER.write_sin); the analysis folder holds nothing else of a previous run.
        deck = pathlib.Path(inp_path).with_name(f"{name}T1.FEM")
        if deck.exists():
            from .results.to_sin import code_aster_to_sin

            code_aster_to_sin(pathlib.Path(inp_path).with_suffix(".rmed"), deck)
    return out


#: What is known to cause a Code_Aster message and what would fix it (measured on 18.1.8; see each writer).
KNOWN_MESSAGES = {
    "FACTOR_11": "the stiffness matrix is singular: a rigid-body motion is not held (a mechanism) -- check the "
    "supports and the connections",
    "FACTOR_57": "MUMPS's error estimate exceeds RESI_RELA: an ill-conditioned system, typically a thin COQUE_3D "
    "(second-order) shell, for which adapy already allows 1e-4 (the estimate measured 200 times or more the true "
    "error), or a near-rigid part (E far above the rest); mesh with first-order shells (DKT) or coarser, or solve "
    "with fem.options.CODE_ASTER.solver = 'MULT_FRONT' (no such estimate) and check the answer before allowing more "
    "with solver = 'MUMPS', resi_rela = ...",
    "ASSEMBLA_26": "one node's dof is held by two dualised charges (two supports or a support and a prescribed value "
    "on the same node and dof): merge them into one",
    "ASSEMBLA_45": "a load case's own support charge given beside CHAR_MECA_GLOBAL in MACRO_ELAS_MULT",
    "MED2_4": "two fields of one name printed into the MED file (two steps writing the same NOM_CHAM_MED)",
    "MED2_20": "a layered (sub-point) field on COQUE_3D's QU9/TR7 cells cannot be printed to MED",
    "CALCULEL2_92": "beam stresses computed over more than one distributed load",
}

_VERDICT = re.compile(r"DIAGNOSTIC JOB\s*:\s*(\S+)")
#: A framed message's head: ``<EXCEPTION> <MED2_4>`` after the frame's bar (or ``! <F> <CODE>`` in the ASCII frame).
_MESSAGE = re.compile("^\\s*[\\u2551!]\\s*<(EXCEPTION|F|S|E)>\\s*<([A-Z0-9_]+)>")
_FRAME_BAR, _FRAME_ENDS = "║!", "╚╔"


def check_code_aster_run(mess_path: str | os.PathLike) -> None:
    """Raise :class:`~ada.fem.exceptions.fea_execution.FEASolveFailed` unless Code_Aster's own verdict in the .mess
    file is ``OK`` or ``<A>_ALARM``.

    Code_Aster ends every run with ``--- DIAGNOSTIC JOB : <verdict>``; an error (``<F>_ERROR``, ``<S>_ERROR``,
    ``<E>_...``) names its cause in a framed message headed ``<EXCEPTION> <CODE>`` (or ``<F> <CODE>``). The run
    stops at the failing command but leaves the MED file holding what was printed before it, so reading that file
    would give a partial result (measured: two nlgeom steps -- the second stopped at <MED2_4> and the first step's
    fields read back as the whole answer).
    """
    from ada.fem.exceptions.fea_execution import FEASolveFailed

    mess_path = pathlib.Path(mess_path)
    if not mess_path.exists():
        raise FEASolveFailed("code_aster", "NO_MESS", mess_path, "Code_Aster wrote no message file: it did not run")
    text = mess_path.read_text(encoding="utf-8", errors="replace")
    verdicts = _VERDICT.findall(text)
    verdict = verdicts[-1] if verdicts else ""
    if verdict in ("OK", "<A>_ALARM"):
        return
    codes, bodies = [], {}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = _MESSAGE.match(line)
        if m is None:
            continue
        code = m.group(2)
        if code in codes:
            continue
        codes.append(code)
        body = []
        for nxt in lines[i + 1 :]:
            stripped = nxt.strip()
            if not stripped or stripped[0] in _FRAME_ENDS or set(stripped) <= {"!", "-"}:
                break
            body.append(stripped.strip(_FRAME_BAR).strip())
        bodies[code] = " ".join(b for b in body if b)
    if not codes:
        code = verdict or "NO_DIAGNOSTIC"
        raise FEASolveFailed("code_aster", code, mess_path, f"DIAGNOSTIC JOB: {verdict or 'missing'}")
    first = codes[0]
    raise FEASolveFailed(
        "code_aster",
        first,
        mess_path,
        f"DIAGNOSTIC JOB: {verdict or 'missing'}; {bodies[first]}",
        KNOWN_MESSAGES.get(first, ""),
        codes,
    )


class CodeAsterExecute(LocalExecute):
    def run(self, exit_on_complete=True):
        from ada.fem.formats.general import FEATypes

        exe_path = self.get_exe(FEATypes.CODE_ASTER)
        args = [str(exe_path), f"{self.analysis_name}.export"]
        if "run_aster" in exe_path.name:
            args.append("--wrkdir=temp")

        out = self._run_local(args, exit_on_complete=exit_on_complete)
        return out


def write_export_file(
    name: str,
    cpus: int,
    emits_modal_mass: bool = False,
    emits_buckling: bool = False,
    time_limit: float | None = None,
):
    """The ``.export`` file of a run. ``time_limit``: Code_Aster's own limit in seconds (``P time_limit``), 900 when
    not given; a run given a longer ``timeout`` gets that, so Code_Aster does not stop it first."""
    limit = 900 if time_limit is None else max(900, int(math.ceil(time_limit)))
    export_str = f"""P actions make_etude
P memory_limit 1274
P time_limit {limit}
P version stable
P mpi_nbcpu 1
P mode interactif
P ncpus {cpus}
F comm {name}.comm D 1
F mmed {name}.med D 20
F mess {name}.mess R 6
F rmed {name}.rmed R 80"""

    if emits_modal_mass:
        # Eigen runs dump effective modal mass + participation factors to a
        # CSV on unit 81 (see write/steps/eigen.py); the reader picks it up
        # next to the .rmed.
        export_str += f"\nF libr {name}.modalmass.csv R 81"
    if emits_buckling:
        # a buckling step's critical load factors (write/steps/buckle.py); the reader gives them as buckling_factors
        export_str += f"\nF libr {name}.buckling.csv R 82"

    return export_str


def clear_temp_files(this_dir):
    patterns = ["fort*", "glob*", "vola*", "pick.code_aster*"]

    for pattern in patterns:
        for f in this_dir.glob(pattern):
            if f.is_file():
                os.remove(f)


def init_close_code_aster(func_=None, *, info_level=1, temp_dir=None):
    def actual_decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            print("Starting code_aster")
            start = time.time()
            conda_dir = pathlib.Path(os.getenv("CONDA_PREFIX"))
            lib_dir = conda_dir / "lib"
            lib_aster_dir = lib_dir / "aster"
            os.environ["LD_LIBRARY_PATH"] = lib_aster_dir.as_posix() + ":" + os.getenv("LD_LIBRARY_PATH", "")
            os.environ["PYTHONPATH"] = lib_aster_dir.as_posix() + ":" + os.getenv("PYTHONPATH", "")
            os.environ["ASTER_LIBDIR"] = lib_dir.as_posix()
            os.environ["ASTER_DATADIR"] = (conda_dir / "share/aster").as_posix()
            os.environ["ASTER_LOCALEDIR"] = (conda_dir / "share/locale/aster").as_posix()
            os.environ["ASTER_ELEMENTSDIR"] = lib_aster_dir.as_posix()

            import code_aster

            this_dir = pathlib.Path(".").resolve().absolute()

            nonlocal temp_dir
            if temp_dir is None:
                clear_temp_files(this_dir)  # Assuming you have this function defined elsewhere
            else:
                if isinstance(temp_dir, str):
                    temp_dir = pathlib.Path(temp_dir)
                    temp_dir = temp_dir.resolve().absolute()

                if temp_dir.exists():
                    clear_temp_files(temp_dir)

                temp_dir.mkdir(exist_ok=True, parents=True)
                logger.info("Changing current directory to keep Code_Aster files away from the code directory")
                os.chdir(temp_dir)

            print(f"{info_level=}")
            code_aster.init(INFO=info_level)

            result = None
            run_issue = None
            try:
                result = func(*args, **kwargs)
            except BaseException as e:
                # Assuming you have a logger
                logger.error(e)
                run_issue = e
                raise
            finally:
                code_aster.close()
                if temp_dir is not None:
                    # Change back
                    os.chdir(this_dir)
                end = time.time()
                print(f"Simulation time: {end - start:.2f}s")

            if result is not None:
                return result

            raise Exception(run_issue)

        return wrapper

    if func_ is None:
        return actual_decorator
    else:
        return actual_decorator(func_)
