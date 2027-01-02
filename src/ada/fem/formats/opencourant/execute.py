"""Run an OpenCourant analysis: the starter (model check + restart file) then the engine (time integration)."""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

from ..utils import LocalExecute, get_exe_path, run_process

#: Executable names in the ``opencourant`` conda package (linux-64, gfortran build).
STARTER_EXE = "starter_linux64_gf"
ENGINE_EXE = "engine_linux64_gf"

#: The saved output of each, in the analysis folder.
STARTER_LOG = "starter.log"
ENGINE_LOG = "engine.log"


def run_opencourant(
    inp_path,
    cpus=2,
    gpus=None,
    run_ext=False,
    metadata=None,
    execute=True,
    exit_on_complete=True,
    run_in_shell=False,
    timeout=None,
):
    """``inp_path`` is the starter deck ``<name>_0000.rad`` (the engine deck sits beside it)."""
    exe = OpenCourantExecute(
        inp_path,
        cpus=cpus,
        gpus=gpus,
        run_ext=run_ext,
        metadata=metadata,
        auto_execute=execute,
        run_in_shell=run_in_shell,
        timeout=timeout,
    )
    return exe.run(exit_on_complete=exit_on_complete)


def check_opencourant_run(run_dir: str | os.PathLike) -> None:
    """Raise :class:`~ada.fem.exceptions.fea_execution.FEASolveFailed` unless the saved output of the run in
    ``run_dir`` says it finished: no "ERROR TERMINATION" or "INPUT ERROR" in the starter's (``starter.log``), and
    "NORMAL TERMINATION" in the engine's (``engine.log``). ``code`` is ``"starter_failed"`` or ``"engine_failed"``.

    An engine that stops leaves the animation states up to there, which read as a shorter analysis.
    """
    run_dir = pathlib.Path(run_dir)
    starter = _read(run_dir / STARTER_LOG)
    if starter is None or "ERROR TERMINATION" in starter or "INPUT ERROR" in starter:
        raise _failed("starter", run_dir / STARTER_LOG, starter)
    engine = _read(run_dir / ENGINE_LOG)
    if engine is None or "NORMAL TERMINATION" not in engine:
        raise _failed("engine", run_dir / ENGINE_LOG, engine)


def check_previous_opencourant_run(run_dir: str | os.PathLike) -> None:
    """:func:`check_opencourant_run` for an earlier run, before its .radanim is reused. One with neither log beside it
    was run elsewhere and copied in: there is nothing to judge it by."""
    run_dir = pathlib.Path(run_dir)
    if (run_dir / STARTER_LOG).exists() or (run_dir / ENGINE_LOG).exists():
        check_opencourant_run(run_dir)


def _read(path: pathlib.Path) -> str | None:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else None


def _failed(program: str, log_path: pathlib.Path, text: str | None, returncode: int = 0):
    from ada.fem.exceptions.fea_execution import FEASolveFailed

    if text is None:
        message = f"the {program} left no output"
    else:
        errors = [line.strip() for line in text.splitlines() if "ERROR" in line][:5]
        message = " ".join(errors) or f"no NORMAL TERMINATION in the {program}'s output"
    if returncode:
        message += f" (exit code {returncode})"
    return FEASolveFailed("opencourant", f"{program}_failed", log_path, message)


def _raise_stack_limit():  # pragma: no cover - runs in the child process
    import resource

    try:
        resource.setrlimit(resource.RLIMIT_STACK, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    except (ValueError, OSError):
        pass


class OpenCourantExecute(LocalExecute):
    @property
    def run_name(self) -> str:
        stem = self.inp_path.stem
        return stem[: -len("_0000")] if stem.endswith("_0000") else stem

    def _env(self, starter: pathlib.Path) -> dict:
        env = dict(os.environ)
        env.setdefault("OMP_NUM_THREADS", str(self._cpus))
        env.setdefault("OMP_STACKSIZE", "400m")
        if "RAD_CFG_PATH" not in env:
            cfg = pathlib.Path(starter).resolve().parent.parent / "share" / "opencourant" / "hm_cfg_files"
            if cfg.is_dir():
                env["RAD_CFG_PATH"] = str(cfg)
        return env

    def run(self, exit_on_complete=True):
        name = self.run_name
        if self.auto_execute is False:
            return None

        from ada.fem.exceptions import FEASolverNotInstalled

        try:
            starter = get_exe_path(STARTER_EXE)
            engine = get_exe_path(ENGINE_EXE)
        except FileNotFoundError as e:
            raise FEASolverNotInstalled(str(e)) from None
        # get_exe_path gives None for a configured path with nothing at it; that is a
        # missing solver, not a TypeError from pathlib.Path(None) further down.
        missing = [exe_name for exe_name, exe in ((STARTER_EXE, starter), (ENGINE_EXE, engine)) if exe is None]
        if missing:
            raise FEASolverNotInstalled(
                f"OpenCourant executable(s) not found at the configured path: {', '.join(missing)}"
            )

        cwd = pathlib.Path(self.analysis_dir)
        # What an earlier run left must not be taken for this one's.
        for earlier in (STARTER_LOG, ENGINE_LOG, f"{name}.radanim"):
            (cwd / earlier).unlink(missing_ok=True)
        env = self._env(starter)
        preexec = _raise_stack_limit if sys.platform.startswith("linux") else None
        props = dict(cwd=cwd, env=env, text=True, errors="replace", preexec_fn=preexec, timeout=self.timeout)

        print(80 * "-")
        print(f'Starting OpenCourant simulation "{name}" using {self._cpus} threads')
        st = run_process([str(starter), "-i", f"{name}_0000.rad", "-np", "1"], **props)
        starter_text = st.stdout + st.stderr
        (cwd / STARTER_LOG).write_text(starter_text, encoding="utf-8")
        if st.returncode != 0 or "ERROR TERMINATION" in starter_text or "INPUT ERROR" in starter_text:
            raise _failed("starter", cwd / STARTER_LOG, starter_text, st.returncode)

        en = run_process([str(engine), "-i", f"{name}_0001.rad", "-nt", str(self._cpus)], **props)
        (cwd / ENGINE_LOG).write_text(en.stdout + en.stderr, encoding="utf-8")
        check_opencourant_run(cwd)
        from .results.container import pack_radanim

        pack_radanim(cwd, name)
        print(f'Finished OpenCourant simulation "{name}"')
        print(80 * "-")
        return subprocess.CompletedProcess(en.args, en.returncode, st.stdout + en.stdout, st.stderr + en.stderr)
