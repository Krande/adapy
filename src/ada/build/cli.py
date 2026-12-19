"""ada-build CLI entry point.

``ada-build run`` reads ada_config.toml, runs each declared entrypoint,
writes per-artefact build.json sidecars, and prints a summary.

``ada-build upload`` walks the output dir for produced artefacts and
PUTs each ``(artefact, build.json)`` pair to adapy-viewer's REST API
under ``project:<slug>`` scope, keyed by ``versions/<branch>/<commit>``.

``ada-build run-and-upload`` chains the two for CI use.

adapy runs no ``git`` commands: the commit, branch and dirty flag recorded
in each sidecar come from ``--commit`` / ``--branch`` / ``--dirty`` or from
the CI environment (see ``ada.build._provenance``).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import pathlib
import shutil
import sys

from ada.build import _provenance, _runner, _upload
from ada_cli.build_args import add_provenance_args

logger = logging.getLogger(__name__)


def _build_json(
    project_id: str,
    entrypoint_name: str,
    artefact_name: str,
    git: _provenance.BuildProvenance,
) -> dict:
    return {
        "schema_version": _provenance.SCHEMA_VERSION,
        "project_id": project_id,
        "entrypoint": entrypoint_name,
        "artefact": artefact_name,
        "git": git.to_dict(),
    }


def _is_under(path: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _stage(artefact: pathlib.Path, out_dir: pathlib.Path, output_root: pathlib.Path, taken: set[pathlib.Path]):
    """The artefact's path under ``output_root``, where ``ada build upload`` looks for it.

    An artefact already under the output dir stays where it is. One written elsewhere (a script
    entrypoint's declared artefacts are relative to the repository, and ``publish()`` takes any
    path) is linked into ``out_dir``, or copied where a hard link is not possible; the original
    is left in place. ``taken`` holds the paths this run staged, so two artefacts with the same
    file name do not overwrite each other."""
    if _is_under(artefact, output_root):
        return artefact
    dest = out_dir / artefact.name
    n = 1
    while dest in taken:
        dest = out_dir / str(n) / artefact.name
        n += 1
    taken.add(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    stale_sidecar = dest.with_suffix(dest.suffix + ".build.json")
    for old in (dest, stale_sidecar):
        if old.is_file() or old.is_symlink():
            old.unlink()
    try:
        os.link(artefact, dest)
    except OSError:
        shutil.copy2(artefact, dest)
    return dest


def _write_sidecars(artefacts, entrypoint_name, project_id, git, out_dir, output_root, taken) -> list[pathlib.Path]:
    """Write each artefact's ``.build.json`` beside it under the output dir; the artefact paths, as uploaded."""
    staged_paths: list[pathlib.Path] = []
    for a in artefacts:
        path = _stage(a.path, out_dir, output_root, taken)
        sidecar = path.with_suffix(path.suffix + ".build.json")
        sidecar.write_text(json.dumps(_build_json(project_id, entrypoint_name, a.name, git), indent=2))
        print(f"  {entrypoint_name}: {a.name} ({a.format}) -> {a.path}")
        if path != a.path:
            print(f"    staged: {path}")
        print(f"    sidecar: {sidecar}")
        staged_paths.append(path)
    return staged_paths


def cmd_run(args: argparse.Namespace) -> int:
    return _run(args, [])


def _run(args: argparse.Namespace, produced: list[pathlib.Path]) -> int:
    """Run the entrypoints; ``produced`` receives each artefact's path under the output dir."""
    config_path = pathlib.Path(args.config).resolve()
    if not config_path.exists():
        print(f"config not found: {config_path}", file=sys.stderr)
        return 2

    repo_root = config_path.parent
    project = _runner.load(config_path)

    selected = [e for e in project.entrypoints if e.name == args.entrypoint] if args.entrypoint else project.entrypoints
    # ``connections`` is the reserved name for the built-in bake
    # invoked by the [[connections]] block below; it isn't a real
    # user-declared entrypoint so the unknown-entrypoint guard has
    # to let it through. The connections block (later in cmd_run)
    # validates that the project actually has [[connections]] blocks.
    if args.entrypoint and not selected and args.entrypoint != "connections":
        print(f"unknown entrypoint: {args.entrypoint}", file=sys.stderr)
        return 2

    try:
        git = _provenance.resolve(
            commit=getattr(args, "commit", None),
            branch=getattr(args, "branch", None),
            dirty=True if getattr(args, "dirty", False) else None,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    output_root = pathlib.Path(args.output_dir).resolve()

    total = 0
    taken: set[pathlib.Path] = set()
    for entry in selected:
        out_dir = output_root / entry.name
        artefacts = _runner.run_entrypoint(entry, project.project_id, repo_root, out_dir)
        produced += _write_sidecars(artefacts, entry.name, project.project_id, git, out_dir, output_root, taken)
        total += len(artefacts)

    # ``[[connections]]`` blocks in ada_config.toml drive a built-in
    # bake step — projects get preview GLBs + manifest.json for every
    # @register_connection spec they declare without writing their
    # own entrypoint. Runs when no ``--entrypoint`` filter was passed
    # (alongside the user entrypoints) or when the filter explicitly
    # targets the synthetic ``connections`` name. Skipped silently
    # when no ``[[connections]]`` blocks were declared.
    run_connections = bool(project.connection_packages) and (not args.entrypoint or args.entrypoint == "connections")
    if args.entrypoint == "connections" and not project.connection_packages:
        print(
            "--entrypoint=connections but no [[connections]] blocks in " f"{config_path} — nothing to bake.",
            file=sys.stderr,
        )
        return 2
    if run_connections:
        from ada.build import _runner as _r
        from ada.build import connections_bake

        synthetic = _r.EntrypointConfig(
            name="connections",
            callable="ada.build.connections_bake:_bake_with_packages",
        )
        out_dir = output_root / synthetic.name
        out_dir.mkdir(parents=True, exist_ok=True)

        # Stash packages where _bake_with_packages can read them
        # without rebuilding the importlib plumbing inside _run_callable.
        connections_bake._PENDING_PACKAGES = list(project.connection_packages)
        try:
            artefacts = _runner.run_entrypoint(synthetic, project.project_id, repo_root, out_dir)
        finally:
            connections_bake._PENDING_PACKAGES = []

        produced += _write_sidecars(artefacts, synthetic.name, project.project_id, git, out_dir, output_root, taken)
        total += len(artefacts)

    print(f"\n{total} artefact(s) ready for upload.")
    return 0


#: Where the upload target and credential are read from: the current names first, then the legacy ones.
UPLOAD_URL_VARS = ("ADAPY_API_BASE", "ADAPY_BASE_URL", "ADAPY_VIEWER_URL")
UPLOAD_TOKEN_VARS = ("ADAPY_API_TOKEN", "ADAPY_VIEWER_TOKEN")


def _upload_config() -> _upload.UploadConfig | None:
    """The upload target from the environment, or None after printing what is missing.

    A missing URL or token is a usage error (exit 2), not a skipped upload: a CI job that
    lost its secret must not pass as if it had uploaded."""
    cfg = _upload.UploadConfig.from_env()
    if cfg is not None:
        return cfg
    from ada_cli import resolve_remote_config

    url, token, _ = resolve_remote_config()
    missing = [names for names, value in ((UPLOAD_URL_VARS, url), (UPLOAD_TOKEN_VARS, token)) if not value]
    for names in missing:
        print(
            f"ada build: error: no upload {'URL' if names is UPLOAD_URL_VARS else 'token'}: set {names[0]}"
            f" (or the legacy {' / '.join(names[1:])})",
            file=sys.stderr,
        )
    return None


def cmd_upload(args: argparse.Namespace) -> int:
    config_path = pathlib.Path(args.config).resolve()
    if not config_path.exists():
        print(f"config not found: {config_path}", file=sys.stderr)
        return 2
    project = _runner.load(config_path)

    cfg = _upload_config()
    if cfg is None:
        return 2

    output_root = pathlib.Path(args.output_dir).resolve()
    if not output_root.exists():
        print(f"output dir not found: {output_root}", file=sys.stderr)
        return 2

    count = _upload.upload_output_dir(output_root, project.project_id, cfg)
    print(f"\n{count} artefact(s) uploaded.")
    return 0


def cmd_run_and_upload(args: argparse.Namespace) -> int:
    # Checked before the run, so a CI job without its upload secret fails at once
    # rather than after building everything (cmd_upload checks again; the env does not change).
    if _upload_config() is None:
        return 2
    produced: list[pathlib.Path] = []
    rc = _run(args, produced)
    if rc != 0:
        return rc
    # Every artefact the run produced must be one the upload will find: "N ready, 0 uploaded, exit 0"
    # is a failed publish that reads as a passed one.
    output_root = pathlib.Path(args.output_dir).resolve()
    found = {artefact.resolve() for artefact, _, _ in _upload.artefact_pairs(output_root)}
    missing = [p for p in produced if p.resolve() not in found]
    if missing:
        print(
            f"ada build: error: {len(missing)} of {len(produced)} artefact(s) the run produced would not be"
            f" uploaded from {output_root}: " + ", ".join(str(p) for p in missing),
            file=sys.stderr,
        )
        return 1
    return cmd_upload(args)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    parser = argparse.ArgumentParser(prog="ada-build")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def _add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--config",
            default="ada_config.toml",
            help="Path to ada_config.toml (default: ./ada_config.toml).",
        )
        p.add_argument(
            "--entrypoint",
            default=None,
            help="Run only the named entrypoint (default: all).",
        )
        p.add_argument(
            "--output-dir",
            default=".ada-build",
            help="Where to stage produced artefacts (default: .ada-build).",
        )
        add_provenance_args(p)

    run = sub.add_parser("run", help="Run entrypoints declared in ada_config.toml")
    _add_common(run)
    run.set_defaults(func=cmd_run)

    upload = sub.add_parser(
        "upload",
        help="Upload artefacts under the output dir to adapy-viewer (needs ADAPY_API_BASE + ADAPY_API_TOKEN,"
        " or the legacy ADAPY_VIEWER_URL + ADAPY_VIEWER_TOKEN).",
    )
    _add_common(upload)
    upload.set_defaults(func=cmd_upload)

    run_and_upload = sub.add_parser(
        "run-and-upload",
        help="Chain `run` and `upload` — the CI default.",
    )
    _add_common(run_and_upload)
    run_and_upload.set_defaults(func=cmd_run_and_upload)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
