"""``show()`` serving the viewer from a script: it opens the page, does not block the caller, and
keeps serving after the script's own code has run."""

from __future__ import annotations

import socket
import urllib.request

import pytest

from ada.visit.rendering.renderer_react import RendererReact


@pytest.fixture
def opened(monkeypatch):
    urls: list[str] = []
    monkeypatch.setattr("webbrowser.open", urls.append)
    return urls


def _serve(port: int, opened: list[str]):
    server, thread = RendererReact().serve_html(web_port=port, embed_base64_glb="Z2xi")
    return server, thread


def test_the_page_is_opened_and_served_without_blocking(opened):
    server, thread = _serve(0, opened)
    try:
        port = server.server_address[1]
        assert opened == [f"http://localhost:{port}"]
        assert thread.is_alive()
        assert not thread.daemon, "a script that ends must not take the page down with it"
        with urllib.request.urlopen(f"http://localhost:{port}/", timeout=10) as resp:
            assert resp.status == 200
            assert b"Z2xi" in resp.read(), "the page carries the embedded model"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


def test_a_port_in_use_gives_way_to_a_free_one(opened):
    with socket.socket() as taken:
        taken.bind(("localhost", 0))
        taken.listen()
        busy = taken.getsockname()[1]
        server, thread = _serve(busy, opened)
        try:
            assert server.server_address[1] != busy
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)


def test_embedding_for_one_render_does_not_stick_to_the_manager(monkeypatch):
    import ada
    from ada.visit.renderer_manager import RendererManager, RenderParams

    calls: list[str | None] = []
    monkeypatch.setattr(RendererReact, "serve_html", lambda self, **kw: calls.append(kw.get("embed_base64_glb")))
    manager = RendererManager()
    monkeypatch.setattr(manager, "is_in_notebook", lambda: False)
    box = ada.Part("p") / ada.PrimBox("b", (0, 0, 0), (1, 1, 1))
    manager._render(box, RenderParams(), False, True, True, False)
    assert calls and calls[0], "rendered embedded"
    assert manager.embed_glb is False
