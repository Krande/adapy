"""``ada client start|status|stop``: the local bridge between ADA Studio and this computer.

``start`` opens an outbound websocket to the studio (``--studio``, else ``ADAPY_API_BASE``) and serves
the allowlisted actions installed packages register (entry-point group ``ada.local_actions``), each
request shown here and approved with y/n unless ``--auto-approve`` names its action. On a studio
with login it pairs first: it shows a code to enter in the viewer's "Local bridge" panel (or use
``--token`` / ``ADAPY_API_TOKEN``, a CLI token). It runs in the foreground; ``status`` and ``stop`` find
it through a small state file (no secrets) under ``~/.ada/local-bridge``.

The implementation is ``ada.comms.local_bridge``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import time

DEFAULT_STUDIO_ENV = ("ADAPY_API_BASE", "ADAPY_BASE_URL", "ADAPY_VIEWER_URL")


def add_parser(sub: argparse._SubParsersAction) -> None:
    client = sub.add_parser(
        "client",
        help="The local bridge: let ADA Studio in your browser run allowlisted actions on this computer.",
    )
    client_sub = client.add_subparsers(dest="client_command", required=True)

    p = client_sub.add_parser(
        "start",
        help="Connect this computer to ADA Studio (foreground; Ctrl+C stops it).",
        description=(
            "Open an outbound connection to ADA Studio and serve the local actions installed packages "
            "register (entry-point group ada.local_actions). Each request is shown here and needs a y "
            "unless --auto-approve names its action. On a studio with login, a pairing code is shown "
            "to enter in the viewer's Local bridge panel."
        ),
    )
    p.add_argument("--studio", default=None, metavar="URL", help="The studio's URL (default: $ADAPY_API_BASE).")
    p.add_argument(
        "--token",
        default=None,
        metavar="TOKEN",
        help="A CLI token instead of pairing (default: $ADAPY_API_TOKEN). Never printed or stored.",
    )
    p.add_argument(
        "--auto-approve",
        action="append",
        default=[],
        metavar="ACTION",
        help="Run this action without asking (repeatable). Default: every request asks y/n.",
    )
    p.add_argument(
        "--work-root",
        default=None,
        metavar="DIR",
        help=(
            "The folder a request may name as its output folder (anything else is refused). "
            "Default: $ADA_BRIDGE_WORK_ROOT, else ~/ada-bridge."
        ),
    )
    p.add_argument("--no-keyring", action="store_true", help="Keep the pairing credential in memory only.")
    p.add_argument("--forget", action="store_true", help="Forget this studio's stored pairing first, and pair again.")
    p.set_defaults(func=cmd_start)

    p = client_sub.add_parser("status", help="Is a bridge running here, and to which studio.")
    p.add_argument("--actions", action="store_true", help="Also list the local actions installed here.")
    p.set_defaults(func=cmd_status)

    p = client_sub.add_parser("stop", help="Stop the running bridge.")
    p.add_argument("--timeout", type=float, default=10.0, metavar="S", help="Seconds to wait for it (default 10).")
    p.set_defaults(func=cmd_stop)


def _studio(explicit: str | None) -> str:
    from ada.comms.local_bridge.client import normalise_studio

    if explicit:
        return normalise_studio(explicit)
    for name in DEFAULT_STUDIO_ENV:
        if os.environ.get(name, "").strip():
            return normalise_studio(os.environ[name])
    return ""


def cmd_start(args: argparse.Namespace) -> int:
    from ada.comms.local_bridge import discover_actions
    from ada.comms.local_bridge.client import BridgeClient, CredentialStore, StateFile
    from ada_cli import CliUsageError

    studio = _studio(args.studio)
    if not studio:
        raise CliUsageError("ada client start: pass --studio URL (or set ADAPY_API_BASE)")
    state = StateFile()
    running = state.read()
    if running and running.get("alive") and running.get("pid") != os.getpid():
        print(
            f"A bridge is already running here (pid {running.get('pid')}, {running.get('studio')}); `ada client stop` first."
        )
        return 1
    state.clear()
    actions = discover_actions(lambda m: print(f"warning: {m}"))
    unknown = sorted(set(args.auto_approve) - set(actions))
    if unknown:
        print(f"warning: --auto-approve names actions not installed here: {', '.join(unknown)}")
    creds = CredentialStore(use_keyring=not args.no_keyring)
    if args.forget:
        creds.delete(studio)
    token = args.token or os.environ.get("ADAPY_API_TOKEN", "").strip() or None
    from ada.comms.local_bridge.actions import work_root

    root = work_root(args.work_root)
    client = BridgeClient(
        studio,
        actions,
        token=token,
        auto_approve=set(args.auto_approve),
        credentials=creds,
        state=state,
        work_root=root,
    )
    print(f"ada client: output folders a request names must be inside {root}")
    print(f"ada client: connecting to {studio} ...")
    try:
        return asyncio.run(client.run())
    except KeyboardInterrupt:
        print("Stopped.")
        state.clear()
        return 0


def cmd_status(args: argparse.Namespace) -> int:
    from ada.comms.local_bridge.client import StateFile

    info = StateFile().read()
    if not info or not info.get("alive"):
        print("No bridge running. Start one with: ada client start --studio <URL>")
        rc = 1
    else:
        up = int(time.time() - float(info.get("started_at") or time.time()))
        conn = "connected" if info.get("connected") else "not connected (retrying)"
        print(f"Bridge running: pid {info.get('pid')}, {info.get('studio')}, {conn}, up {up} s")
        rc = 0
    if args.actions:
        from ada.comms.local_bridge import discover_actions

        actions = discover_actions(lambda m: print(f"warning: {m}"))
        print("Local actions installed:" if actions else "No local actions installed.")
        for a in actions.values():
            print(f"  {a.name}  {a.title}")
    return rc


def cmd_stop(args: argparse.Namespace) -> int:
    from ada.comms.local_bridge.client import StateFile

    state = StateFile()
    info = state.read()
    if not info or not info.get("alive"):
        state.clear()
        print("No bridge running.")
        return 0
    state.request_stop()
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        if state.read() is None:
            print("Stopped.")
            return 0
        time.sleep(0.5)
    print(f"The bridge (pid {info.get('pid')}) did not stop within {args.timeout:g} s.")
    return 1
