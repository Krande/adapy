"""The local bridge's allowlist: actions from the ``ada.local_actions`` entry points, their params
checked against the schema subset, and one run outside any studio."""

from __future__ import annotations

import pytest

from ada.comms.local_bridge import ActionError, LocalAction, SchemaError
from ada.comms.local_bridge import actions as actions_mod
from ada.comms.local_bridge import (
    discover_actions,
    prepare_params,
    run_action_locally,
    validate,
)

CAE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["studio_url", "run_id", "mode"],
    "properties": {
        "studio_url": {"type": "string", "minLength": 1},
        "run_id": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]*$"},
        "mode": {"type": "string", "enum": ["input_only", "with_partitions"], "default": "with_partitions"},
        "output_dir": {"type": "string", "maxLength": 1024},
    },
}


def _mock_run(params, ctx):
    ctx.progress("downloading", fraction=0.25, files=2)
    ctx.progress("writing")
    return {"output_path": f"{params.get('output_dir', '/tmp')}/{params['run_id']}.cae", "mode": params["mode"]}


MOCK = LocalAction(
    name="test.cae.open_partition", title="Open (mock)", description="", params_schema=CAE_SCHEMA, run=_mock_run
)


class _EP:
    def __init__(self, name, obj):
        self.name, self._obj = name, obj

    def load(self):
        if isinstance(self._obj, Exception):
            raise self._obj
        return self._obj


def test_schema_validates_and_fills_defaults():
    out = validate({"studio_url": "x", "run_id": "r1"} | {"mode": "input_only"}, CAE_SCHEMA)
    assert out["mode"] == "input_only"
    out = validate({"studio_url": "x", "run_id": "r1"}, {**CAE_SCHEMA, "required": ["studio_url", "run_id"]})
    assert out["mode"] == "with_partitions"


@pytest.mark.parametrize(
    "params, fragment",
    [
        ({"studio_url": "x", "mode": "input_only"}, "run_id: required"),
        ({"studio_url": "x", "run_id": "r1", "mode": "everything"}, "must be one of"),
        ({"studio_url": "x", "run_id": "../etc", "mode": "input_only"}, "does not match"),
        ({"studio_url": "x", "run_id": "r1", "mode": "input_only", "cmd": "rm -rf"}, "cmd: not allowed"),
        ({"studio_url": "x", "run_id": 5, "mode": "input_only"}, "expected string"),
    ],
)
def test_schema_refuses(params, fragment):
    with pytest.raises(SchemaError) as e:
        validate(params, CAE_SCHEMA)
    assert fragment in str(e.value)


def test_schema_types():
    assert (
        validate(
            {"n": 3, "f": 1.5, "b": True, "xs": [1, 2]},
            {
                "type": "object",
                "properties": {
                    "n": {"type": "integer", "minimum": 0},
                    "f": {"type": "number", "maximum": 2},
                    "b": {"type": "boolean"},
                    "xs": {"type": "array", "items": {"type": "integer"}, "maxItems": 3},
                },
            },
        )["n"]
        == 3
    )
    with pytest.raises(SchemaError):
        validate({"n": True}, {"type": "object", "properties": {"n": {"type": "integer"}}})
    with pytest.raises(SchemaError):
        validate([], CAE_SCHEMA)


def test_prepare_params_forces_the_connected_studio():
    out = prepare_params(
        MOCK, {"studio_url": "https://evil.example", "run_id": "r1", "mode": "input_only"}, "http://studio"
    )
    assert out["studio_url"] == "http://studio"


def test_discover_loads_actions_mappings_and_factories_and_skips_broken(monkeypatch):
    mapping = {"name": "test.b", "run": lambda p, c: None}
    eps = [
        _EP("test.cae.open_partition", MOCK),
        _EP("test.b", mapping),
        _EP("test.c", lambda: {"name": "test.c", "run": lambda p, c: None}),
        _EP("test.broken", ImportError("no such module")),
        _EP("test.misnamed", MOCK),
        _EP("BadName", {"name": "BadName", "run": print}),
    ]
    monkeypatch.setattr(actions_mod, "entry_points", lambda group: eps if group == "ada.local_actions" else [])
    warnings: list[str] = []
    found = discover_actions(warnings.append)
    assert sorted(found) == ["ada.fea.solve", "test.b", "test.c", "test.cae.open_partition"]
    assert found["test.b"].params_schema == {"type": "object"}
    assert len(warnings) == 3 and any("no such module" in w for w in warnings)
    assert found["test.cae.open_partition"].public()["params_schema"] == CAE_SCHEMA


def test_run_action_locally(capsys):
    # Called from this computer, not from a page: the caller's own folder, wherever it is.
    out = run_action_locally(
        "test.cae.open_partition",
        {"run_id": "r1", "mode": "input_only", "output_dir": "/x"},
        studio_url="http://studio/",
        actions={MOCK.name: MOCK},
    )
    assert out == {"output_path": "/x/r1.cae", "mode": "input_only"}
    assert "downloading" in capsys.readouterr().out
    with pytest.raises(ActionError):
        run_action_locally("nope.x", {}, studio_url="http://s", actions={})


# ── where an action may write ────────────────────────────────────────────────────────────────────


def test_output_dir_is_confined_to_the_work_root(tmp_path):
    from ada.comms.local_bridge.actions import prepare_params
    from ada.comms.local_bridge.schema import SchemaError

    root = (tmp_path / "work").resolve()
    params = {"run_id": "r1", "mode": "input_only"}
    ok = prepare_params(MOCK, {**params, "output_dir": "run 1"}, "http://s", root)
    assert ok["output_dir"] == str(root / "run 1")
    assert prepare_params(MOCK, {**params, "output_dir": str(root / "a")}, "http://s", root)["output_dir"] == str(
        root / "a"
    )
    # Empty keeps the action's own default.
    assert prepare_params(MOCK, params, "http://s", root).get("output_dir", "") == ""
    for bad in ("/", str(tmp_path), "..", "a/../../b", "~"):
        with pytest.raises(SchemaError, match="outside this bridge's work root"):
            prepare_params(MOCK, {**params, "output_dir": bad}, "http://s", root)
    # Without a root (a caller on this computer, not a page) the value is the caller's.
    assert prepare_params(MOCK, {**params, "output_dir": "/x"}, "http://s")["output_dir"] == "/x"


def test_the_bridge_always_has_a_work_root(tmp_path, monkeypatch):
    from ada.comms.local_bridge.client import BridgeClient, CredentialStore

    def bridge(**kw):
        return BridgeClient("http://studio", {}, credentials=CredentialStore(use_keyring=False), **kw)

    monkeypatch.setenv("ADA_BRIDGE_WORK_ROOT", str(tmp_path / "w"))
    assert bridge().work_root == (tmp_path / "w").resolve()
    assert bridge(work_root=tmp_path / "v").work_root == (tmp_path / "v").resolve()


def test_a_link_out_of_the_work_root_is_refused(tmp_path):
    from ada.comms.local_bridge.actions import confine_dir
    from ada.comms.local_bridge.schema import SchemaError

    root = (tmp_path / "work").resolve()
    root.mkdir()
    try:
        (root / "link").symlink_to(tmp_path)
    except OSError:
        pytest.skip("no symlinks here")
    with pytest.raises(SchemaError):
        confine_dir("link/x", root)


def test_a_dir_param_is_marked_by_format_too(tmp_path):
    from ada.comms.local_bridge.actions import LocalAction, prepare_params
    from ada.comms.local_bridge.schema import SchemaError

    action = LocalAction(
        name="test.x.y",
        title="x",
        description="",
        params_schema={"type": "object", "properties": {"where": {"type": "string", "format": "local-dir"}}},
        run=lambda p, c: None,
    )
    with pytest.raises(SchemaError):
        prepare_params(action, {"where": "/etc"}, "http://s", tmp_path / "work")


def test_the_solve_actions_default_folder_is_a_name_not_a_path():
    from ada.comms.local_bridge.fea_solve import PARAMS_SCHEMA, _folder_name

    assert PARAMS_SCHEMA["properties"]["output_dir"]["format"] == "local-dir"
    assert _folder_name("../../etc") == "_.._etc"
    assert "/" not in _folder_name("a/b\\c") and _folder_name("..") == "fea_run" and _folder_name(None) == "fea_run"


@pytest.fixture
def studio():
    """A studio answering ``(method, path)`` with ``(status, body)``, on a port of its own."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    routes: dict[tuple[str, str], tuple[int, bytes]] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _handle(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, body = routes.get((self.command, self.path), (404, b"{}"))
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_PUT = _handle

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", routes
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize("refused_at", ["upload-url", "upload-complete", "blobs"])
def test_an_upload_to_another_users_file_says_why_and_where_the_file_is(studio, tmp_path, refused_at):
    pytest.importorskip("ada_cli._http")  # not beside the packaged tests
    url, routes = studio
    local = tmp_path / "part.bin"
    local.write_bytes(b"abc")
    refusal = 409, b'{"detail": "part.bin is stored already. Store it under another name.", "code": "file_not_yours"}'
    presign, complete = ("POST", "/api/scopes/shared/upload-url"), ("POST", "/api/scopes/shared/upload-complete")
    routes[presign] = 200, f'{{"url": "{url}/put"}}'.encode()
    routes[("PUT", "/put")] = 200, b""
    if refused_at == "blobs":
        routes[presign] = 503, b"{}"
        routes[("PUT", "/api/scopes/shared/blobs/part.bin")] = refusal
    else:
        routes[presign if refused_at == "upload-url" else complete] = refusal

    ctx = actions_mod.ActionContext(request_id="r", studio_url=url, _emit=lambda e: None)
    with pytest.raises(ActionError) as told:
        ctx.studio_upload_file("shared", "part.bin", local)
    assert "(409): part.bin is stored already. Store it under another name." in str(told.value)
    assert str(told.value).endswith(f"The file is still at {local}.")
    assert local.read_bytes() == b"abc"
