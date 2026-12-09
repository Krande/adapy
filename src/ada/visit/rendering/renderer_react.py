from __future__ import annotations

import pathlib
import re
import zipfile
from typing import TYPE_CHECKING, Literal

import trimesh

from ada.config import logger
from ada.visit.colors import Color
from ada.visit.rendering.render_backend import SqLiteBackend
from ada.visit.utils import in_notebook

if TYPE_CHECKING:
    from IPython.display import HTML

BG_GRAY = Color(57, 57, 57)
PICKED_COLOR = Color(0, 123, 255)
THIS_DIR = pathlib.Path(__file__).parent.absolute()
ZIP_VIEWER = THIS_DIR / "resources" / "index.zip"
HASH_FILE = ZIP_VIEWER.with_suffix(".hash")

RenderBackend = Literal["three", "webgpu"]
#: ``render_backend`` -> the viewer's ``?renderer=`` value.
RENDER_BACKENDS: dict[str, str] = {"three": "three", "webgpu": "adacpp"}


def _strip_absolute_asset_tags(html_content: str) -> str:
    # The built index.html references "/config.js" and "/favicon.svg" with
    # absolute paths. Those endpoints only exist when the REST app serves the
    # SPA over HTTP; the local file:// path (plain show(), or the REST app's
    # embedded/injected HTML) has no server to answer them, so both 404 noisily.
    # Config is supplied through the STARTUP_CONFIG_PLACEHOLDER injection instead.
    html_content = re.sub(r"<script\b[^>]*\bsrc=\"/config\.js\"[^>]*>\s*</script>", "", html_content)
    html_content = re.sub(r"<link\b[^>]*\bhref=\"/favicon\.svg\"[^>]*>", "", html_content)
    return html_content


def _viewer_zip(viewer: str | None) -> tuple[pathlib.Path, pathlib.Path]:
    """The single-file viewer to open and the directory it is extracted to: the built-in one, or an
    installed bundle's (``viewer``, else ``ADA_VIEWER_BUNDLE``; see ``ada.comms.viewer_bundles``)."""
    from ada.comms.viewer_bundles import resolve_viewer_bundle

    bundle = resolve_viewer_bundle(viewer)
    if bundle is None:
        return ZIP_VIEWER, THIS_DIR / "resources"
    if bundle.embed_zip is None:
        raise ValueError(f'viewer bundle "{bundle.name}" has no single-file build ({bundle.root / "index.zip"})')
    return bundle.embed_zip, THIS_DIR / "resources" / "bundles" / bundle.name


class RendererReact:
    def __init__(self, render_backend=SqLiteBackend(), local_html_path=None, viewer: str | None = None):
        self.backend = render_backend
        self.viewer_zip, self.extract_dir = _viewer_zip(viewer)
        self.local_html_path = local_html_path or self.extract_dir / "index.html"

        self._extract_html()

    def _extract_html(self):
        from ada.core.utils import get_md5_hash_for_file

        hash_file = self.extract_dir / HASH_FILE.name
        hash_content = get_md5_hash_for_file(self.viewer_zip).hexdigest()
        if self.local_html_path.exists() and hash_file.exists():
            if hash_file.read_text() == hash_content:
                return

        logger.info(f"Extracting HTML viewer {self.viewer_zip}")
        self.extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(self.viewer_zip) as archive:
            archive.extractall(self.extract_dir)

        # Strip the absolute-path asset tags on disk so plain show() (which opens
        # this file directly) doesn't 404 on them, same as the REST-embedded path.
        html_content = self.local_html_path.read_text(encoding="utf-8")
        self.local_html_path.write_text(_strip_absolute_asset_tags(html_content), encoding="utf-8")

        hash_file.write_text(hash_content)

    def show(self, target_id=None, render_backend: RenderBackend | None = None) -> None | HTML:
        import webbrowser

        if in_notebook():
            return self.get_notebook_renderer_widget(target_id=target_id)
        else:
            html_path = self.local_html_path if render_backend is None else self._backend_launcher(render_backend)
            url = html_path.resolve().as_uri()  # Converts to 'file:///...' format
            # open html file in browser
            webbrowser.open(url)

    def _backend_launcher(self, render_backend: RenderBackend) -> pathlib.Path:
        """A page that opens the viewer with ``?renderer=``. The query goes in a redirect rather than
        the opened URL: Windows drops it from a ``file://`` URL handed to the default browser."""
        if render_backend not in RENDER_BACKENDS:
            raise ValueError(f"render_backend must be one of {sorted(RENDER_BACKENDS)}, got {render_backend!r}")
        launcher = self.local_html_path.with_name(f"{self.local_html_path.stem}.{render_backend}.html")
        target = f"{self.local_html_path.name}?renderer={RENDER_BACKENDS[render_backend]}"
        launcher.write_text(
            f'<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url={target}">',
            encoding="utf-8",
        )
        return launcher

    def get_html_with_injected_data(
        self,
        target_id: int | None = None,
        ws_port: int | None = None,
        embed_trimesh_scene: trimesh.Scene | None = None,
        embed_base64_glb: str = None,
        force_ws: bool = False,
        target_instance=None,
        gltf_buffer_postprocessor=None,
        gltf_tree_postprocessor=None,
    ) -> str:
        import base64

        html_content = self.local_html_path.read_text(encoding="utf-8")
        html_content = _strip_absolute_asset_tags(html_content)

        html_inject_str = ""
        if target_id is not None:
            html_inject_str += f"<script>window.WEBSOCKET_ID = {target_id};</script>\n"
        if ws_port is not None:
            html_inject_str += f"<script>window.WEBSOCKET_PORT = {ws_port};</script>"
        if target_instance is not None:
            html_inject_str += f"\n<script>window.TARGET_INSTANCE_ID = {target_instance};</script>"

        if embed_trimesh_scene is not None or embed_base64_glb is not None:
            if gltf_tree_postprocessor is not None:
                logger.debug("gltf_tree_postprocessor")
            if gltf_buffer_postprocessor is not None:
                logger.debug("gltf_buffer_postprocessor")
            if embed_trimesh_scene:
                data = embed_trimesh_scene.export(
                    file_type="glb",
                    buffer_postprocessor=gltf_buffer_postprocessor,
                    tree_postprocessor=gltf_tree_postprocessor,
                )
                # encode as base64 string
                encoded = base64.b64encode(data).decode("utf-8")
            else:
                encoded = embed_base64_glb
            # replace keyword with our scene data
            html_inject_str += f'<script>window.B64GLTF = "{encoded}";</script>'
            if not force_ws:
                html_inject_str += "<script>window.DEACTIVATE_WS = true;</script>"

        # Inject the unique ID into the HTML content
        html_content = html_content.replace("<!--STARTUP_CONFIG_PLACEHOLDER-->", html_inject_str)

        return html_content

    def serve_html(
        self,
        web_port=5174,
        ws_port=8765,
        target_id: int | None = None,
        embed_trimesh_scene: trimesh.Scene | None = None,
        embed_base64_glb: str = None,
        force_ws=False,
        gltf_buffer_postprocessor=None,
        gltf_tree_postprocessor=None,
        open_browser: bool = True,
    ):
        """Serve the HTML viewer and open it in the browser; returns ``(server, thread)``.

        The caller's code goes on: the page is served from a thread. That thread is not a daemon,
        so a script that ends after showing a model keeps serving the page until it is stopped
        (Ctrl+C), instead of closing it before the browser has loaded it. A port in use (an earlier
        show still serving) gives way to a free one."""
        from ada.comms.web.serve import start_serving

        kwargs = dict(
            ws_port=ws_port,
            unique_id=target_id,
            embed_trimesh_scene=embed_trimesh_scene,
            embed_base64_glb=embed_base64_glb,
            renderer_obj=self,
            force_ws=force_ws,
            gltf_buffer_postprocessor=gltf_buffer_postprocessor,
            gltf_tree_postprocessor=gltf_tree_postprocessor,
            non_blocking=True,
            auto_open=open_browser,
            daemon=False,
        )
        try:
            return start_serving(web_port=web_port, **kwargs)
        except OSError:
            if not web_port:
                raise
            return start_serving(web_port=0, **kwargs)

    def get_notebook_renderer_widget(
        self,
        height: int = 500,
        target_id: int | None = None,
        ws_port: int | None = None,
        embed_trimesh_scene: trimesh.Scene | None = None,
        embed_base64_glb: str = None,
        force_ws=False,
    ) -> HTML:
        import html

        from IPython import display

        html_content = self.get_html_with_injected_data(
            target_id, ws_port, embed_trimesh_scene, embed_base64_glb=embed_base64_glb, force_ws=force_ws
        )

        # Escape and embed the HTML in the srcdoc of the iframe
        srcdoc = html.escape(html_content)
        # Create an IFrame widget wrapped in an HTML widget
        html_widget = display.HTML(
            f'<div><iframe srcdoc="{srcdoc}" width="100%" height="{height}px" style="border:none;"></iframe></div>'
        )

        return html_widget


def main():
    RendererReact().show()


if __name__ == "__main__":
    main()
