"""Single ``ada`` console entry point.

Lives in its own top-level package (``ada_cli``) so that running
``ada --help`` does not trigger ``ada/__init__.py``, which pulls in the
full CAD/FEM surface and adds noticeable startup latency. Each
subcommand imports its implementation lazily, so an invocation only
pays for what it uses.

Subcommand layout:

    ada convert IN OUT [--to F] [--from F]   local format conversion
    ada view IN [--renderer ...]      local web viewer (a result file shows its results)
    ada results stats|compare         summarise FEA results / compare two runs (local)
    ada build run|upload|run-and-upload
                                      build artefacts and push to viewer
    ada files list|download|upload|delete   list / transfer / remove blobs in a scope
    ada audit runs|run|log|perf|profile|fetch|logfile|repro|wasm-sweep|parity
                                      query / re-run viewer audit conversions
    ada serve api|worker              run the REST API / worker process
    ada desktop [FILE]                the local viewer in a native window (needs ada-desktop)
    ada dev connections --dir DIR     develop a connection library live in the studio (alias: joints)
    ada viewers                      list the installed viewer bundles (--viewer)
    ada viewer sessions|state|focus-joint|select|clear-selection|camera|open-detail|load-group|find|run|schema
               |joints|groups|detail
                                      drive your open viewer and read clash results (hosted or desktop)
    ada client start|status|stop      the local bridge: let ADA Studio run allowlisted actions here

This listing is the CLI's own claim about its surface, so it is checked against
the parser in tests/core/test_cli_surface_docs.py — as are the README table and
the docs page (docs/cli.md).

Exit codes: 0 success; 2 for anything wrong with the invocation — an argparse
error, a ``CliUsageError`` raised by an implementation, or a bare command with
nothing to act on; 1 when the operation failed or was refused, returned by a command or via an uncaught exception;
3 when ``convert --strict`` found an omission or a suspect finding.
A bare ``ada`` or ``ada <group>`` prints that parser's *full* help rather than a
one-line usage, but it prints it to stderr and still exits 2, because a wrong
invocation must not look like success to a script.
"""

from __future__ import annotations

import argparse
import os
import sys

from ada_cli.build_args import add_provenance_args
from ada_cli.formats import (
    DEFAULT_WRITE_BY_EXT,
    READ_FORMATS,
    RESULT_FORMATS,
    SHARED_WRITE_EXT,
    WRITE_FORMATS,
    format_table_text,
)


def _cmd_convert(args: argparse.Namespace) -> int:
    from ada.api.cli import _cmd_convert as impl

    # The impl owns the exit code: 3 when --strict meets an omission.
    return impl(args)


def _cmd_view(args: argparse.Namespace) -> int:
    from ada.api.cli import _cmd_view as impl

    _use_viewer_bundle(args.viewer)
    impl(args)
    return 0


def _cmd_results_stats(args: argparse.Namespace) -> int:
    from ada.api.cli import _cmd_results_stats as impl

    return impl(args)


def _cmd_results_compare(args: argparse.Namespace) -> int:
    from ada.api.cli import _cmd_results_compare as impl

    return impl(args)


def _cmd_build_run(args: argparse.Namespace) -> int:
    from ada.build.cli import cmd_run

    return cmd_run(args)


def _cmd_build_upload(args: argparse.Namespace) -> int:
    from ada.build.cli import cmd_upload

    return cmd_upload(args)


def _cmd_build_run_and_upload(args: argparse.Namespace) -> int:
    from ada.build.cli import cmd_run_and_upload

    return cmd_run_and_upload(args)


def _cmd_files_list(args: argparse.Namespace) -> int:
    from ada_cli.files import cmd_list

    return cmd_list(args)


def _cmd_files_upload(args: argparse.Namespace) -> int:
    from ada_cli.files import cmd_upload

    return cmd_upload(args)


def _cmd_files_download(args: argparse.Namespace) -> int:
    from ada_cli.files import cmd_download

    return cmd_download(args)


def _cmd_files_delete(args: argparse.Namespace) -> int:
    from ada_cli.files import cmd_delete

    return cmd_delete(args)


def _use_viewer_bundle(name: str | None) -> None:
    """``--viewer``: the installed viewer bundle every viewer this process opens or serves uses.
    Checked here, so a typo fails before anything starts."""
    if name is None:
        return
    from ada.comms.viewer_bundles import ENV_BUNDLE, resolve_viewer_bundle
    from ada_cli import CliUsageError

    try:
        resolve_viewer_bundle(name)
    except ValueError as exc:
        # An unknown bundle is a command-line mistake, so it exits 2 like any
        # other bad flag rather than surfacing as a traceback.
        raise CliUsageError(str(exc)) from None
    os.environ[ENV_BUNDLE] = name


def _cmd_serve_api(args: argparse.Namespace) -> int:
    _use_local_job_opts(args)  # a bad value is refused before the server stack is imported
    from ada.comms.rest.__main__ import run
    from ada.comms.rest.config import ENV_WORKER_SCOPE, WORKER_SCOPE_OWN

    # `ada serve api` is a server the user starts on their own machine, so its worker is theirs
    # (installed Python first). A hosted deployment runs `python -m ada.comms.rest` (shared by
    # default), and an explicit ADA_VIEWER_WORKER_SCOPE still wins here.
    os.environ.setdefault(ENV_WORKER_SCOPE, WORKER_SCOPE_OWN)

    _use_viewer_bundle(args.viewer)
    run()
    return 0


def _cmd_desktop(args: argparse.Namespace) -> int:
    _use_local_job_opts(args)
    from ada_cli.desktop import main_run

    _use_viewer_bundle(args.viewer)
    return main_run(args)


def _cmd_viewers(_args: argparse.Namespace) -> int:
    from ada.comms.viewer_bundles import bundle_dirs, list_viewer_bundles

    bundles = list_viewer_bundles()
    print("builtin  adapy's own viewer, no plugins (the default)")
    for name, b in sorted(bundles.items()):
        forms = ", ".join(f for f, ok in (("served", b.dist), ("single-file", b.embed_zip)) if ok)
        plugins = ", ".join(b.plugins) or "no plugins listed"
        print(f"{name}  {b.title or name} [{forms}] adapy {b.adapy_version or '?'}; {plugins}")
    if not bundles:
        print("(no viewer bundles installed; looked in " + ", ".join(str(d) for d in bundle_dirs()) + ")")
    return 0


def _cmd_serve_worker(_args: argparse.Namespace) -> int:
    from ada.comms.rest.worker import run

    run()
    return 0


class _ListFormatsAction(argparse.Action):
    """``--list-formats``: print the format tables, then exit 0.

    Built like ``--version`` rather than as a flag ``_cmd_convert`` would inspect, for one
    reason: ``convert`` has two *required* positionals, so a plain flag could never be reached
    without the user also naming an input and an output they do not have yet. ``nargs=0`` plus
    ``parser.exit`` short-circuits the parse instead.
    """

    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS, help=None):
        super().__init__(option_strings=option_strings, dest=dest, default=default, nargs=0, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        # stdout, unlike parser.exit()'s own message argument: this is the answer that was asked
        # for, the exit is 0, and it is meant to be piped.
        sys.stdout.write(format_table_text())
        parser.exit(0)


def _format_spec(formats: dict[str, tuple[str, ...]]) -> str:
    """``name (.ext/.ext)`` for each format, in table order."""
    return ", ".join(f"{name} ({'/'.join('.' + e for e in exts)})" for name, exts in formats.items())


def _shared_ext_sentence() -> str:
    """How each extension that more than one FEM format claims is resolved without a flag."""
    parts = []
    for ext, owners in SHARED_WRITE_EXT.items():
        default = DEFAULT_WRITE_BY_EXT[ext]
        others = " or --to ".join(o for o in owners if o != default)
        parts.append(f".{ext} means {default} unless you pass --to {others}")
    return "; ".join(parts)


def _convert_description() -> str:
    """The ``ada convert --help`` blurb, generated from the format tables so it cannot drift."""
    return (
        "Convert an input model to another format. "
        f"Reads: {_format_spec(READ_FORMATS)}. "
        f"Writes: {_format_spec(WRITE_FORMATS)}. "
        "The extension decides the format unless --from/--to overrides it. Two extensions are "
        f"claimed by more than one FEM format, and each has one default owner: {_shared_ext_sentence()}. "
        "OUT always names one file, the chosen format's primary deck, and that exact path is what "
        "you get; extra files the format needs are written beside it under the writer's own "
        "names, and every path written is printed. See --list-formats for the tables laid out."
    )


def _add_log_file(p: argparse.ArgumentParser) -> None:
    """``--log-file``, on every subcommand that initialises ``ada`` and so produces log records.

    Per-subcommand rather than next to the global ``--log-level``, because argparse only accepts a
    parser-level option *before* the subcommand, and ``ada convert in out --log-file x`` is how it
    gets typed.
    """
    p.add_argument(
        "--log-file",
        dest="log_file",
        default=None,
        nargs="?",
        const=_LOG_BESIDE_OUTPUT,
        metavar="PATH",
        help=(
            "Write adapy's log records to this file (truncating it) and leave only warnings and "
            "errors on the console. Without PATH, convert writes <OUT stem>.log beside OUT. "
            "Without the flag, everything at --log-level goes to stderr."
        ),
    )


#: ``--log-file`` given without a path: the log goes beside the command's output.
_LOG_BESIDE_OUTPUT = "<beside output>"


def _log_file_for(args: argparse.Namespace) -> str | None:
    """Where the log goes: ``--log-file PATH``; bare ``--log-file`` beside OUT as
    ``<OUT stem>.log`` (``convert``; a command without OUT logs to ``ada.log``); no flag, the
    console."""
    import pathlib

    given = getattr(args, "log_file", None)
    if given != _LOG_BESIDE_OUTPUT:
        return given
    output = getattr(args, "output", None)
    if not output:
        return "ada.log"
    out = pathlib.Path(output)
    return str(out.with_name(f"{out.stem}.log"))


def _configure_ada_logging(level: str, log_file: str | None) -> None:
    """Apply ``--log-level``/``--log-file`` to the ``ada`` logger.

    With a log file, the console handler is raised to WARNING: the point of asking for a file is
    that the INFO stream is too big to read on a terminal (a 463k-element deck can emit hundreds of
    thousands of lines), while a warning is still something you want to see as it happens.
    """
    import logging
    import pathlib

    import ada

    ada.logger.setLevel(level)
    ada.logger.propagate = False

    if log_file is None:
        return

    path = pathlib.Path(log_file).expanduser()
    if path.parent != pathlib.Path("."):
        path.parent.mkdir(parents=True, exist_ok=True)

    handler = logging.FileHandler(path, mode="w", encoding="utf-8")
    handler.setFormatter(logging.Formatter("[%(asctime)s: %(levelname)s/%(name)s] | %(message)s"))
    ada.logger.addHandler(handler)

    for existing in ada.logger.handlers:
        # FileHandler subclasses StreamHandler, so exclude it (and the one just added) explicitly.
        if isinstance(existing, logging.StreamHandler) and not isinstance(existing, logging.FileHandler):
            existing.setLevel(logging.WARNING)


def _add_convert(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "convert",
        help="Convert between supported CAD/FEM formats (local).",
        description=_convert_description(),
    )
    p.add_argument("input", help="Input file path.")
    p.add_argument(
        "output",
        help=(
            "Output file path. This exact path is the primary file written; any sidecars the "
            "format needs land beside it."
        ),
    )
    p.add_argument(
        "-f",
        "--from",
        dest="from_format",
        default=None,
        choices=tuple(READ_FORMATS),
        metavar="FORMAT",
        help=(
            "Read the input as this format instead of inferring it from the extension. "
            f"One of: {', '.join(READ_FORMATS)}."
        ),
    )
    p.add_argument(
        "-t",
        "--to",
        dest="to_format",
        default=None,
        choices=tuple(WRITE_FORMATS),
        metavar="FORMAT",
        help=(
            "Write this format instead of inferring it from the output extension. "
            f"One of: {', '.join(WRITE_FORMATS)}."
        ),
    )
    p.add_argument(
        "--list-formats",
        action=_ListFormatsAction,
        help="Print the read/write format tables and exit.",
    )
    p.add_argument("--split", action="store_true", help="Split ACIS/SAT bodies into individual faces.")
    p.add_argument("--limit", type=int, default=None, help="Limit number of geometries (debugging).")
    p.add_argument(
        "--superelement",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Sesam super element number: written as the deck's IDENT SELTYP and used to name the "
            "file <prefix>T<N>.FEM. Without it the T-number in OUT decides "
            "(myPrefixT10.FEM -> 10), then what the input says (a .SIN's superelement, a .FEM's "
            "IDENT SELTYP), then an R<n>/T<n> in the input's name, and with none of those it is 1."
        ),
    )
    p.add_argument(
        "--super-element",
        dest="super_element",
        action="append",
        default=None,
        metavar="SEL",
        help=(
            "Sesam .SIN only: convert just this superelement (type number 12, type.instance 12.1 "
            "or Xtract's label SEL12.IND1), written to OUT as given. Repeat it to convert several, "
            "each to <OUT stem>T<n><OUT suffix>. Without it an assembly SIN is written as one "
            "such file per first-level superelement with a mesh."
        ),
    )
    p.add_argument(
        "--merge",
        action="store_true",
        help=(
            "Sesam .SIN assembly only: write all first-level superelements, placed by their "
            "transforms and numbered by type number, as ONE file at OUT, with the top level's "
            "SELTYP."
        ),
    )
    p.add_argument(
        "--sestra-inp",
        dest="sestra_inp",
        action="store_true",
        help=(
            "sesam output only: also write a Sestra control file (sestra.inp) beside OUT, made by adapy from "
            "the model's first step and pointing at the super element written. By default only the FEM "
            "file is written."
        ),
    )
    p.add_argument(
        "--binary-acis",
        dest="binary_acis",
        action="store_true",
        help=(
            "gnx output only: store the ACIS body as binary SAB (acisGeometry.sab), as GeniE V9.3 does "
            "with 'Write ACIS files in binary format' on. GeniE before V9.3 opens such a workspace as an "
            "empty model, so the default is text."
        ),
    )
    p.add_argument(
        "--strict",
        action="store_true",
        help=(
            "Exit 3 if anything in the input could not be written to the output. "
            "Approximations alone do not fail; the deck and the report are written either way."
        ),
    )
    _add_log_file(p)
    p.set_defaults(func=_cmd_convert, needs_ada_logging=True)


def _result_ext_spec() -> str:
    return ", ".join("." + e for exts in RESULT_FORMATS.values() for e in exts)


def _add_super_element(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--super-element",
        dest="super_element",
        action="append",
        default=None,
        metavar="SEL",
        help=(
            "Sesam .SIN only: read this superelement instead of the whole assembly, as a type "
            "number (12), type.instance (12.1) or Xtract's label (SEL12.IND1). Repeat it to read "
            "several, merged like the whole assembly."
        ),
    )


def _add_viewer_bundle_opt(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--viewer",
        default=None,
        metavar="NAME",
        help="An installed viewer bundle (adapy's viewer built with plugins; see `ada viewers`). "
        "Default: $ADA_VIEWER_BUNDLE, else the built-in viewer.",
    )


def _add_local_job_opts(p: argparse.ArgumentParser) -> None:
    """The queue-less server's job limits (it runs every job in its own environment)."""
    p.add_argument(
        "--max-jobs",
        default=None,
        type=int,
        metavar="N",
        help="Without a job queue: how many jobs run at once; the rest wait in order. Wins over the saved "
        "setting and is saved. Same as $ADA_LOCAL_JOB_PROCESSES; unset: the saved setting, else half the cores "
        "(at most 4).",
    )
    p.add_argument(
        "--cpu-budget",
        default=None,
        metavar="CORES",
        help="Without a job queue: the CPU the running jobs share -- cores (4), a fraction (0.5) or a "
        "percentage (50%%). Wins over the saved setting and is saved. Same as $ADA_LOCAL_JOB_CPU_BUDGET; unset: "
        "the saved setting, else every core.",
    )


def _use_local_job_opts(args: argparse.Namespace) -> None:
    """Hand the flags to the server through its environment (it may run in a child process).

    A value out of range is a usage error (exit 2, as docs/cli.md says): changing the command line
    fixes it.
    """
    from ada.comms.rest.local_queue import (
        ENV_CPU_BUDGET,
        ENV_MAX_PARALLEL,
        parse_cpu_budget,
        parse_max_parallel,
    )
    from ada_cli import CliUsageError

    max_jobs = getattr(args, "max_jobs", None)
    cpu_budget = getattr(args, "cpu_budget", None)
    for flag, value, parse in (
        ("--max-jobs", max_jobs, parse_max_parallel),
        ("--cpu-budget", cpu_budget, parse_cpu_budget),
    ):
        if value is None:
            continue
        try:
            parse(value)
        except ValueError as exc:
            raise CliUsageError(f"{flag}: {exc}") from None
    # Only once both are valid, so a refused command line leaves the environment as it was.
    if max_jobs is not None:
        os.environ[ENV_MAX_PARALLEL] = str(max_jobs)
    if cpu_budget is not None:
        os.environ[ENV_CPU_BUDGET] = str(cpu_budget)


def _add_viewers(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("viewers", help="List the installed viewer bundles (`--viewer`, $ADA_VIEWER_BUNDLE).")
    p.set_defaults(func=_cmd_viewers)


def _add_viewer_opts(p: argparse.ArgumentParser, renderers: tuple[str, ...]) -> None:
    p.add_argument("--renderer", default="react", choices=renderers)
    p.add_argument(
        "--runtime",
        choices=("local", "static", "wsock"),
        default=None,
        help=(
            "The viewer: local (default; the per-user local viewer, started if needed, as `ada desktop` "
            "runs it), static (the viewer page with the model inlined) or wsock (the websocket viewer, "
            "deprecated). Default: $ADA_VIEWER_RUNTIME, else local."
        ),
    )
    p.add_argument("--host", default="localhost", help="--runtime wsock only: the websocket server's host.")
    p.add_argument("--ws-port", type=int, default=8765, help="--runtime wsock only: the websocket port.")


def _add_view(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "view",
        help="Open the built-in web viewer on the given file (local).",
        description=(
            "Open the built-in web viewer on a model or a result file. A result file "
            f"({_result_ext_spec()}) is shown with its results; --from reads only its mesh."
        ),
    )
    p.add_argument("input", help="Input file path.")
    p.add_argument(
        "-f",
        "--from",
        dest="from_format",
        choices=tuple(READ_FORMATS),
        metavar="FORMAT",
        help=(
            "Read the input as this model format instead of inferring it from the extension. "
            "On a result file this reads the mesh alone."
        ),
    )
    _add_viewer_opts(p, ("react", "trimesh"))
    _add_viewer_bundle_opt(p)
    p.add_argument("--split", action="store_true")
    p.add_argument("--limit", type=int, default=None)
    _add_super_element(p)
    p.add_argument(
        "--stats",
        action="store_true",
        help="Result files: print the overview of steps, mesh and fields before showing it.",
    )
    _add_log_file(p)
    p.set_defaults(func=_cmd_view, needs_ada_logging=True)


def _add_results(sub: argparse._SubParsersAction) -> None:
    results = sub.add_parser(
        "results",
        help="Summarise FEA result files or compare two runs of one model (local).",
        description=f"Read FEA result files ({_result_ext_spec()}).",
    )
    results_sub = results.add_subparsers(dest="results_command", required=True)

    stats = results_sub.add_parser(
        "stats",
        help="Print an overview of a result file: steps, mesh and one row per field.",
    )
    stats.add_argument("input", help="Result file path.")
    _add_super_element(stats)
    _add_log_file(stats)
    stats.set_defaults(func=_cmd_results_stats, needs_ada_logging=True)

    compare = results_sub.add_parser(
        "compare",
        help="Compare two results on the same mesh, print the differences and show OTHER - BASE.",
        description=(
            "Compare OTHER against BASE, both computed on the same mesh (the same model with "
            "different loads or boundary conditions). Prints the fields that differ, worst first, "
            "then shows the difference OTHER - BASE in the viewer: one field per compared field, "
            "for every load case and combination, each coloured on a scale centred on zero."
        ),
    )
    compare.add_argument("base", help="The result the differences are measured from.")
    compare.add_argument("other", help="The result compared against it.")
    compare.add_argument(
        "--fields",
        nargs="+",
        default=None,
        metavar="NAME",
        help="Compare only these fields. Default: every field both results have.",
    )
    compare.add_argument(
        "--rtol",
        type=float,
        default=None,
        help="Relative difference above which a field counts as differing (default 1e-5).",
    )
    compare.add_argument(
        "--max-rows",
        type=int,
        default=50,
        metavar="N",
        help="Rows in the table of differing fields; 0 lists them all. Default 50.",
    )
    compare.add_argument(
        "--no-check-mesh",
        dest="check_mesh",
        action="store_false",
        help="Compare even if the node or element ids, coordinates or connectivity differ.",
    )
    compare.add_argument("--no-show", dest="show", action="store_false", help="Print the comparison only.")
    _add_super_element(compare)
    _add_viewer_opts(compare, ("react",))
    _add_log_file(compare)
    compare.set_defaults(func=_cmd_results_compare, needs_ada_logging=True)


def _add_build(sub: argparse._SubParsersAction) -> None:
    build = sub.add_parser(
        "build",
        help="Run entrypoints from ada_config.toml and push artefacts to the viewer.",
    )
    build_sub = build.add_subparsers(dest="build_command", required=True)

    def _add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", default="ada_config.toml", help="Path to ada_config.toml.")
        p.add_argument("--entrypoint", default=None, help="Run only the named entrypoint.")
        p.add_argument("--output-dir", default=".ada-build", help="Where to stage produced artefacts.")
        add_provenance_args(p)

    run = build_sub.add_parser("run", help="Run entrypoints declared in ada_config.toml.")
    _add_common(run)
    run.set_defaults(func=_cmd_build_run)

    upload = build_sub.add_parser(
        "upload",
        help="Upload artefacts under the output dir (needs ADAPY_API_BASE + ADAPY_API_TOKEN,"
        " or the legacy ADAPY_VIEWER_URL + ADAPY_VIEWER_TOKEN).",
    )
    _add_common(upload)
    upload.set_defaults(func=_cmd_build_upload)

    run_and_upload = build_sub.add_parser("run-and-upload", help="Chain `run` then `upload` (CI default).")
    _add_common(run_and_upload)
    run_and_upload.set_defaults(func=_cmd_build_run_and_upload)


def _add_files(sub: argparse._SubParsersAction) -> None:
    files = sub.add_parser(
        "files",
        help="List, download, or upload blobs in a scope (needs ADAPY_VIEWER_URL + ADAPY_VIEWER_TOKEN).",
    )
    files_sub = files.add_subparsers(dest="files_command", required=True)

    def _add_remote_opts(p: argparse.ArgumentParser) -> None:
        p.add_argument("--url", default=None, help="Viewer base URL (default: $ADAPY_VIEWER_URL).")
        p.add_argument("--token", default=None, help="Bearer token (default: $ADAPY_VIEWER_TOKEN).")
        p.add_argument(
            "--scope",
            default=None,
            help="Scope, e.g. 'project:my-slug' or 'user:me' (default: $ADAPY_VIEWER_SCOPE).",
        )

    ls = files_sub.add_parser("list", help="List files in the scope.")
    _add_remote_opts(ls)
    ls.add_argument("--prefix", default=None, help="Only list keys starting with this prefix.")
    ls.add_argument("-l", "--long", action="store_true", help="Show file sizes alongside keys.")
    ls.set_defaults(func=_cmd_files_list)

    dl = files_sub.add_parser(
        "download",
        help="Download a blob. Goes S3-direct via a presigned URL when the backend supports it.",
    )
    _add_remote_opts(dl)
    dl.add_argument("key", help="Blob key, e.g. versions/main/abc1234/model.glb.")
    dl.add_argument("dest", nargs="?", default=None, help="Destination path (default: basename in CWD).")
    dl.add_argument(
        "--via-api",
        action="store_true",
        help="Force the API-tunneled GET path (skip presigned URL).",
    )
    dl.set_defaults(func=_cmd_files_download)

    up = files_sub.add_parser(
        "upload",
        help="Upload a file. Goes S3-direct via a presigned URL when the backend supports it.",
    )
    _add_remote_opts(up)
    up.add_argument("src", help="Local file to upload.")
    up.add_argument("key", nargs="?", default=None, help="Destination blob key (default: basename of src).")
    up.add_argument(
        "--via-api",
        action="store_true",
        help="Force the API-tunneled PUT path (skip presigned URL; subject to the direct-upload size cap).",
    )
    up.set_defaults(func=_cmd_files_upload)

    rm = files_sub.add_parser("delete", help="Delete one or more blobs in the scope.")
    _add_remote_opts(rm)
    rm.add_argument("keys", nargs="*", help="Blob key(s) to delete, e.g. debug/old.glb.")
    rm.add_argument("--prefix", default=None, help="Also delete every key starting with this prefix.")
    rm.add_argument("-y", "--yes", action="store_true", help="Skip the confirmation prompt.")
    rm.set_defaults(func=_cmd_files_delete)


def _add_audit(sub: argparse._SubParsersAction) -> None:
    from ada_cli.audit import add_parser

    add_parser(sub)


def _add_serve(sub: argparse._SubParsersAction) -> None:
    serve = sub.add_parser("serve", help="Run a long-lived server process.")
    serve_sub = serve.add_subparsers(dest="serve_command", required=True)

    api = serve_sub.add_parser("api", help="Run the REST API (uvicorn).")
    _add_viewer_bundle_opt(api)
    _add_local_job_opts(api)
    api.set_defaults(func=_cmd_serve_api)

    worker = serve_sub.add_parser("worker", help="Run the conversion worker (NATS JetStream consumer).")
    worker.set_defaults(func=_cmd_serve_worker)


def _add_desktop(sub: argparse._SubParsersAction) -> None:
    from ada_cli.desktop import add_arguments

    p = sub.add_parser(
        "desktop",
        help="Run the local viewer and open it in a native window (needs the ada-py-desktop package).",
        description=(
            "Start the local viewer (local storage, no login, no job queue) on a fixed per-user "
            "127.0.0.1 port, open it in the ada-desktop window, and stop it when the last window "
            "closes. A second `ada desktop` opens one more window on the running viewer."
        ),
    )
    _add_viewer_bundle_opt(p)
    _add_local_job_opts(p)
    add_arguments(p)
    p.set_defaults(func=_cmd_desktop)


def _cmd_dev_connections(args: argparse.Namespace) -> int:
    from ada_cli.dev_connections import main_run

    _use_viewer_bundle(args.viewer)
    return main_run(args)


def _add_dev(sub: argparse._SubParsersAction) -> None:
    from ada_cli.dev_connections import add_arguments

    dev = sub.add_parser("dev", help="Develop against the studio: live-reloading libraries.")
    dev_sub = dev.add_subparsers(dest="dev_command", required=True)
    p = dev_sub.add_parser(
        "connections",
        aliases=["joints"],
        help="Develop a connection library live: the studio's connection builder, reloaded on every edit.",
        description=(
            "Start the local viewer with the connection library in --dir (its ada_connections.toml) loaded, "
            "and open the studio's connection builder: pick a spec, edit the members' sections, plate "
            "thicknesses and angles, and see the joint rebuilt -- again on every saved change to the library."
        ),
    )
    _add_viewer_bundle_opt(p)
    add_arguments(p)
    p.set_defaults(func=_cmd_dev_connections)


def _add_viewer(sub: argparse._SubParsersAction) -> None:
    from ada_cli.viewer import add_parser

    add_parser(sub)


def _add_client(sub: argparse._SubParsersAction) -> None:
    from ada_cli.client import add_parser

    add_parser(sub)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ada",
        description="adapy CLI — convert, view, compare results, build, and serve.",
    )
    parser.add_argument(
        "--log-level",
        type=str.upper,
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        default="INFO",
        help="Logging level for commands that initialise the ada package (default INFO).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    _add_convert(sub)
    _add_view(sub)
    _add_results(sub)
    _add_build(sub)
    _add_files(sub)
    _add_audit(sub)
    _add_serve(sub)
    _add_desktop(sub)
    _add_dev(sub)
    _add_viewers(sub)
    _add_viewer(sub)
    _add_client(sub)

    return parser


def _subparsers_action(parser: argparse.ArgumentParser) -> argparse._SubParsersAction | None:
    """The parser's subcommand action, if it has one."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action
    return None


def _bare_invocation_parser(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.ArgumentParser | None:
    """The parser whose full help answers a bare ``ada ...``, or ``None`` if this is not one.

    ``ada`` and ``ada convert`` are invocations that named a command but gave it nothing to do,
    and argparse answers them with a one-line usage — the least useful moment to be terse. So
    walk exactly the subcommand chain the user typed; if every token was a subcommand and the
    parser we landed on still wants something (a nested subcommand, or a required positional),
    that parser's help is the answer.

    Anything else is left to argparse on purpose: a token that is not a subcommand (an option,
    a typo, a half-given positional list) is a genuine mistake, and a specific error about it
    beats a screen of help.
    """
    current = parser
    for token in argv:
        sub = _subparsers_action(current)
        if sub is None or token not in sub.choices:
            return None
        current = sub.choices[token]

    if _subparsers_action(current) is not None:
        return current
    if any(action.required and not action.option_strings for action in current._actions):
        return current
    return None


def main(argv: list[str] | None = None) -> int:
    # Pick up a .env in the CWD so remote commands (files/audit/build) find
    # their URL/token without the caller having to export them first. Real
    # environment variables always win.
    from ada_cli import CliUsageError, load_dotenv_cwd

    load_dotenv_cwd()

    argv = list(sys.argv[1:] if argv is None else argv)
    parser = _build_parser()

    bare = _bare_invocation_parser(parser, argv)
    if bare is not None:
        # stderr, and 2: this is a missing required argument, the same class of mistake argparse
        # already exits 2 for. Full help is the improvement, not a different exit code — and it
        # must not reach a script reading stdout.
        bare.print_help(sys.stderr)
        return 2

    args = parser.parse_args(argv)

    if getattr(args, "needs_ada_logging", False):
        _configure_ada_logging(args.log_level, _log_file_for(args))

    try:
        rc = args.func(args)
    except CliUsageError as exc:
        print(f"ada {args.command}: error: {exc}", file=sys.stderr)
        return 2
    return rc if isinstance(rc, int) else 0


if __name__ == "__main__":
    sys.exit(main())
