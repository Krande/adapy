"""Opening a viewer that is older than its sources gives one warning; one that fits gives none."""

from __future__ import annotations

import logging
import pathlib
import shutil
import subprocess
import sys
import zipfile

import pytest

from ada.config import logger
from ada.visit import local_runtime
from ada.visit.rendering import renderer_react, viewer_age

_SCRIPT = pathlib.Path(__file__).parents[3] / "scripts" / "packaging" / "bundle_inputs.py"
RESOURCES = "src/ada/visit/rendering/resources"

needs_script = pytest.mark.skipif(not _SCRIPT.is_file(), reason="no repo tree (sdist/wheel test env)")


@pytest.fixture
def warnings():
    """The warnings of the "ada" logger, which doesn't propagate to pytest's handler."""
    seen: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    handler = Keep(logging.WARNING)
    logger.addHandler(handler)
    viewer_age._warn_once.cache_clear()
    yield seen
    logger.removeHandler(handler)
    viewer_age._warn_once.cache_clear()


def _viewer(folder: pathlib.Path) -> pathlib.Path:
    folder.mkdir(parents=True)
    with zipfile.ZipFile(folder / "index.zip", "w") as z:
        z.writestr("index.html", "<html><!--STARTUP_CONFIG_PLACEHOLDER--></html>")
    return folder / "index.zip"


@pytest.fixture
def installed(tmp_path):
    return _viewer(tmp_path / "site-packages/ada/visit/rendering/resources")


@pytest.fixture
def checkout(tmp_path):
    """A checkout whose viewer fits."""
    root = tmp_path / "checkout"
    viewer = _viewer(root / RESOURCES)
    for rel, text in (
        ("src/frontend/src/App.tsx", "export const A = 1;\n"),
        ("deploy/Dockerfile.viewer", "ARG ADACPP_BASE_IMAGE=example/base:1\nARG ADACPP_RENDER_REF=abc\n"),
    ):
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_bytes(text.encode())
    (root / "scripts/packaging").mkdir(parents=True)
    shutil.copy(_SCRIPT, root / "scripts/packaging")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    script = root / "scripts/packaging/bundle_inputs.py"
    subprocess.run([sys.executable, str(script), "write"], check=True, capture_output=True)
    return viewer


def test_an_installed_viewer_that_fits_gives_no_warning(installed, warnings):
    viewer_age.warn_if_older(installed)
    assert warnings == []


def test_an_installed_viewer_with_a_note_gives_one_warning(installed, warnings):
    installed.with_name("index.zip.outdated").write_text("3 of the files it is built from changed since")
    for _ in range(3):
        viewer_age.warn_if_older(installed)
    assert len(warnings) == 1
    assert "3 of the files" in warnings[0]
    assert "released package" in warnings[0] and "pixi run -e frontend wbuild" in warnings[0]


@needs_script
def test_a_viewer_in_a_checkout_is_compared_with_its_sources(checkout, warnings):
    viewer_age.warn_if_older(checkout)
    assert warnings == []

    viewer_age._warn_once.cache_clear()
    app = checkout.parents[5] / "src/frontend/src/App.tsx"
    app.write_bytes(b"export const A = 2;\n")
    viewer_age.warn_if_older(checkout)
    viewer_age.warn_if_older(checkout)
    assert len(warnings) == 1
    assert "1 of the files" in warnings[0] and "pixi run -e frontend wbuild" in warnings[0]


@needs_script
def test_a_comparison_that_fails_stops_nobody(checkout, warnings):
    (checkout.parents[5] / "deploy/Dockerfile.viewer").unlink()
    viewer_age.warn_if_older(checkout)
    assert warnings == []


@pytest.mark.parametrize("way", ["page", "served", "notebook"])
def test_every_way_to_show_the_page_warns(installed, warnings, monkeypatch, way):
    if way == "notebook":
        pytest.importorskip("IPython")
    installed.with_name("index.zip.outdated").write_text("1 of the files it is built from changed since")
    monkeypatch.delenv("ADA_VIEWER_BUNDLE", raising=False)
    monkeypatch.setattr(renderer_react, "ZIP_VIEWER", installed)
    monkeypatch.setattr(renderer_react, "THIS_DIR", installed.parents[1])
    monkeypatch.setattr("webbrowser.open", lambda url: True)
    renderer = renderer_react.RendererReact()
    assert warnings == []
    if way == "page":
        renderer.show()
    elif way == "served":
        monkeypatch.setattr("ada.comms.web.serve.start_serving", lambda **kwargs: None)
        renderer.serve_html()
    else:
        renderer.get_notebook_renderer_widget(embed_base64_glb="Z2xi")
    assert len(warnings) == 1


@pytest.mark.parametrize("own", [None, "ADA_VIEWER_STATIC_PATH", "ADA_VIEWER_BUNDLE"])
def test_the_local_viewer_warns_for_the_viewer_it_serves(installed, warnings, monkeypatch, own):
    desktop = pytest.importorskip("ada_cli.desktop")
    installed.with_name("index.zip.outdated").write_text("1 of the files it is built from changed since")
    monkeypatch.setattr(desktop, "bundled_zip", lambda: installed)
    monkeypatch.setattr(desktop, "local_access_token", lambda: "token")
    monkeypatch.setattr(desktop, "local_viewer_ports", lambda port: [1])
    monkeypatch.setattr(desktop, "probe_port", lambda port, token: "ours")
    for name in ("ADA_VIEWER_STATIC_PATH", "ADA_VIEWER_BUNDLE"):
        monkeypatch.delenv(name, raising=False)
    if own:
        monkeypatch.setenv(own, "another")

    local_runtime.connect(start=False)
    assert warnings == []
    for _ in range(2):
        local_runtime.connect()
    assert len(warnings) == (0 if own else 1)
