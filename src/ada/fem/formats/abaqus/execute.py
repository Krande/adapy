from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess

from ada.fem.exceptions import FEASolverNotInstalled
from ada.fem.formats.utils import LocalExecute, append_suffix, get_exe_path


def get_latest_version():
    from ada.fem.formats.general import FEATypes

    # The executable every run uses ([fea] fem_exe_paths first, then PATH), not only an `abaqus` on PATH:
    # an installation that wrote no Commands folder is run through its own launcher, configured by path.
    try:
        abaqus_exe_path = get_exe_path(FEATypes.ABAQUS)
    except FileNotFoundError:
        abaqus_exe_path = None
    if abaqus_exe_path is None:
        # As every other solver that is not there: callers that run what is installed catch this one.
        raise FEASolverNotInstalled("Unable to find abaqus in the system path")
    # go up to parent dir called EstProducts
    for parent in pathlib.Path(abaqus_exe_path).parents:
        if parent.name == "EstProducts":
            dir_names = [x.name for x in parent.iterdir()]
            return dir_names[0]


def run_abaqus(
    inp_path: pathlib.Path,
    cpus=2,
    gpus=None,
    run_ext=False,
    metadata=None,
    execute=True,
    exit_on_complete=True,
    run_in_shell=False,
    timeout=None,
):
    run_cmd = None
    custom_bat_str = None

    if metadata is None:
        metadata = {}

    # The release is only needed to build a user-subroutine launch script, so it is looked up only then
    # (``dict.get``'s default is evaluated eagerly: every run without Abaqus on PATH failed here).
    aba_version = metadata.get("abaqus_version")
    subr_path = metadata.get("subroutine_path", None)

    if subr_path is not None:
        if aba_version is None:
            aba_version = get_latest_version()
        if isinstance(subr_path, str):
            subr_path = pathlib.Path(subr_path).resolve().absolute()

        if subr_path.exists() is False:
            raise FileNotFoundError(f'Unable to find subroutine file "{subr_path}"')

        subroutine_entry_point_str = create_subroutine_input(inp_path, subr_path, aba_version)

        bat_file_path = (inp_path.parent / "abaqus").with_suffix(".bat")
        with open(bat_file_path, "w") as f:
            f.write(subroutine_entry_point_str)

        run_cmds = [bat_file_path.name, f"job={inp_path.stem}", f"CPUS={cpus}", f"user={subr_path.stem}", "interactive"]
        custom_bat_str = " ".join(run_cmds)

        if gpus is not None:
            custom_bat_str += f" GPUS={gpus}"

    aba_exe = AbaqusExecute(
        inp_path,
        cpus=cpus,
        gpus=gpus,
        run_ext=run_ext,
        metadata=metadata,
        auto_execute=execute,
        run_in_shell=run_in_shell,
        timeout=timeout,
    )
    out = aba_exe.run(exit_on_complete, run_cmd=run_cmd, bat_start_str=custom_bat_str)
    if isinstance(out, subprocess.CompletedProcess):
        # ``interactive`` prints to the screen what Abaqus otherwise writes to the .log
        text = "".join(s for s in (out.stdout, out.stderr) if s)
        (pathlib.Path(inp_path).parent / "run_log.txt").write_text(text, encoding="utf-8")
        check_abaqus_run(inp_path, out.returncode)
    return out


#: The last line of a .sta file (Abaqus/Standard 2021 for a finished static and frequency analysis).
_COMPLETED = "THE ANALYSIS HAS COMPLETED SUCCESSFULLY"
_NOT_COMPLETED = "THE ANALYSIS HAS NOT BEEN COMPLETED"

#: What the launcher says of the job, in the .log or on the screen.
_JOB_COMPLETED = re.compile(r"^\s*Abaqus JOB \S+ COMPLETED", re.IGNORECASE | re.MULTILINE)
_EXITED_WITH_ERRORS = re.compile(r"\bexited with (an )?errors?\b", re.IGNORECASE)


def check_abaqus_run(inp_path: str | os.PathLike, returncode: int | None = None) -> None:
    """Raise :class:`~ada.fem.exceptions.fea_execution.FEASolveFailed` unless Abaqus says the job of ``inp_path``
    finished: the .sta file ends with "THE ANALYSIS HAS COMPLETED SUCCESSFULLY" or, for a job whose .sta says neither
    that nor the opposite, the log says "Abaqus JOB ... COMPLETED".

    A job that stops leaves an .odb with the increments up to there. Warnings don't count: only the verdict does, and
    the same files give the same one when the result is reused later. ``returncode``, of a run just made, is only told.

    The error carries the first ``***ERROR`` message of the .msg (the analysis) or the .dat (the input), and names the
    file it is in. Its ``code`` is ``"analysis_not_completed"``, or ``"NO_STA"`` when no file says how the job ended.
    """
    from ada.fem.exceptions.fea_execution import FEASolveFailed

    job = pathlib.Path(inp_path).with_suffix("")
    sta_path = append_suffix(job, ".sta")
    log_paths = [p for p in (append_suffix(job, ".log"), job.parent / "run_log.txt") if p.exists()]
    sta = _read(sta_path) if sta_path.exists() else ""
    log = "\n".join(_read(p) for p in log_paths)

    completed, stopped = sta.rfind(_COMPLETED), sta.rfind(_NOT_COMPLETED)
    finished = completed > stopped or (completed == stopped == -1 and _JOB_COMPLETED.search(log) is not None)
    if finished and _EXITED_WITH_ERRORS.search(log) is None:
        return

    error_files = [append_suffix(job, ".msg"), append_suffix(job, ".dat"), *log_paths]
    for path in error_files:
        message = _first_error(path)
        if message:
            raise FEASolveFailed("abaqus", "analysis_not_completed", path, message)
    if not sta_path.exists() and not log_paths:
        raise FEASolveFailed("abaqus", "NO_STA", sta_path, "no .sta or .log file: the run's verdict is unknown")
    said = _NOT_COMPLETED if stopped > completed else "no word that the analysis completed"
    if returncode is not None:
        said += f"; exit code {returncode}"
    raise FEASolveFailed("abaqus", "analysis_not_completed", sta_path if sta_path.exists() else log_paths[-1], said)


def check_previous_abaqus_run(inp_path: str | os.PathLike) -> None:
    """:func:`check_abaqus_run` for an earlier run, before its .odb is reused. An .odb with none of the job's other
    files beside it was solved elsewhere and copied in: there is nothing to judge it by."""
    job = pathlib.Path(inp_path).with_suffix("")
    files = [append_suffix(job, end) for end in (".sta", ".msg", ".dat", ".log")] + [job.parent / "run_log.txt"]
    if any(p.exists() for p in files):
        check_abaqus_run(inp_path)


def _read(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _first_error(path: pathlib.Path, max_lines: int = 6) -> str:
    """The first ``***ERROR`` message of a file, with the lines it continues on. Read line by line: a .msg can be
    large."""
    message: list[str] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if message and (not line.strip() or "***" in line or len(message) == max_lines):
                    break
                if message or "***ERROR" in line.upper():
                    message.append(line.strip())
    except OSError:
        return ""
    return " ".join(message)


class AbaqusExecute(LocalExecute):
    def run(self, exit_on_complete=True, run_cmd=None, bat_start_str=None):
        from ada.fem.formats.abaqus.licensing import (
            abaqus_job_tokens,
            abaqus_license_slot,
        )
        from ada.fem.formats.general import FEATypes

        exe_path = self.get_exe(FEATypes.ABAQUS)
        # Lists, so a path with spaces stays one argument (and GPUS= is its own argument; it used to be glued
        # onto CPUS=). The stop command uses the same executable: `abaqus` need not be on PATH.
        gpus = [] if self._gpus is None else [f"GPUS={self._gpus}"]
        if run_cmd is None:
            run_cmd = [str(exe_path), f"job={self.analysis_name}", f"CPUS={self._cpus}", *gpus, "interactive"]
        stop_cmd = [str(exe_path), "terminate", f"job={self.analysis_name}"]
        if not self.auto_execute:
            return self._run_local(run_cmd, stop_cmd, exit_on_complete, bat_start_str)
        # Opt-in (ADA_ABAQUS_LICENSE_WAIT_S): hold the start until the shared pool has this job's
        # tokens (by analysis: an eigen deck needs fewer than a static one), counting the ones our
        # other running jobs hold.
        with abaqus_license_slot(tokens=abaqus_job_tokens(self.inp_path)):
            # An earlier run's word must not be taken for this one's.
            for end in (".sta", ".log"):
                append_suffix(self.analysis_dir / self.analysis_name, end).unlink(missing_ok=True)
            return self._run_local(run_cmd, stop_cmd, exit_on_complete, bat_start_str)


def create_subroutine_input(inp_path, subroutine_path, aba_ver):
    subroutine_path = pathlib.Path(subroutine_path)
    shutil.copy(subroutine_path, inp_path.parent / subroutine_path.name)

    custom_bat_str = create_subroutine_entry_batch(aba_ver=aba_ver)
    return custom_bat_str


def create_subroutine_entry_batch(aba_ver):
    from ada.fem.formats.abaqus.config import AbaqusPaths

    aba_path = AbaqusPaths.abaqus_path_map(aba_ver)
    vs_vars_path = AbaqusPaths.vs_paths()
    intel_vars_path = AbaqusPaths.intel_fort_path()

    return rf"""@echo off
setlocal
set ABA_COMMAND=%~nx0
set ABA_COMMAND_FULL=%~f0
call "{vs_vars_path}\vcvars64.bat"
@call "{intel_vars_path}\vars.bat" -arch intel64 vs2022
"{aba_path}" %*
endlocal
"""
