"""show() on the local viewer (``ada.visit.local_runtime``): which viewer is picked, and what
``RendererManager`` hands it. Nothing here starts a server; ``tests/comms/rest/test_show_local_viewer.py``
does."""

from __future__ import annotations

import pytest

import ada
from ada.visit import local_runtime as lr
from ada.visit.renderer_manager import RendererManager, RenderParams
from ada.visit.rendering.renderer_react import RendererReact


@pytest.fixture
def no_env(monkeypatch):
    monkeypatch.delenv(lr.ENV_RUNTIME, raising=False)
    monkeypatch.setattr(lr, "missing_server_modules", lambda: [])


def test_the_local_viewer_is_the_default(no_env):
    assert lr.resolve_runtime() == "local"
    assert lr.resolve_runtime(None) == "local"


def test_the_environment_picks_when_the_call_does_not(no_env, monkeypatch):
    monkeypatch.setenv(lr.ENV_RUNTIME, "static")
    assert lr.resolve_runtime() == "static"
    assert lr.resolve_runtime("local") == "local"


def test_the_removed_websocket_viewer_is_refused(no_env, monkeypatch):
    with pytest.raises(ValueError, match="websocket viewer was removed"):
        lr.resolve_runtime("wsock")
    monkeypatch.setenv(lr.ENV_RUNTIME, "wsock")
    with pytest.raises(ValueError, match="websocket viewer was removed"):
        lr.resolve_runtime()


def test_without_the_server_stack_the_static_page_is_shown(monkeypatch):
    monkeypatch.delenv(lr.ENV_RUNTIME, raising=False)
    monkeypatch.setattr(lr, "missing_server_modules", lambda: ["fastapi", "uvicorn"])
    monkeypatch.setattr(lr, "_running_viewer", lambda: None)
    assert lr.resolve_runtime() == "static"


def test_without_the_server_stack_a_running_viewer_is_still_used(monkeypatch):
    monkeypatch.delenv(lr.ENV_RUNTIME, raising=False)
    monkeypatch.setattr(lr, "missing_server_modules", lambda: ["fastapi"])
    monkeypatch.setattr(lr, "_running_viewer", lambda: (38600, "t0k"))
    assert lr.resolve_runtime() == "local"


def test_an_unknown_runtime_is_refused(no_env):
    with pytest.raises(ValueError, match="expected one of"):
        lr.resolve_runtime("pygfx")


def test_show_key_is_stable_and_safe():
    assert lr.show_key("My Model", ".glb") == "My Model.glb"
    assert lr.show_key("a/b\\c:d", ".glb") == "a_b_c_d.glb"
    assert lr.show_key(None, ".feashow") == "model.feashow"
    assert lr.show_key("..", ".glb") == "model.glb"
    assert len(lr.show_key("x" * 500, ".glb")) == 124


def test_the_viewer_url_carries_the_token_and_the_draw_backend():
    v = lr.LocalViewer(38600, "t0k")
    assert v.url() == "http://127.0.0.1:38600/?ada_token=t0k"
    assert (
        v.url("a b.glb", render_backend="webgpu")
        == "http://127.0.0.1:38600/?scope=user%3Ame&file=a+b.glb&renderer=adacpp&ada_token=t0k"
    )
    with pytest.raises(ValueError):
        v.url("a.glb", render_backend="vulkan")


def test_the_server_starts_with_its_own_worker_scope_and_the_access_token(tmp_path, monkeypatch):
    from ada_cli import desktop

    monkeypatch.setattr(desktop, "data_root", lambda: tmp_path / "data")
    monkeypatch.setenv("ADA_VIEWER_STATIC_PATH", str(tmp_path))
    monkeypatch.setenv("ADA_VIEWER_NATS_URL", "nats://somewhere:4222")
    env = lr.server_environment(38600, "t0k")
    assert env["ADA_VIEWER_WORKER_SCOPE"] == "own"
    assert env["ADA_VIEWER_LOCAL_ACCESS_TOKEN"] == "t0k"
    assert env["ADA_VIEWER_HOST"] == "127.0.0.1"
    assert env["ADA_VIEWER_PORT"] == "38600"
    assert env["ADA_VIEWER_AUTH_ENABLED"] == "false"
    assert env["ADA_VIEWER_CONTROL"] == "auto"
    assert env["ADA_VIEWER_LOCAL_SHUTDOWN_TOKEN"]
    assert "ADA_VIEWER_NATS_URL" not in env
    assert env["ADA_VIEWER_LOCAL_PATH"] == str(tmp_path / "data")


def test_the_server_environment_is_the_launchers_local_server_env(tmp_path, monkeypatch):
    # One definition of a local server for ada desktop, ada dev connections and show().
    from ada_cli import desktop

    calls = []
    real = desktop.local_server_env
    monkeypatch.setattr(desktop, "data_root", lambda: tmp_path / "data")
    monkeypatch.setattr(desktop, "local_server_env", lambda *a, **k: calls.append(k) or real(*a, **k))
    monkeypatch.setenv("ADA_VIEWER_STATIC_PATH", str(tmp_path))
    lr.server_environment(38600, "t0k")
    assert len(calls) == 1 and calls[0]["access_token"] == "t0k" and calls[0]["port"] == 38600


# ── RendererManager ───────────────────────────────────────────────────────


@pytest.fixture
def recorded(monkeypatch, no_env):
    """What show() handed the local viewer, and the static page, instead of either."""
    made: dict[str, list] = {"local": [], "static": []}

    def fake_show_glb(glb, name, *, replace=True, render_backend=None, **kw):
        made["local"].append({"glb": glb, "name": name, "replace": replace, "render_backend": render_backend})
        return "tab"

    monkeypatch.setattr(lr, "show_glb", fake_show_glb)
    monkeypatch.setattr(RendererReact, "serve_html", lambda self, **kw: made["static"].append(kw))
    return made


def _box():
    return ada.Part("p") / ada.PrimBox("b", (0, 0, 0), (1, 1, 1))


def _manager(**kw) -> RendererManager:
    m = RendererManager(**kw)
    m.is_in_notebook = lambda: False
    return m


def test_show_puts_the_glb_into_the_local_viewer(recorded):
    _manager(render_backend="webgpu").render(_box(), RenderParams())
    (call,) = recorded["local"]
    assert call["glb"][:4] == b"glTF"
    assert call["name"] == "p"
    assert call["replace"] is True
    assert call["render_backend"] == "webgpu"
    assert recorded["static"] == []


def test_append_to_scene_adds_to_what_the_viewer_shows(recorded):
    from ada.comms.fb_wrap_model_gen import SceneDC, SceneOperationsDC

    _manager().render(_box(), RenderParams(scene=SceneDC(operation=SceneOperationsDC.ADD)))
    assert recorded["local"][0]["replace"] is False


def test_a_trimesh_scene_is_shown_too(recorded):
    import trimesh

    scene = trimesh.Scene(trimesh.creation.box())
    _manager().render(scene, RenderParams())
    assert recorded["local"][0]["glb"][:4] == b"glTF"


def test_the_glb_is_also_written_where_asked(recorded, tmp_path):
    out = tmp_path / "out" / "model.glb"
    _manager().render(_box(), RenderParams(gltf_export_to_file=out))
    assert out.read_bytes() == recorded["local"][0]["glb"]


def test_the_static_runtime_serves_the_inlined_page(recorded):
    _manager(runtime="static").render(_box(), RenderParams())
    assert recorded["local"] == []
    assert recorded["static"][0]["embed_base64_glb"]


def test_a_viewer_that_cannot_be_reached_falls_back_to_the_static_page(recorded, monkeypatch):
    def broken(*a, **kw):
        raise lr.LocalViewerError("no")

    monkeypatch.setattr(lr, "show_glb", broken)
    _manager().render(_box(), RenderParams())
    assert recorded["static"][0]["embed_base64_glb"]


def test_a_notebook_keeps_the_inlined_page(recorded, monkeypatch):
    m = RendererManager()
    m.is_in_notebook = lambda: True
    monkeypatch.setattr(RendererReact, "get_notebook_renderer_widget", lambda self, **kw: ("widget", kw))
    out = m.render(_box(), RenderParams())
    assert out[0] == "widget" and out[1]["embed_base64_glb"]
    assert recorded["local"] == []


@pytest.mark.parametrize(
    "runtime, env, streams",
    [
        ("static", None, False),
        (None, "static", False),
        ("local", None, True),
        (None, "local", True),
        (None, None, True),
    ],
)
def test_a_results_show_takes_the_path_its_runtime_names(monkeypatch, runtime, env, streams):
    """``runtime="static"`` (or ``$ADA_VIEWER_RUNTIME=static``) shows one inlined GLB; the local runtime streams the bake."""
    from ada.fem.results import show_streaming
    from ada.fem.results.common import FEAResult

    monkeypatch.delenv(lr.ENV_RUNTIME, raising=False)
    if env:
        monkeypatch.setenv(lr.ENV_RUNTIME, env)
    monkeypatch.setattr(lr, "missing_server_modules", lambda: [])
    streamed, rendered = [], []
    monkeypatch.setattr(show_streaming, "show_streaming", lambda *a, **kw: streamed.append(kw))
    monkeypatch.setattr(RendererManager, "render", lambda self, obj, params, **kw: rendered.append(kw))

    class _Result:
        name = "r"

    FEAResult.show(_Result(), runtime=runtime)
    assert bool(streamed) is streams
    assert rendered == ([] if streams else [{"force_embed_glb": True}])


def test_a_result_without_the_server_stack_is_shown_inlined(monkeypatch):
    """``FEAResult.show()`` with only the static page available: one GLB, not the streamed bake."""
    from ada.fem.results import show_streaming

    monkeypatch.setattr(lr, "resolve_runtime", lambda runtime=None: "static")
    streamed = []
    monkeypatch.setattr(show_streaming, "show_streaming", lambda *a, **kw: streamed.append(kw))
    rendered = []
    monkeypatch.setattr(RendererManager, "render", lambda self, obj, params, **kw: rendered.append(kw))

    class _Result:
        name = "r"

    from ada.fem.results.common import FEAResult

    FEAResult.show(_Result(), stream=None)
    assert streamed == []
    assert rendered == [{"force_embed_glb": True}]


def test_what_a_click_shows_travels_in_the_glb(recorded):
    """The websocket viewer answered a click (MESH_INFO_CALLBACK) from the model it kept in memory. The
    local viewer has no such model: the GLB show() uploads carries each object's metadata itself
    (ADA_EXT_data), which the viewer's Properties panel reads."""
    import json
    import struct

    beam = ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "IPE300")
    _manager().render(ada.Assembly("a") / (ada.Part("p") / beam), RenderParams())
    glb = recorded["local"][0]["glb"]
    (json_len,) = struct.unpack_from("<I", glb, 12)
    gltf = json.loads(glb[20 : 20 + json_len])
    objects = gltf["extensions"]["ADA_EXT_data"]["design_objects"]
    meta = {k: v for o in objects for k, v in (o.get("object_metadata") or {}).items()}
    assert meta["bm1"]["type"] == "Beam"
    assert "IPE300" in json.dumps(meta["bm1"])


# ── no file:// page ───────────────────────────────────────────────────────


@pytest.fixture
def opened(monkeypatch, no_env):
    """The URLs show() hands the browser. A ``file://`` page (``RendererReact.show``) has Origin
    "null", which the local server refuses; only the deprecated websocket viewer opens one."""
    urls: list[str] = []
    monkeypatch.setattr("webbrowser.open", urls.append)

    def file_page(self, *a, **kw):
        raise AssertionError("show() opened a file:// page")

    monkeypatch.setattr(RendererReact, "show", file_page)
    return urls


class _ViewerWithoutTab(lr.LocalViewer):
    def put(self, key, data, scope=lr.SCOPE):
        return key

    def open_in_tab(self, file_key, scope=lr.SCOPE, replace=True):
        return False


def test_show_opens_the_local_viewer_over_http(opened, monkeypatch):
    monkeypatch.setattr(lr, "connect", lambda port=None, **kw: _ViewerWithoutTab(38600, "t0k"))
    _manager().render(_box(), RenderParams())
    (url,) = opened
    assert url.startswith("http://127.0.0.1:38600/?") and url.endswith("&ada_token=t0k")


def test_a_results_show_opens_the_local_viewer_over_http(opened, monkeypatch, tmp_path):
    from ada.fem.results import show_streaming

    bake = tmp_path / "bake"
    bake.mkdir()
    monkeypatch.setattr(show_streaming, "bake_for_show", lambda result, derived=None: (bake, "b1"))
    monkeypatch.setattr(lr, "connect", lambda port=None, **kw: _ViewerWithoutTab(38600, "t0k"))
    monkeypatch.setattr(lr, "upload_fea_bake", lambda viewer, bake_dir, name, bake_id: "r.feashow")

    class _Result:
        name = "r"
        executed = True

    show_streaming.show_streaming(_Result())
    (url,) = opened
    assert url.startswith("http://127.0.0.1:38600/?") and "file=r.feashow" in url


def test_the_fallback_page_is_served_over_http_too(opened, monkeypatch):
    def unreachable(*a, **kw):
        raise lr.LocalViewerError("no")

    monkeypatch.setattr(lr, "show_glb", unreachable)
    served = _manager().render(_box(), RenderParams(serve_web_port=0))
    server, thread = served
    try:
        (url,) = opened
        assert url == f"http://localhost:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join(10)


# ── kept for code written for the removed websocket viewer ────────────────


def test_start_server_makes_sure_the_local_viewer_runs(monkeypatch):
    connected = []
    monkeypatch.setattr(lr, "connect", lambda port=None, **kw: connected.append(port))
    _manager().start_server()
    assert connected == [None]


@pytest.fixture
def shown(monkeypatch):
    calls = []

    def fake_show_glb(glb, name, *, replace=True, render_backend=None, **kw):
        calls.append({"glb": glb, "name": name, "replace": replace})
        return f"{name}.glb"

    monkeypatch.setattr(lr, "show_glb", fake_show_glb)
    return calls


def test_a_glb_file_is_opened_in_the_local_viewer(shown, tmp_path):
    import gzip

    plain, packed = tmp_path / "a.glb", tmp_path / "b.glb"
    plain.write_bytes(b"glTF-plain")
    packed.write_bytes(gzip.compress(b"glTF-packed"))
    m = _manager()
    assert m.send_glb_file_to_viewer("a", plain) == "a.glb"
    m.send_glb_file_to_viewer("b", str(packed))
    assert shown == [
        {"glb": b"glTF-plain", "name": "a", "replace": True},
        {"glb": b"glTF-packed", "name": "b", "replace": True},
    ]


def test_a_glb_file_can_be_added_to_what_is_shown(shown, tmp_path):
    from ada.comms.fb_wrap_model_gen import SceneDC, SceneOperationsDC

    glb = tmp_path / "a.glb"
    glb.write_bytes(b"glTF")
    _manager().send_glb_file_to_viewer("a", glb, params=RenderParams(scene=SceneDC(operation=SceneOperationsDC.ADD)))
    assert shown[0]["replace"] is False


def test_a_target_id_is_ignored_with_a_deprecation_warning(shown, tmp_path):
    glb = tmp_path / "a.glb"
    glb.write_bytes(b"glTF")
    with pytest.warns(DeprecationWarning, match="target_id"):
        _manager().send_glb_file_to_viewer("a", glb, target_id=7)
    assert len(shown) == 1


WS_ARGS = {
    "host": "localhost",
    "ws_port": 8765,
    "port": 8765,
    "server_exe": None,
    "server_args": None,
    "run_ws_in_thread": True,
    "unique_viewer_id": 1,
    "unique_id": 1,
    "liveness_timeout": 10,
    "ping_timeout": 10,
    "force_ws": True,
    "add_ifc_backend": True,
}


@pytest.fixture
def rendering(monkeypatch):
    rendered = []
    monkeypatch.setattr(RendererManager, "render", lambda self, obj, params, **kw: rendered.append(obj))
    return rendered


def _shows():
    from ada.fem import FEM
    from ada.fem.results.common import FEAResult

    class _Result:
        name = "r"

    return {
        "Part.show": lambda **kw: _box().show(**kw),
        "FEM.show": lambda **kw: FEM.show(object(), **kw),
        "FEAResult.show": lambda **kw: FEAResult.show(_Result(), stream=False, **kw),
    }


@pytest.mark.parametrize("which", ["Part.show", "FEM.show", "FEAResult.show"])
def test_the_websocket_viewers_arguments_are_ignored_with_one_warning(which, rendering, no_env):
    show = _shows()[which]
    with pytest.warns(DeprecationWarning) as record:
        show(**WS_ARGS)
    (w,) = [r for r in record if issubclass(r.category, DeprecationWarning) and "websocket" in str(r.message)]
    for name in WS_ARGS:
        assert name in str(w.message)
    assert len(rendering) == 1


@pytest.mark.parametrize("which", ["Part.show", "FEM.show", "FEAResult.show"])
def test_any_other_keyword_is_still_a_type_error(which, rendering, no_env):
    with pytest.raises(TypeError, match="not_an_argument"):
        _shows()[which](not_an_argument=1)
    with pytest.raises(TypeError, match="not_an_argument"):
        _shows()[which](host="localhost", not_an_argument=1)
    assert rendering == []


def test_the_renderer_manager_accepts_them_too(no_env):
    with pytest.warns(DeprecationWarning, match="ws_port"):
        RendererManager(host="localhost", ws_port=8765)
    with pytest.raises(TypeError):
        RendererManager(nope=1)
