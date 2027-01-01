"""Local actions: what an installed package lets ADA Studio do on this computer through the bridge.

A package registers each action under the ``ada.local_actions`` entry-point group; the entry point
names the action and loads a :class:`LocalAction`, a mapping with the same keys, or a zero-argument
callable returning either. The bridge runs nothing else: a request for an action no installed
package registered is refused, and the params are validated against the action's schema
(:mod:`.schema`) before the user is asked to approve it.

WHERE FILES GO. The params come from a web page, so a page must not choose where on this computer an
action writes. A directory param -- one the schema marks ``"format": "local-dir"``, or named
``output_dir`` (the name actions use for it) -- is confined to the bridge's work root
(:func:`work_root`: ``ada client start --work-root DIR``, ``$ADA_BRIDGE_WORK_ROOT``, else
``~/ada-bridge``), which only the user sets: a relative value is taken inside it, an absolute one must
lie inside it, and anything that leaves it (``..``, a link out) is refused before the user is asked.
An empty value keeps the action's own default. Only requests that come from a page are confined:
:func:`run_action_locally`, called from this computer, writes where its caller says.
"""

from __future__ import annotations

import os
import pathlib
import re
import threading
import urllib.request
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import Any, Callable, Mapping

from .schema import SchemaError, validate

__all__ = [
    "ENTRY_POINT_GROUP",
    "ActionCancelled",
    "ActionContext",
    "ActionError",
    "LocalAction",
    "discover_actions",
    "prepare_params",
    "run_action_locally",
    "work_root",
]

#: The environment variable that sets the bridge's work root (``ada client start --work-root`` wins).
ENV_WORK_ROOT = "ADA_BRIDGE_WORK_ROOT"
#: The schema ``format`` that marks a param as a directory on this computer.
LOCAL_DIR_FORMAT = "local-dir"
#: Params taken as a directory on this computer whatever their schema says.
LOCAL_DIR_PARAMS = frozenset({"output_dir"})

ENTRY_POINT_GROUP = "ada.local_actions"
NAME_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)+$")
#: One progress event's ``data`` larger than this (as JSON) is dropped, the message kept.
MAX_EVENT_DATA = 16 * 1024


class ActionError(RuntimeError):
    """An expected failure: its message is the error line, no traceback is printed."""


class ActionCancelled(RuntimeError):
    """Raised by :meth:`ActionContext.check_cancelled` once the request was cancelled."""


@dataclass(frozen=True)
class LocalAction:
    name: str
    title: str
    description: str
    params_schema: dict
    run: Callable[[dict, "ActionContext"], dict | None]

    def public(self) -> dict:
        """What the bridge advertises to the studio (no callable)."""
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "params_schema": self.params_schema,
        }


def _as_action(obj: Any, ep_name: str) -> LocalAction:
    if callable(obj) and not isinstance(obj, (LocalAction, Mapping)):
        obj = obj()
    if isinstance(obj, Mapping):
        obj = LocalAction(
            name=str(obj["name"]),
            title=str(obj.get("title") or obj["name"]),
            description=str(obj.get("description") or ""),
            params_schema=dict(obj.get("params_schema") or {"type": "object"}),
            run=obj["run"],
        )
    if not isinstance(obj, LocalAction):
        raise TypeError(f"entry point {ep_name!r} did not load a LocalAction")
    if obj.name != ep_name:
        raise ValueError(f"entry point {ep_name!r} loads action {obj.name!r}: the names must match")
    if not NAME_RE.match(obj.name) or len(obj.name) > 128:
        raise ValueError(f"bad action name {obj.name!r}")
    if not callable(obj.run):
        raise TypeError(f"action {obj.name!r} has no callable run")
    return obj


def discover_actions(log: Callable[[str], None] | None = None) -> dict[str, LocalAction]:
    """Every action the installed packages register, by name. A broken entry point is reported
    through ``log`` and skipped."""
    from .fea_solve import FEA_SOLVE_ACTION

    found: dict[str, LocalAction] = {FEA_SOLVE_ACTION.name: FEA_SOLVE_ACTION}
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        try:
            action = _as_action(ep.load(), ep.name)
        except Exception as exc:  # noqa: BLE001 - one broken package must not stop the bridge
            if log:
                log(f"skipping local action {ep.name!r}: {exc}")
            continue
        found[action.name] = action
    return found


def work_root(explicit: str | os.PathLike | None = None) -> pathlib.Path:
    """The directory actions may write to when a request names one: ``explicit``, else
    ``$ADA_BRIDGE_WORK_ROOT``, else ``~/ada-bridge``; resolved."""
    raw = explicit or os.environ.get(ENV_WORK_ROOT, "").strip() or (pathlib.Path.home() / "ada-bridge")
    return pathlib.Path(raw).expanduser().resolve()


def local_dir_params(action: LocalAction) -> list[str]:
    """The params of ``action`` that name a directory on this computer."""
    props = action.params_schema.get("properties") or {}
    return [
        k
        for k, spec in props.items()
        if k in LOCAL_DIR_PARAMS or (isinstance(spec, Mapping) and spec.get("format") == LOCAL_DIR_FORMAT)
    ]


def confine_dir(value: str, root: pathlib.Path, name: str = "output_dir") -> str:
    """``value`` as an absolute directory inside ``root`` (relative values are taken inside it).
    Raises ``SchemaError`` when it leaves ``root``."""
    path = pathlib.Path(value).expanduser()
    resolved = (path if path.is_absolute() else root / path).resolve()
    if resolved != root and root not in resolved.parents:
        raise SchemaError(
            [
                f"{name}: {value!r} is outside this bridge's work root {root}; name a folder inside it, "
                f"or start the bridge with --work-root (or ${ENV_WORK_ROOT}) set to where it may write"
            ]
        )
    return str(resolved)


def prepare_params(action: LocalAction, params: Any, studio_url: str, root: str | os.PathLike | None = None) -> dict:
    """The params as the action receives them: ``studio_url`` forced to the connected studio (when
    the schema has it), then validated with defaults filled in, then -- with ``root``, as the bridge
    passes for a page's request -- every directory param confined to ``root`` (see the module
    docstring). Raises ``SchemaError``."""
    params = dict(params) if isinstance(params, Mapping) else params
    if isinstance(params, dict) and "studio_url" in (action.params_schema.get("properties") or {}):
        params["studio_url"] = studio_url
    checked = validate(params, action.params_schema)
    dir_params = [k for k in local_dir_params(action) if isinstance(checked.get(k), str) and checked[k].strip()]
    if root is not None and dir_params:
        base = pathlib.Path(root).expanduser().resolve()
        for k in dir_params:
            checked[k] = confine_dir(checked[k].strip(), base, k)
    return checked


@dataclass
class ActionContext:
    """What a running action gets besides its params (see the contract in ``__init__``)."""

    request_id: str
    studio_url: str
    _emit: Callable[[dict], None] = field(repr=False)
    _log: Callable[[str], None] = field(default=print, repr=False)
    _auth_headers: Callable[[], dict] = field(default=dict, repr=False)
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)

    def progress(self, message: str, *, fraction: float | None = None, **data: Any) -> None:
        """A status line for the viewer (and the terminal)."""
        event: dict[str, Any] = {"status": "progress", "message": str(message)[:2000]}
        if fraction is not None:
            event["fraction"] = max(0.0, min(1.0, float(fraction)))
        if data:
            import json

            try:
                if len(json.dumps(data, default=str)) <= MAX_EVENT_DATA:
                    event["data"] = json.loads(json.dumps(data, default=str))
            except (TypeError, ValueError):
                pass
        self._emit(event)

    def log(self, message: str) -> None:
        """A line in the terminal only."""
        self._log(str(message))

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check_cancelled(self) -> None:
        if self._cancel.is_set():
            raise ActionCancelled("cancelled")

    def studio_get(self, path: str, *, timeout: float = 60) -> bytes:
        """An authenticated GET on the connected studio; ``path`` starts with ``/api/``."""
        if not path.startswith("/api/") or ".." in path or "://" in path:
            raise ActionError(f"studio_get: {path!r} is not a /api/ path")
        req = urllib.request.Request(self.studio_url + path, headers=self._auth_headers())
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - the studio's own URL
            return resp.read()

    def studio_request_json(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        *,
        timeout: float = 60,
    ) -> dict[str, Any]:
        """An authenticated JSON request on the connected studio; ``path`` starts with ``/api/``."""
        import json

        if not path.startswith("/api/") or ".." in path or "://" in path:
            raise ActionError(f"studio_request_json: {path!r} is not a /api/ path")
        headers = {"Accept": "application/json", **self._auth_headers()}
        data: bytes | None = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.studio_url + path, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - the studio's own URL
            raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else {}

    def studio_upload_file(
        self,
        scope: str,
        key: str,
        file_path: str | Any,
        *,
        on_progress: Callable[[int, int], None] | None = None,
        timeout: float = 600,
    ) -> dict[str, Any]:
        """Stream a local file into Studio scope storage (presigned PUT for large files, direct PUT fallback).

        A key that holds another user's file is refused; the error says so, and where the local file is."""
        import http.client
        import pathlib
        import urllib.error
        from urllib.parse import quote, urlsplit

        from ada_cli._http import error_text

        p = pathlib.Path(file_path)
        size = p.stat().st_size
        enc_scope = quote(scope, safe="")

        def not_stored(status: int, body: bytes) -> ActionError:
            why = error_text(body.decode("utf-8", "replace"))[:500]
            return ActionError(f"{p.name} is not stored in Studio ({status}): {why} The file is still at {p}.")

        # 1. Try presigned S3 PUT (supports arbitrarily large .odb / .rmed files without API RAM buffering).
        try:
            presign = self.studio_request_json(
                "POST",
                f"/api/scopes/{enc_scope}/upload-url",
                {"key": key, "size": size},
                timeout=60,
            )
        except urllib.error.HTTPError as exc:
            if exc.code != 503:
                raise not_stored(exc.code, exc.read()) from exc
            presign = None

        if presign and presign.get("url"):
            u = urlsplit(str(presign["url"]))
            conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
            target = u.path + (f"?{u.query}" if u.query else "")
            conn = conn_cls(u.hostname, u.port, timeout=timeout)
            try:
                conn.putrequest("PUT", target)
                conn.putheader("Content-Length", str(size))
                conn.putheader("Content-Type", "application/octet-stream")
                conn.endheaders()
                sent = 0
                chunk_size = 4 * 1024 * 1024
                with p.open("rb") as fh:
                    while True:
                        self.check_cancelled()
                        buf = fh.read(chunk_size)
                        if not buf:
                            break
                        conn.send(buf)
                        sent += len(buf)
                        if on_progress:
                            on_progress(sent, size)
                resp = conn.getresponse()
                body_err = resp.read()
                if resp.status >= 300:
                    raise ActionError(f"Presigned PUT failed ({resp.status}): {body_err[:300]!r}")
            finally:
                conn.close()
            try:
                self.studio_request_json("POST", f"/api/scopes/{enc_scope}/upload-complete", {"key": key}, timeout=60)
            except urllib.error.HTTPError as exc:
                raise not_stored(exc.code, exc.read()) from exc
            return {"scope": scope, "key": key, "size_bytes": size}

        # 2. Fallback: direct streaming PUT to Studio blob endpoint (local storage backends).
        u = urlsplit(self.studio_url + f"/api/scopes/{enc_scope}/blobs/{quote(key, safe='/')}")
        conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        target = u.path + (f"?{u.query}" if u.query else "")
        conn = conn_cls(u.hostname, u.port, timeout=timeout)
        try:
            conn.putrequest("PUT", target)
            conn.putheader("Content-Length", str(size))
            conn.putheader("Content-Type", "application/octet-stream")
            for hk, hv in self._auth_headers().items():
                conn.putheader(hk, hv)
            conn.endheaders()
            sent = 0
            chunk_size = 4 * 1024 * 1024
            with p.open("rb") as fh:
                while True:
                    self.check_cancelled()
                    buf = fh.read(chunk_size)
                    if not buf:
                        break
                    conn.send(buf)
                    sent += len(buf)
                    if on_progress:
                        on_progress(sent, size)
            resp = conn.getresponse()
            body_err = resp.read()
            if resp.status >= 300:
                raise not_stored(resp.status, body_err)
        finally:
            conn.close()
        return {"scope": scope, "key": key, "size_bytes": size}


def run_action_locally(
    name: str,
    params: dict,
    *,
    studio_url: str,
    actions: dict[str, LocalAction] | None = None,
    auth_headers: Callable[[], dict] = dict,
) -> dict | None:
    """Run one registered action here, as the bridge would but without a studio: validation, then
    ``run`` with a context whose progress lines are printed. For testing an action."""
    actions = discover_actions(print) if actions is None else actions
    if name not in actions:
        raise ActionError(f"no local action {name!r} is installed")
    action = actions[name]
    ctx = ActionContext(
        request_id="local",
        studio_url=studio_url.rstrip("/"),
        _emit=lambda e: print(f"[{name}] {e.get('message', '')}"),
        _auth_headers=auth_headers,
    )
    return action.run(prepare_params(action, params, ctx.studio_url), ctx)
