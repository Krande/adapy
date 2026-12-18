from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import warnings
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Callable, Sequence

import numpy as np

from ada.api.containers import Beams, Plates
from ada.config import Config, logger
from ada.fem import Elem
from ada.fem.conversion_utils import centroid_shift_global
from ada.fem.exceptions import FEASolverNotInstalled

if TYPE_CHECKING:
    from ada import FEM, Assembly, Beam, Part, Plate
    from ada.fem.formats.general import FEATypes


class DatFormatReader:
    re_flags = re.MULTILINE | re.DOTALL
    re_int = r"[0-9]{1,9}"
    re_decimal_float = r"[+|-]{0,1}[0-9]{1,9}\.[0-9]{0,6}"
    re_decimal_scientific = r"[+|-]{0,1}[0-9]{1,2}\.[0-9]{5,7}[E|e][\+|\-][0-9]{2}"

    def compile_ff_re(self, list_of_types, separator=None):
        """Create a compiled regex pattern for a specific combination of floats and ints provided"""
        re_str = r"^\s*("
        sep_str = "" if separator is None else separator
        for i, t in enumerate(list_of_types):
            if i == len(list_of_types) - 1:
                sep_str = ""
            if t is int:
                re_str += rf"{self.re_int}{sep_str}\s*"
            elif t is float:
                re_str += rf"(?:{self.re_decimal_scientific}|{self.re_decimal_float}){sep_str}\s*"
            else:
                raise ValueError()
        re_str += r")\n"
        return re.compile(re_str, self.re_flags)

    def read_data_lines(self, dat_file, regex: re.Pattern, start_flag, end_flag=None, split_data=False) -> list:
        """Reads line by line without any spaces to search for strings while disregarding formatting"""
        read_data = False
        results = []
        with open(dat_file, "r") as f:
            for line in f.readlines():
                compact_str = line.replace(" ", "").strip().lower()
                if start_flag in compact_str:
                    read_data = True
                if end_flag is not None and end_flag in compact_str:
                    return results
                if read_data is False:
                    continue
                res = regex.search(line)
                if res is not None:
                    result_data = res.group(1)
                    if split_data:
                        result_data = result_data.split()
                    results.append(result_data)

        return results


def kill_process_tree(proc: subprocess.Popen) -> None:
    """Kill ``proc`` and every process it started.

    A solver is rarely one process: Code_Aster's ``run_aster`` is a batch file (Windows) or script that starts
    Python, which starts the solver, and killing the process ``subprocess`` started leaves the solver running. On
    Windows the tree is killed by ``taskkill /T``; elsewhere ``proc`` leads a session of its own
    (:func:`run_process`) and its process group is killed.
    """
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        import signal

        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run_process(cmd, timeout: float | None = None, **kwargs) -> subprocess.CompletedProcess:
    """``subprocess.run(cmd, capture_output=True, timeout=timeout, **kwargs)``, but on a timeout, a
    ``KeyboardInterrupt`` or any other exception while it runs, the whole process tree ``cmd`` started is killed
    (:func:`kill_process_tree`) before the exception is raised again -- ``subprocess.run`` kills only the process it
    started, and a Ctrl-C left the solver running. A timeout raises :class:`subprocess.TimeoutExpired` with the
    output captured until then. ``timeout`` None waits as long as the process runs."""
    if sys.platform != "win32":
        kwargs.setdefault("start_new_session", True)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_process_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:  # a pipe held open by a process the kill did not reach
            stdout, stderr = None, None
        raise subprocess.TimeoutExpired(proc.args, timeout, output=stdout, stderr=stderr) from None
    except BaseException:
        kill_process_tree(proc)
        try:  # reap it, so no zombie is left behind until this Python exits
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        raise
    finally:
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


class LocalExecute:
    """Backend Component for executing local analysis

    ``timeout``: the seconds the analysis may run (None: no limit). When it is exceeded, or the wait is interrupted
    (Ctrl-C), the solver's whole process tree is killed and :class:`subprocess.TimeoutExpired` (or the interruption)
    is raised (:func:`run_process`). Not for a run started externally (``run_ext``), which is not waited for.
    """

    def __init__(
        self,
        inp_path,
        cpus=2,
        gpus=None,
        run_ext=False,
        metadata=None,
        auto_execute=True,
        excute_locally=True,
        run_in_shell=False,
        timeout: float | None = None,
    ):
        self._inp_path = pathlib.Path(inp_path)
        self._cpus = cpus
        self._gpus = gpus
        self.run_ext = run_ext
        self._metadata = metadata
        self.auto_execute = auto_execute
        self.local_execute = excute_locally
        self.run_in_shell = run_in_shell
        self.timeout = timeout

    def _run_local(self, run_command, stop_command=None, exit_on_complete=True, bat_start_str=None):
        if self._metadata is not None:
            with open(self.inp_path.parent / "analysis_manifest.json", "w") as fp:
                json.dump(self._metadata, fp, indent=4)

        if sys.platform == "linux" or sys.platform == "linux2":
            logger.info("Running on Linux platform.")
            out = run_linux(self, run_command)
        elif sys.platform == "darwin":
            logger.info("Running on macOS platform.")
            out = run_macOS(self, run_command)
        else:  # sys.platform == "win32":
            logger.info("Running on Windows platform.")
            out = run_windows(
                self,
                run_command,
                stop_command,
                exit_on_complete,
                bat_start_str=bat_start_str,
                run_in_shell=self.run_in_shell,
            )

        return out

    def run(self):
        raise NotImplementedError("The run function is not implemented")

    @property
    def analysis_dir(self):
        return self.inp_path.parent

    @property
    def execute_dir(self):
        """Where ``run.bat``/``stop.bat`` are written (``<fea_execute_dir>/<analysis name>`` when the setting is
        given; a relative setting resolves against the process's working directory). The solver itself always
        runs in :attr:`analysis_dir`, the deck's folder."""
        if Config().fea_execute_dir is None:
            return self.analysis_dir
        else:
            return Config().fea_execute_dir / self.analysis_name

    @property
    def analysis_name(self):
        return self.inp_path.stem

    @property
    def inp_path(self):
        return pathlib.Path(self._inp_path)

    @inp_path.setter
    def inp_path(self, value):
        self._inp_path = pathlib.Path(value)

    @property
    def cpus(self):
        return self._cpus

    def get_exe(self, fea_software):
        from ada.fem.formats.general import fem_solver_map

        solver_exe_name = fem_solver_map.get(fea_software, fea_software)
        try:
            exe_path = get_exe_path(fea_software, aliases=(solver_exe_name,))
        except FileNotFoundError:
            exe_path = None

        if exe_path is None:
            msg = (
                f'FEA Solver executable for "{solver_exe_name}" is not found. '
                f"Please make sure that an executable exists at the specified location.\n"
                f"See section about adding FEA solvers to paths "
                f"so that adapy finds them in the readme at https://github.com/Krande/adapy"
            )
            raise FEASolverNotInstalled(msg)

        return exe_path


def is_buffer(obj, mode):
    return ("r" in mode and hasattr(obj, "read")) or ("w" in mode and hasattr(obj, "write"))


@contextmanager
def open_file(path_or_buf, mode="r"):
    if is_buffer(path_or_buf, mode):
        yield path_or_buf
    else:
        with open(path_or_buf, mode) as f:
            yield f


def get_fem_model_from_assembly(assembly: Assembly) -> Part:
    """
    Scans the assembly tree for parts containing FEM elements. If multiple FEM objects are not empty,
    they will be merged
    """
    parts = list(filter(lambda p: p.fem.is_empty() is False, assembly.get_all_parts_in_assembly(True)))

    if len(parts) > 1:
        # Multi-instance model -> concatenate into one FEM (renumbered ids, instance-prefixed
        # set names) so the single-part writers (Code_Aster/MED, Calculix) can emit it.
        from ada.fem.concat import (
            concatenate_fem_to_single_part,
            refuse_assembly_data_the_merge_leaves_behind,
        )

        # The writer goes on to read the assembly's own Bcs, sets and steps from ``assembly``.
        refuse_assembly_data_the_merge_leaves_behind(assembly)
        merged = concatenate_fem_to_single_part(assembly)
        if merged is not None:
            return merged
        parts = list(filter(lambda p: p.fem.is_empty() is False, assembly.get_all_parts_in_assembly(True)))

    if len(parts) == 0:
        raise ValueError("At least 1 part must have a FEM mesh ")

    return parts[0]


_LOGGED_EXE_VARIABLES: set[str] = set()


def _exe_from_deprecated_variable(names: tuple[str, ...], config_key: str) -> pathlib.Path | None:
    """The first old per-solver variable pointing at a file that exists. One pointing nowhere is passed over."""
    for name in names:
        for variable in (f"ADA_{name}_exe", f"ADA_{name.upper()}_EXE"):
            raw = os.getenv(variable)
            if raw is None or not pathlib.Path(raw).exists():
                continue
            message = f"{variable} is deprecated: set [fea] fem_exe_paths.{config_key} in ada_config.toml instead"
            warnings.warn(message, DeprecationWarning, stacklevel=3)
            if variable not in _LOGGED_EXE_VARIABLES:
                _LOGGED_EXE_VARIABLES.add(variable)
                logger.warning(message)
            return pathlib.Path(raw)
    return None


def _exe_on_path(exe_name: str) -> pathlib.Path | None:
    bin_exe_linux = pathlib.Path(sys.prefix) / f"bin/{exe_name}"
    bin_exe_win = pathlib.Path(sys.prefix) / f"Library/bin/{exe_name}.exe"
    bat_bat_win = bin_exe_win.with_suffix(".bat")
    found = (
        shutil.which(exe_name)
        or (bin_exe_linux if bin_exe_linux.exists() else None)
        or shutil.which(f"{exe_name}.exe")
        or (bin_exe_win if bin_exe_win.exists() else None)
        or (bat_bat_win if bat_bat_win.exists() else None)
        or shutil.which(f"{exe_name}.bat")
    )
    return pathlib.Path(found) if found else None


def resolve_solver_exe(
    name, aliases: Sequence[str] = (), default: Callable[[], Any] | None = None
) -> pathlib.Path | None:
    """Where a solver's executable is, the one lookup every caller shares. None when it can't be found.

    In order: ``Config().fea_fem_exe_paths`` (``[fea] fem_exe_paths`` in ada_config.toml, overridden per key by
    ``ADA_FEA_FEM_EXE_PATHS``), then the deprecated per-solver variables, then ``PATH`` and the environment's own bin
    folders, then ``default``, for what only a caller knows, such as an installer's registered location.

    A path from ``Config`` is returned even if nothing is there, so that a mistyped path can be reported and not
    quietly replaced by another installation.
    """
    names = tuple(dict.fromkeys(getattr(n, "value", n) for n in (name, *aliases)))  # callers pass FEATypes as well
    first = names[0]
    table = Config().fea_fem_exe_paths
    for candidate in names:
        if table.get(candidate) is not None:
            return pathlib.Path(table[candidate])

    config_key = next((candidate for candidate in names if candidate in table), first)
    found = _exe_from_deprecated_variable(names, config_key)
    if found is not None:
        return found
    for candidate in names:
        found = _exe_on_path(candidate)
        if found is not None:
            return found
    fallback = default() if default is not None else None
    return pathlib.Path(fallback) if fallback else None


def get_exe_path(fea_type: FEATypes, aliases: Sequence[str] = ()) -> pathlib.Path | None:
    """:func:`resolve_solver_exe`, raising when nothing is known and giving None for a path with nothing at it."""
    found = resolve_solver_exe(fea_type, aliases)
    if found is None:
        exe_name = getattr(fea_type, "value", fea_type)
        raise FileNotFoundError(f'No Path to Executable "{exe_name}.exe" or "{exe_name}.bat" is found')
    return found if found.exists() else None


def str_to_int(s):
    return int(float(s))


def str_to_float(s):
    from ada.core.utils import roundoff

    return roundoff(s)


def get_ff_regex(flag, *args):
    """
    Compile a regex search string for Fortran formatted string input.

    :param flag: Name of keyword flag (ie. the first word on a line of input parameters)
    :param args: Group name for each parameter. Include the character | to signify the parameters is optional.


    :return: Returns a compiled regex search string.. re.compile(..)
    """
    pattern_str = r"^(?P<flag>.*?)" if flag is True else rf"^{flag}"
    counter = 0
    re_in = re.IGNORECASE | re.MULTILINE | re.DOTALL

    def add_key(k):
        if "|" in k:
            return rf'(?: \s*(?P<{k.replace("|", "")}>.*?)|)'
        return rf" \s*(?P<{k}>.*?)"

    for i, key in enumerate(args):
        if isinstance(key, str):
            pattern_str += add_key(key)
            counter += 1
            if counter == 4 and i < len(args) - 1:
                counter = 0
                pattern_str += r"(?:\n|)\s*"
        elif isinstance(key, list):
            for subkey in key:
                pattern_str += add_key(subkey)
            pattern_str += r"(?:\n|)\s*"
        else:
            raise ValueError(f'Unrecognized input type "{type(key)}"')

    if not args:
        pattern_str += add_key("bulk")

    pattern_str += r"(?:(?=^[A-Z]|\Z))"

    return re.compile(pattern_str, re_in)


def _overwrite_dir(analysis_dir):
    from send2trash import send2trash

    logger.info("Removing old files before copying new")
    if Config().general_safe_deletion is True:
        try:
            send2trash(analysis_dir)
        except Exception as e:
            # Analyses run side by side race to create the trash folder (send2trash's makedirs fails
            # with "File exists"); delete the old run outright rather than keep it.
            logger.warning(f"Could not move {analysis_dir} to the trash ({e}); deleting it")
    if analysis_dir.exists():
        shutil.rmtree(analysis_dir, ignore_errors=True)
    if analysis_dir.exists():
        # A solver reading the old run's files (Code_Aster appends to an existing result file and then
        # fails on a field already in it) is worse than stopping here.
        raise IOError(f"Could not remove the previous analysis in {analysis_dir}")

    os.makedirs(analysis_dir, exist_ok=True)


def _lock_check(analysis_dir):
    lck_file = (analysis_dir / analysis_dir.stem).with_suffix(".lck")
    if lck_file.is_file():
        raise IOError(
            f'Found lock-file:\n\n"{lck_file}"\n\nThis indicates that an analysis is running.'
            "Please stop analysis and try again"
        )
    if (analysis_dir / "ada.lck").is_file():
        raise IOError(
            f'Found ADA lock-file:\n\n"{analysis_dir}\\ada.lck"\n\nThis indicates that the analysis folder is'
            f" locked Please removed ADA lock file if this is not the case and try again"
        )


def folder_prep(scratch_dir, analysis_name, overwrite):
    if scratch_dir is None:
        scratch_dir = pathlib.Path(Config().fea_scratch_dir)
    else:
        scratch_dir = pathlib.Path(scratch_dir)

    analysis_dir = scratch_dir / analysis_name
    if analysis_dir.is_dir():
        _lock_check(analysis_dir)
        if overwrite is False:
            raise IOError('The analysis folder exists. Please remove folder or pass argument "overwrite=True"')

        _overwrite_dir(analysis_dir)

    os.makedirs(analysis_dir, exist_ok=True)
    return analysis_dir


def _bat_quote(path) -> str:
    """A path for a batch file: quoted (spaces, as in ``C:\\Program Files``) and with ``%`` escaped."""
    return '"' + str(path).replace("%", "%%") + '"'


def _bat_command(cmd, after_call: bool = False) -> str:
    """A command for a batch file. A list is quoted per argument, as ``subprocess`` would pass it; a string is
    taken as an already formed command line. ``%`` is escaped either way (a batch file expands it), twice over
    after ``call``, which expands the line a second time."""
    line = subprocess.list2cmdline([str(c) for c in cmd]) if isinstance(cmd, (list, tuple)) else str(cmd)
    return line.replace("%", "%%%%" if after_call else "%%")


def run_windows(exe: LocalExecute, run_cmd, stop_cmd=None, exit_after=True, bat_start_str=None, run_in_shell=False):
    # run.bat/stop.bat are for re-running or stopping the analysis by hand, so they must work as written: every
    # path quoted, the solver command quoted per argument.
    if bat_start_str is None:
        bat_start_str = f"""echo OFF
for %%* in (.) do set CurrDirName=%%~nx*
title %CurrDirName%
cd /d {_bat_quote(exe.analysis_dir)}
echo ON\ncall {_bat_command(run_cmd, after_call=True)}"""

    if exit_after is False:
        bat_start_str += "\npause"

    start_bat = "run.bat"
    stop_bat = "stop.bat"

    os.makedirs(exe.execute_dir, exist_ok=True)

    with open(exe.execute_dir / start_bat, "w") as d:
        d.write(bat_start_str + "\nEXIT")

    # Only a solver with a stop command (Abaqus) gets a stop.bat. The scripts stay in execute_dir/<name>: a copy at the
    # root of fea_execute_dir would be overwritten by every analysis and name only the last one.
    if stop_cmd is not None:
        with open(exe.execute_dir / stop_bat, "w") as d:
            d.write(f"cd /d {_bat_quote(exe.analysis_dir)}\n{_bat_command(stop_cmd)}")

    # The scripts are for re-running or stopping an analysis by hand; the solver itself is started by run_tool.
    return run_tool(exe, run_cmd, "Windows")


def run_linux(exe, run_cmd):
    # A command given as a list is already split (and may hold paths with spaces).
    return run_tool(exe, run_cmd if isinstance(run_cmd, (list, tuple)) else run_cmd.split(), "Linux")


def run_tool(exe: LocalExecute, run_cmd, platform):
    fem_tool_name = type(exe).__name__.replace("Execute", "")
    # errors="replace" — Code Aster's stdout occasionally emits bytes
    # outside UTF-8 (eg. Latin-1 fragments in mumps/scotch messages);
    # without an error handler subprocess.run raises UnicodeDecodeError
    # AFTER the solver has already finished, masking the actual result.
    props = dict(
        cwd=exe.analysis_dir,
        env=os.environ,
        universal_newlines=True,
        encoding="utf-8",
        errors="replace",
    )
    if exe.auto_execute is False:
        return None

    print(80 * "-")
    print(f'Starting {fem_tool_name} simulation "{exe.analysis_name}" (on {platform}) using {exe.cpus} cpus')
    if exe.run_ext is True:
        out = subprocess.Popen(run_cmd, **props)
        print(f"Note! This starts {fem_tool_name} in an external window on a separate thread.")
    else:
        # run_directly_on_windows(run_cmd, props, exe)
        out = run_process(run_cmd, timeout=getattr(exe, "timeout", None), **props)
        print(f'Finished {fem_tool_name} simulation "{exe.analysis_name}"')
    print(80 * "-")
    return out


def run_directly_on_windows(run_cmd, props, exe):
    rstr = ""
    for out in execute(cmd=run_cmd, **props):
        print(out)
        rstr += out
    with open(exe.execute_dir / "run.log", "w") as f:
        f.write(rstr)


def execute(cmd, cwd, encoding, **kwargs):
    popen = subprocess.Popen(cmd, stdout=subprocess.PIPE, cwd=cwd, encoding=encoding)
    for stdout_line in popen.stdout:
        try:
            yield stdout_line.strip()
        except UnicodeDecodeError as e:
            logger.error(e)
            continue

    popen.stdout.close()
    return_code = popen.wait()
    if return_code:
        raise subprocess.CalledProcessError(return_code, cmd)


def run_macOS(exe, run_cmd):
    raise NotImplementedError()


def interpret_fem_format_from_path(fem_path: str | pathlib.Path):
    from ada.fem.formats.general import FEATypes

    suffix = pathlib.Path(fem_path).suffix.lower()

    fem_type = None
    if suffix in (".fem", ".sif", ".sin"):
        fem_type = FEATypes.SESAM
    elif suffix in (".inp", ".odb"):
        fem_type = FEATypes.ABAQUS
    elif suffix in (".frd",):
        fem_type = FEATypes.CALCULIX
    elif suffix in (".rmed", ".med"):
        fem_type = FEATypes.CODE_ASTER
    elif suffix in (".rad", ".radanim"):
        fem_type = FEATypes.OPENCOURANT
    else:
        logger.error(f'unrecognized suffix "{suffix}"')

    return fem_type


def should_convert(res_path, overwrite):
    run_convert = True
    if res_path is not None:
        if res_path.exists() is True:
            run_convert = False
    if run_convert is True or overwrite is True:
        return True
    else:
        return False


def convert_shell_elem_to_plates(
    elem: Elem, parent: Part, mat_dict: dict | None = None, detached: bool = False
) -> list[Plate]:
    from ada import Plate
    from ada.base.types import GeomRepr
    from ada.core.vector_utils import is_coplanar

    plates = []
    fem_sec = elem.fem_sec
    # A shell element not covered by any *SHELL SECTION (e.g. rigid/auxiliary elements in
    # box_rigid / element_elset) has no fem_sec — it can't become a plate (no thickness or
    # material), so skip it rather than crashing the whole FEM->objects conversion.
    if fem_sec is None or fem_sec.material is None:
        logger.warning(f"Shell element {elem.id} has no section/material; skipping plate conversion")
        return []
    # 2D continuum elements (e.g. axisymmetric/plane CAX4P with a *Solid Section) share the
    # QUAD/TRI shape with true shells, so they reach the shell iterator — but they carry a
    # SOLID section with no thickness and are not plates. Skip them.
    if fem_sec.type == GeomRepr.SOLID or getattr(fem_sec, "thickness", None) is None:
        logger.warning(f"Shell-shaped element {elem.id} has a solid/thickness-less section; not a plate, skipping")
        return []
    fem_sec.material.parent = parent
    # ``mat_dict`` (name -> consolidated material) must be shared across all
    # shells of the part. A fresh dict per element made the cache useless,
    # so ``materials.add`` was called once per shell — each call re-scans
    # the target material's growing refs list, turning shell->plate
    # conversion into an O(elements x refs) blow-up (the dominant cost of
    # FEM->objects on large meshes; ~190M id() calls / 3000 plates).
    if mat_dict is None:
        mat_dict = {}

    new_mat = mat_dict.get(fem_sec.material.name, None)
    if new_mat is None:
        new_mat = parent.materials.add(fem_sec.material.copy_to(fem_sec.material.name, parent=parent))
        mat_dict[fem_sec.material.name] = new_mat

    if len(elem.nodes) == 4:
        if is_coplanar(
            *elem.nodes[0].p,
            *elem.nodes[1].p,
            *elem.nodes[2].p,
            *elem.nodes[3].p,
        ):
            plates.append(
                Plate.from_fem_shell(
                    f"sh{elem.id}",
                    [n.p for n in elem.nodes],
                    fem_sec.thickness,
                    mat=new_mat,
                    parent=parent,
                    detached=detached,
                )
            )
        else:
            el_n1 = [elem.nodes[0].p, elem.nodes[1].p, elem.nodes[2].p]
            el_n2 = [elem.nodes[0].p, elem.nodes[2].p, elem.nodes[3].p]
            plates.append(
                Plate.from_fem_shell(
                    f"sh{elem.id}", el_n1, fem_sec.thickness, mat=new_mat, parent=parent, detached=detached
                )
            )
            plates.append(
                Plate.from_fem_shell(
                    f"sh{elem.id}_1",
                    el_n2,
                    fem_sec.thickness,
                    mat=new_mat,
                    parent=parent,
                    detached=detached,
                )
            )
    else:
        try:
            plates.append(
                Plate.from_fem_shell(
                    f"sh{elem.id}",
                    [n.p for n in elem.nodes],
                    fem_sec.thickness,
                    mat=fem_sec.material,
                    parent=parent,
                    detached=detached,
                )
            )
        except BaseException as e:
            logger.error(f"Unable to convert {elem.id=} to plate due to {e}")

    return plates


def shell_elem_to_plate_entries(elem: Elem, part: Part, mat_dict: dict) -> list[tuple]:
    """Gather the plate build-entries for one shell element, mirroring
    :func:`convert_shell_elem_to_plates` exactly (section guards + warnings, material
    consolidation via ``mat_dict``, coplanarity split of warped quads, and the
    tri-branch material quirk / try/except). Returns ``(name, pts (k,3), thickness,
    material, catch_errors)`` tuples — one per output plate, in element order — or
    ``[]`` to skip the element. The geometry is deferred so a caller can batch the
    orientation math per arity (:func:`build_plates_from_entries`)."""
    import numpy as np

    from ada.base.types import GeomRepr
    from ada.core.vector_utils import is_coplanar

    fem_sec = elem.fem_sec
    if fem_sec is None or fem_sec.material is None:
        logger.warning(f"Shell element {elem.id} has no section/material; skipping plate conversion")
        return []
    if fem_sec.type == GeomRepr.SOLID or getattr(fem_sec, "thickness", None) is None:
        logger.warning(f"Shell-shaped element {elem.id} has a solid/thickness-less section; not a plate, skipping")
        return []
    fem_sec.material.parent = part
    new_mat = mat_dict.get(fem_sec.material.name, None)
    if new_mat is None:
        new_mat = part.materials.add(fem_sec.material.copy_to(fem_sec.material.name, parent=part))
        mat_dict[fem_sec.material.name] = new_mat

    t = fem_sec.thickness
    nodes = elem.nodes
    if len(nodes) == 4:
        n0, n1, n2, n3 = nodes[0].p, nodes[1].p, nodes[2].p, nodes[3].p
        if is_coplanar(*n0, *n1, *n2, *n3):
            return [(f"sh{elem.id}", np.array((n0, n1, n2, n3), dtype=float), t, new_mat, False)]
        return [
            (f"sh{elem.id}", np.array((n0, n1, n2), dtype=float), t, new_mat, False),
            (f"sh{elem.id}_1", np.array((n0, n2, n3), dtype=float), t, new_mat, False),
        ]
    # The scalar path binds the tri branch to the raw (unconsolidated) section
    # material and wraps it in try/except — both preserved.
    return [(f"sh{elem.id}", np.array([n.p for n in nodes], dtype=float), t, fem_sec.material, True)]


def build_plates_from_entries(entries: list[tuple], part: Part, detached: bool = False) -> list:
    """Build the Plates for a list of :func:`shell_elem_to_plate_entries` entries with
    the orientation/projection math vectorized once per polygon arity
    (:meth:`CurvePoly2d.from_fem_shells_batch` — same floating-point ops as the scalar
    ``from_fem_shell``, batched — removing ~1/3 of the FEM->concept wall time on large
    shell meshes). Rows the bulk math escapes (degenerate corners/edges) fall back to
    the scalar constructor. Result order matches ``entries``."""
    import numpy as np

    from ada import Plate
    from ada.api.curves import CurvePoly2d

    polys: list = [None] * len(entries)
    by_k: dict[int, list[int]] = {}
    for i, e in enumerate(entries):
        by_k.setdefault(e[1].shape[0], []).append(i)
    for _k, idxs in by_k.items():
        batch = CurvePoly2d.from_fem_shells_batch(np.stack([entries[i][1] for i in idxs]), parent=part)
        for i, poly in zip(idxs, batch):
            polys[i] = poly

    plates = []
    for (name, pts, t, mat, catch_errors), poly in zip(entries, polys):
        try:
            if poly is None:
                pl = Plate.from_fem_shell(name, [q for q in pts], t, mat=mat, parent=part, detached=detached)
            else:
                pl = Plate(name, poly, t, mat=mat, parent=part, detached=detached)
        except BaseException as e:
            if not catch_errors:
                raise
            logger.error(f"Unable to convert {name} to plate due to {e}")
            continue
        plates.append(pl)
    return plates


def convert_part_shell_elements_to_plates(p: Part) -> Plates:
    """Shell elements -> Plates, with the per-element orientation math vectorized.

    A gather pass mirrors :func:`convert_shell_elem_to_plates` exactly (section
    guards + warnings, material consolidation, coplanarity split of warped quads, the
    tri-branch material quirk and its try/except), producing one entry per output
    plate in element order; the geometry then runs once per polygon arity through
    :meth:`CurvePoly2d.from_fem_shells_batch`.
    """
    mat_dict: dict = {}  # shared cache; a per-element dict was O(N²) — see the note above
    entries: list[tuple] = []
    for elem in p.fem.elements.shell:
        entries.extend(shell_elem_to_plate_entries(elem, p, mat_dict))
    return Plates(build_plates_from_entries(entries, p), parent=p)


def convert_part_elem_bm_to_beams(p: Part) -> Beams:
    return Beams(list(iter_line_elems_as_beams(p.fem.elements.lines, p)), parent=p)


#: Below this distance (m) the two ends of a line element are one point: it has no axis to be a beam along.
ZERO_LENGTH_TOL = 1e-9

#: The conversion report keyword of a line element that is left out for having no length.
ZERO_LENGTH_KEYWORD = "Zero-length beam element"


class ZeroLengthBeamElement(ValueError):
    """A line element whose ends are one point, its end offsets included: no direction to be a beam along."""

    def __init__(self, elem_id):
        self.elem_id = elem_id
        super().__init__(
            f"line element {elem_id} has both ends at the same point (its end offsets included): no beam axis"
        )


def iter_line_elems_as_beams(elems, parent: Part, prefix="bm"):
    """:func:`line_elem_to_beam` of each element, leaving out those with no length (:class:`ZeroLengthBeamElement`):
    one such element must not stop the conversion of a model. Each left out is recorded by id as omitted in the
    conversion report, and the lot said in one warning."""
    from ada.fem.formats import conversion_report

    skipped = []
    for elem in elems:
        try:
            yield line_elem_to_beam(elem, parent, prefix)
        except ZeroLengthBeamElement as e:
            skipped.append(e.elem_id)
            conversion_report.current().omitted(
                "fem to concepts", ZERO_LENGTH_KEYWORD, str(e.elem_id), "both ends at the same point: no beam axis"
            )
    if skipped:
        shown = ", ".join(str(i) for i in skipped[:10]) + (", ..." if len(skipped) > 10 else "")
        logger.warning(
            f"{len(skipped)} line element(s) of {parent.name!r} have both ends at the same point (end offsets "
            f"included) and are left out of the beams: {shown}"
        )


def line_elem_to_beam(elem: Elem, parent: Part, prefix="bm") -> Beam:
    """Convert FEM line element to Beam.

    An element whose nodes are one point but whose end offsets are not (its length is all offset) is the beam
    between the offset ends, with no offset of its own. One whose ends are one point either way raises
    :class:`ZeroLengthBeamElement` (:func:`iter_line_elems_as_beams` leaves it out and says so)."""
    from ada import Beam

    n1 = elem.nodes[0]
    n2 = elem.nodes[-1]
    e1 = None
    e2 = None
    elem.fem_sec.material.parent = parent
    p1 = np.asarray(n1.p, dtype=float)
    p2 = np.asarray(n2.p, dtype=float)
    ecc = elem.eccentricity if Config().fem_convert_options_fem2concepts_include_ecc is True else None
    if float(np.linalg.norm(p2 - p1)) <= ZERO_LENGTH_TOL:
        return _beam_between_offset_ends(elem, parent, prefix, p1, p2, ecc)
    if ecc is not None:
        # NEGATED, whole. Beam.e1/e2 are not applied as written: the geometry
        # path runs them through BeamJustification.curve_offset_local, which
        # does `off = -e` ("local offsets start from -e"). An eccentricity is
        # a global offset from the node to the beam end and has to end up
        # applied as given, so it goes in with its sign flipped.
        #
        # This used to negate only y and z, behind a comment admitting it had
        # been tested on one case. That cancels the -e convention on those two
        # axes and leaves x inverted: measured on four stiffeners with a known
        # offset, the vector actually applied came back (-ex, +ey, +ez). Only
        # an x-offset beam was placed on the wrong side of its plate, which is
        # why it went unnoticed.
        if ecc.end1 is not None and ecc.end1.node.id == n1.id:
            e1 = tuple(-float(v) for v in ecc.end1.ecc_vector)
        if ecc.end2 is not None and ecc.end2.node.id == n2.id:
            e2 = tuple(-float(v) for v in ecc.end2.ecc_vector)

    if elem.fem_sec.section.type == "GENBEAM":
        logger.error(f"Beam elem {elem.id}  uses a GENBEAM which might not represent an actual cross section")

    bm = Beam(
        f"{prefix}{elem.id}",
        n1,
        n2,
        sec=elem.fem_sec.section,
        mat=elem.fem_sec.material,
        up=elem.fem_sec.local_z,
        e1=e1,
        e2=e2,
        parent=parent,
    )
    # The offset in a file runs to the section CENTROID; Beam.e1/e2 move the profile ORIGIN, and the
    # geometry path adds the centroid's place against the origin back on top of ``-e``
    # (``curve_offset_local``). For an angle or a T that is not zero, so the file's offset becomes
    # ``e = centroid_shift - ecc``; without it a beam written with an HP's GECCEN read back
    # (and was drawn) one centroid-to-origin distance away from where the file put it.
    if e1 is not None or e2 is not None:
        shift = centroid_shift_global(elem)
        if np.any(shift):
            if e1 is not None:
                bm.e1 = tuple(float(v) for v in shift + np.asarray(e1))
            if e2 is not None:
                bm.e2 = tuple(float(v) for v in shift + np.asarray(e2))
    else:
        _state_zero_offset_to_centroid(bm, elem)
    return bm


def _state_zero_offset_to_centroid(bm: Beam, elem: Elem, axis=None) -> None:
    from ada.api.beams.justification import beam_no_offset_reference

    if beam_no_offset_reference() == "origin":
        # An element with no offset has its centroid on its nodes. A beam with none would have its profile
        # ORIGIN there under ``geom_beam_no_offset_reference = "origin"``, so an angle or a T states the zero
        # offset to its centroid instead: ``e = centroid_shift`` (the ``ecc = 0`` case of the rule above).
        shift = centroid_shift_global(elem, axis)
        if np.any(shift):
            bm.e1 = tuple(float(v) for v in shift)
            bm.e2 = tuple(float(v) for v in shift)


def _beam_between_offset_ends(elem: Elem, parent: Part, prefix: str, p1, p2, ecc) -> Beam:
    """The beam of an element whose nodes are one point: from node + offset to node + offset (an offset runs from
    the node to the section centroid), with no offset of its own, so neither its length nor its offsets count
    twice. Raises :class:`ZeroLengthBeamElement` when the ends are one point all the same."""
    from ada import Beam

    end1, end2 = p1.copy(), p2.copy()
    if ecc is not None:
        if ecc.end1 is not None and ecc.end1.node.id == elem.nodes[0].id:
            end1 = end1 + np.asarray(ecc.end1.ecc_vector, dtype=float)
        if ecc.end2 is not None and ecc.end2.node.id == elem.nodes[-1].id:
            end2 = end2 + np.asarray(ecc.end2.ecc_vector, dtype=float)
    if float(np.linalg.norm(end2 - end1)) <= ZERO_LENGTH_TOL:
        raise ZeroLengthBeamElement(elem.id)
    if elem.fem_sec.section.type == "GENBEAM":
        logger.error(f"Beam elem {elem.id}  uses a GENBEAM which might not represent an actual cross section")
    bm = Beam(
        f"{prefix}{elem.id}",
        tuple(float(v) for v in end1),
        tuple(float(v) for v in end2),
        sec=elem.fem_sec.section,
        mat=elem.fem_sec.material,
        up=elem.fem_sec.local_z,
        parent=parent,
    )
    _state_zero_offset_to_centroid(bm, elem, axis=end2 - end1)
    return bm


def convert_part_objects(p: Part, skip_plates, skip_beams, merge=False, reconstruct_surfaces=False):
    from ada.api.containers import Beams, Plates
    from ada.config import Config

    # Hold the mesh as packed arrays during conversion (the peak-memory tier) when
    # enabled, so a large FEM doesn't keep millions of Node/Elem objects resident
    # alongside the Beams/Plates being built.
    if Config().meshing_array_backed and p.fem is not None and len(p.fem.nodes) > 0:
        from ada.api.mesh.containers import ArrayNodes, to_array_backed

        if not isinstance(p.fem.nodes, ArrayNodes):
            to_array_backed(p.fem)

    if skip_plates is False:
        if reconstruct_surfaces:
            # Recover smooth structured quad panels as single curved plates;
            # non-reconstructable elements fall back to flat plates (coplanar-
            # merged when ``merge`` is on). See surface_reconstruction.py.
            from ada.fem.formats.surface_reconstruction import (
                reconstruct_shell_surfaces,
            )

            p._plates = Plates(reconstruct_shell_surfaces(p, merge_fallback=merge), parent=p)
        else:
            plates = convert_part_shell_elements_to_plates(p)
            if merge:
                from ada.fem.formats.concept_merge import merge_coplanar_plates

                plates = Plates(merge_coplanar_plates(list(plates), p), parent=p)
            p._plates = plates
    if skip_beams is False:
        beams = convert_part_elem_bm_to_beams(p)
        if merge:
            from ada.fem.formats.concept_merge import merge_colinear_beams

            beams = Beams(merge_colinear_beams(list(beams), p), parent=p)
        p._beams = beams


def default_fem_res_path(
    name, scratch_dir=None, analysis_dir=None, fem_format=None
) -> dict[FEATypes, pathlib.Path] | str:
    from ada.fem.formats.general import FEATypes

    if scratch_dir is None and analysis_dir is None:
        scratch_dir = Config().fea_scratch_dir

    base_path = scratch_dir / name / name if analysis_dir is None else analysis_dir / name
    fem_format_map = {
        FEATypes.CODE_ASTER: base_path.with_suffix(".rmed"),
        FEATypes.ABAQUS: base_path.with_suffix(".odb"),
        FEATypes.CALCULIX: base_path.with_suffix(".frd"),
        FEATypes.SESAM: (base_path.parent / f"{name}R1").with_suffix(".SIN"),
        # Usfos is write-only: its ".fem" is the input deck, and there is no executor or result reader.
        FEATypes.XDMF: base_path.with_suffix(".xdmf"),
        FEATypes.OPENCOURANT: base_path.with_suffix(".radanim"),
    }

    if fem_format is None:
        return fem_format_map

    return fem_format_map.get(fem_format)


def default_fem_inp_path(name, scratch_dir=None, analysis_dir=None):
    from ada.fem.formats.general import FEATypes

    base_path = scratch_dir / name / name if analysis_dir is None else analysis_dir / name
    return {
        FEATypes.CODE_ASTER: base_path.with_suffix(".export"),
        FEATypes.ABAQUS: base_path.with_suffix(".inp"),
        FEATypes.CALCULIX: base_path.with_suffix(".inp"),
        FEATypes.SESAM: (base_path.parent / f"{name}T1").with_suffix(".FEM"),
        FEATypes.USFOS: base_path.with_suffix(".raf"),
        FEATypes.OPENCOURANT: base_path.parent / f"{name}_0000.rad",
    }


#: What every finding about an offset beam a writer cannot hold is filed under.
BEAM_ECC_KEYWORD = "Beam eccentricity"


def report_unwritten_beam_ecc(fem: FEM, stage: str, why: str) -> int:
    """Record, once per construct, the beam end offsets a writer has no way to write.

    A beam that GeniE places flush against its plate (or that carries an explicit ``e1``/``e2``) reaches
    the FEM as an eccentricity on its line elements. A target that has nowhere to put one -- CalculiX's
    and Code_Aster's beam elements sit on the node line -- would otherwise write the member on that line
    without a word, and the model is too soft (issue #419: 1.557 mm against 2.840 mm in Abaqus).
    Returns how many elements carried one.
    """
    from ada.fem.formats import conversion_report

    report = conversion_report.current()
    n = 0
    for el in fem.elements.lines_ecc:
        n += 1
        report.omitted(stage, BEAM_ECC_KEYWORD, str(el.id), why)
    return n
