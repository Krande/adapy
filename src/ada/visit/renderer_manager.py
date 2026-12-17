from __future__ import annotations

import pathlib
import warnings
from typing import TYPE_CHECKING, Literal

from ada.comms.fb_wrap_model_gen import FileObjectDC, FilePurposeDC, FileTypeDC, MeshDC
from ada.config import Config
from ada.visit.render_params import RenderParams
from ada.visit.scene_converter import SceneConverter

if TYPE_CHECKING:
    import trimesh
    from IPython.display import HTML

    from ada import FEM, Assembly, Part
    from ada.base.physical_objects import BackendGeom
    from ada.comms.wsock.client_sync import WebSocketClientSync
    from ada.fem.results.common import FEAResult
    from ada.visit.rendering.renderer_react import RenderBackend


Renderer = Literal["react", "trimesh"]


def resolve_renderer(renderer: str) -> Renderer:
    """``renderer`` with the removed ``"pygfx"`` desktop viewer mapped to ``"react"`` (with a warning)."""
    if renderer == "pygfx":
        warnings.warn(
            'The "pygfx" renderer is removed; showing with "react" (Ada Studio). For a PNG, use '
            "Part.render_offscreen() or ada.visit.rendering.offscreen.glb_to_image().",
            DeprecationWarning,
            stacklevel=3,
        )
        return "react"
    return renderer


class RendererManager:
    """Shows a model in the viewer.

    ``runtime`` picks the viewer (``ada.visit.local_runtime``): ``"local"`` (the default; the per-user
    local REST viewer), ``"static"`` (the viewer page with the model inlined, served from this
    process) or ``"wsock"`` (the websocket viewer, deprecated). None reads ``$ADA_VIEWER_RUNTIME``.
    A notebook shows the inlined page in its output whatever the runtime. ``host``, ``ws_port``,
    ``server_exe``, ``server_args``, ``run_ws_in_thread`` and ``ping_timeout`` only apply to
    ``"wsock"``."""

    def __init__(
        self,
        renderer: Renderer = "react",
        host: str = "localhost",
        ws_port: int = 8765,
        server_exe: pathlib.Path = None,
        server_args: list[str] = None,
        run_ws_in_thread: bool = True,
        ping_timeout=1,
        embed_glb: bool = False,
        render_backend: RenderBackend | None = None,
        runtime: str | None = None,
    ):
        self.renderer = resolve_renderer(renderer)
        self.runtime = runtime
        # The viewer's draw backend for a viewer this opens; None keeps the one it last used.
        self.render_backend = render_backend
        self.host = host
        self.ws_port = ws_port
        self.server_exe = server_exe
        self.server_args = server_args
        self.run_ws_in_thread = run_ws_in_thread
        self._is_in_notebook = None
        self.ping_timeout = ping_timeout
        self.embed_glb = embed_glb

    def start_server(self):
        """Set up the WebSocket server and renderer."""
        self._start_websocket_server()

    def _start_websocket_server(self):
        """Starts the WebSocket server if needed."""
        from ada.comms.wsock.utils import is_port_open, start_ws_async_server

        # If a server is already listening on the configured port, don't start another one
        try:
            if is_port_open(self.host, self.ws_port):
                return
        except Exception:
            # Best effort check; if it fails we proceed with the normal startup logic
            pass

        start_ws_async_server(
            server_exe=self.server_exe,
            server_args=self.server_args,
            host=self.host,
            port=self.ws_port,
            run_in_thread=self.run_ws_in_thread,
            # Outside a notebook the viewer is opened from a file (Origin "null"); a notebook's
            # viewer is an iframe of the notebook page and carries that page's Origin.
            allow_file_origin=not self.is_in_notebook(),
        )

    def is_in_notebook(self):
        if self._is_in_notebook is None:
            from ada.visit.utils import in_notebook

            self._is_in_notebook = in_notebook()

        return self._is_in_notebook

    def ensure_liveness(self, wc: WebSocketClientSync, target_id=None) -> None | HTML:
        """Ensures that the WebSocket client is connected and target is live."""
        if not self.is_in_notebook():
            target_id = None  # Currently does not support unique viewer IDs outside of notebooks

        con_client = wc.list_connected_web_clients()
        if len(con_client) > 0:
            return None

        renderer = None
        if self.renderer == "react":
            from ada.visit.rendering.renderer_react import RendererReact

            renderer_obj = RendererReact()
            if self.is_in_notebook():
                renderer = renderer_obj.get_notebook_renderer_widget(target_id=target_id)
            else:
                renderer = renderer_obj.show(render_backend=self.render_backend)

        return renderer

    def render(
        self,
        obj: BackendGeom | Part | Assembly | FEAResult | FEM | trimesh.Scene | MeshDC,
        params: RenderParams,
        force_ws=False,
        auto_embed_glb_in_notebook=True,
        force_embed_glb=False,
        always_use_external_viewer=False,
    ) -> HTML | None:
        """
        Render the given object using the specified renderer.


        Parameters:
        - obj: The object to render, can be a BackendGeom, Part, Assembly, FEAResult, FEM, trimesh.Scene, or MeshDC.
        - params: RenderParams object containing rendering parameters.
        - force_ws: If True, forces the use of WebSocket for rendering.
        - auto_embed_glb_in_notebook: If True, automatically embeds GLB in Jupyter Notebook.
        - force_embed_glb: If True, forces embedding of GLB in the viewer.
        - always_use_external_viewer: If True, always uses an external viewer even if in a notebook.
        """
        from ada.visit.glb_export import export_env

        # Tessellate as adapy's GLB export does (the stream engine, the CDT seam weld), whichever
        # writer draws it below.
        with export_env(obj):
            return self._render(
                obj, params, force_ws, auto_embed_glb_in_notebook, force_embed_glb, always_use_external_viewer
            )

    def _render(self, obj, params, force_ws, auto_embed_glb_in_notebook, force_embed_glb, always_use_external_viewer):
        from ada.visit.rendering.renderer_react import RendererReact

        converter = SceneConverter(obj, params)

        if self.renderer == "trimesh":
            scene = converter.build_processed_scene()
            return scene.show()

        # A Part/Assembly goes through adapy's one GLB export path (the native record writer, as the
        # worker's and the browser's conversions do); None where only the scene writer can draw it.
        from ada.visit.glb_export import native_glb_bytes

        native_glb = native_glb_bytes(obj, params)

        def encoded_glb() -> str:
            if native_glb is None:
                return converter.build_encoded_glb()
            import base64

            return base64.b64encode(native_glb).decode("utf-8")

        # Decided for this render only: setting it on the manager kept every later render through the
        # same manager embedded.
        embed_glb = (
            self.embed_glb
            or force_embed_glb
            or (self.is_in_notebook() and auto_embed_glb_in_notebook and always_use_external_viewer is False)
        )

        renderer_obj = RendererReact()
        if embed_glb:
            encoded = encoded_glb()
            if self.is_in_notebook() and always_use_external_viewer is False:
                renderer = renderer_obj.get_notebook_renderer_widget(
                    target_id=None, embed_base64_glb=encoded, force_ws=force_ws
                )
                return renderer
            else:
                return renderer_obj.serve_html(
                    web_port=params.serve_web_port,
                    ws_port=params.serve_ws_port,
                    embed_base64_glb=encoded,
                    force_ws=force_ws,
                    gltf_buffer_postprocessor=params.gltf_buffer_postprocessor,
                    gltf_tree_postprocessor=params.gltf_tree_postprocessor,
                )

        from ada.visit.local_runtime import resolve_runtime

        runtime = resolve_runtime("wsock" if force_ws else self.runtime)
        if isinstance(obj, MeshDC) and runtime != "wsock":
            # Appending a bare mesh to a live scene is the websocket viewer's message; nothing else has it.
            warnings.warn(
                "showing a MeshDC appends it over the websocket viewer, which is deprecated",
                DeprecationWarning,
                stacklevel=4,
            )
            runtime = "wsock"
        if runtime == "local" and not params.serve_html:
            try:
                return self._render_local(obj, params, converter, native_glb)
            except Exception as e:  # noqa: BLE001 - any failure to reach the viewer falls back the same way
                from ada.config import logger

                logger.warning(
                    f"show(): the local viewer could not show {getattr(obj, 'name', obj)!r} ({e}); "
                    "showing the static page instead"
                )
                runtime = "static"
        if runtime == "static" or (params.serve_html and runtime != "wsock"):
            return renderer_obj.serve_html(
                web_port=params.serve_web_port,
                ws_port=params.serve_ws_port,
                embed_base64_glb=encoded_glb(),
                force_ws=False,
                gltf_buffer_postprocessor=params.gltf_buffer_postprocessor,
                gltf_tree_postprocessor=params.gltf_tree_postprocessor,
            )
        return self._render_wsock(obj, params, converter, native_glb, encoded_glb, force_ws, always_use_external_viewer)

    def _render_local(self, obj, params: RenderParams, converter: SceneConverter, native_glb: bytes | None):
        """Show ``obj`` in the local REST viewer (``ada.visit.local_runtime``)."""
        from ada.comms.fb_wrap_model_gen import SceneOperationsDC
        from ada.visit.local_runtime import show_glb

        glb = native_glb if native_glb is not None else converter.build_glb()
        if params.gltf_export_to_file is not None:
            out = pathlib.Path(params.gltf_export_to_file)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(glb)
        replace = params.scene is None or params.scene.operation != SceneOperationsDC.ADD
        show_glb(glb, _scene_name(obj), replace=replace, render_backend=self.render_backend)
        return None

    def _render_wsock(self, obj, params, converter, native_glb, encoded_glb, force_ws, always_use_external_viewer):
        """The websocket viewer (``ada.comms.wsock``): deprecated, kept as an opt-in."""

        from ada import Assembly
        from ada.comms.wsock.client_sync import WebSocketClientSync
        from ada.visit.rendering.renderer_react import RendererReact

        renderer_obj = RendererReact()
        # Set up the renderer and WebSocket server
        self.start_server()
        if params.serve_html:
            encoded = encoded_glb()
            return renderer_obj.serve_html(
                web_port=params.serve_web_port,
                ws_port=params.serve_ws_port,
                embed_base64_glb=encoded,
                force_ws=force_ws,
                gltf_buffer_postprocessor=params.gltf_buffer_postprocessor,
                gltf_tree_postprocessor=params.gltf_tree_postprocessor,
            )

        if self.is_in_notebook() and always_use_external_viewer is False:
            target_id = params.unique_id
        else:
            target_id = None  # Currently does not support unique viewer IDs outside of notebooks
        # target_id = params.unique_id
        with WebSocketClientSync(self.host, self.ws_port) as wc:
            renderer_instance = self.ensure_liveness(wc, target_id=target_id)

            if isinstance(obj, MeshDC):
                wc.append_scene(obj)
                return renderer_instance
            elif native_glb is None:
                scene = converter.build_processed_scene()

            scene_name = _scene_name(obj)

            # Send the scene to the WebSocket client: the record writer's finished GLB as it is, or the
            # scene writer's trimesh scene with this converter's postprocessors.
            wc.update_scene(
                scene_name,
                native_glb if native_glb is not None else scene,
                purpose=params.purpose,
                scene_op=params.scene.operation,
                gltf_buffer_postprocessor=None if native_glb is not None else converter.buffer_postprocessor,
                gltf_tree_postprocessor=None if native_glb is not None else converter.tree_postprocessor,
                target_id=target_id,
            )

            if params.gltf_export_to_file is not None and native_glb is not None:
                out = pathlib.Path(params.gltf_export_to_file)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(native_glb)
            elif params.gltf_export_to_file is not None:
                if params._gltf_tree_postprocessor is None:
                    gltf_tree_postprocess = GltfTreePostProcessor(params.gltf_asset_extras_dict)
                else:
                    gltf_tree_postprocess = params._gltf_tree_postprocessor
                gltf_export_to_file = params.gltf_export_to_file
                if isinstance(gltf_export_to_file, str):
                    gltf_export_to_file = pathlib.Path(params.gltf_export_to_file)
                gltf_export_to_file.parent.mkdir(parents=True, exist_ok=True)
                scene.export(
                    gltf_export_to_file,
                    tree_postprocessor=gltf_tree_postprocess,
                    buffer_postprocessor=params.gltf_buffer_postprocessor,
                )

            if params.add_ifc_backend is True and type(obj) is Assembly:
                server_temp = Config().websockets_server_temp_dir
                if server_temp is not None:
                    backend_file_dir = server_temp
                elif params.backend_file_dir is not None:
                    backend_file_dir = params.backend_file_dir
                else:
                    backend_file_dir = pathlib.Path.cwd() / "temp"

                if isinstance(backend_file_dir, str):
                    backend_file_dir = pathlib.Path(backend_file_dir)

                ifc_file = backend_file_dir / f"{obj.name}.ifc"
                obj.to_ifc(ifc_file)

                wc.update_file_server(
                    FileObjectDC(
                        name=obj.name, file_type=FileTypeDC.IFC, purpose=FilePurposeDC.DESIGN, filepath=ifc_file
                    )
                )

        return renderer_instance

    def send_glb_file_to_viewer(self, name, glb_file: str | pathlib.Path, target_id=None, params: RenderParams = None):
        import gzip

        from ada.comms.wsock.client_sync import WebSocketClientSync
        from ada.visit.rendering.render_backend import is_gzip_file

        if is_gzip_file(glb_file):
            with gzip.open(glb_file, "rb") as f:
                scene = trimesh.load(f, file_type="glb")
        else:
            with open(glb_file, "rb") as f:
                scene = trimesh.load(f, file_type="glb")

        if params is None:
            params = RenderParams(serve_html=True)

        with WebSocketClientSync(self.host, self.ws_port) as wc:
            self.ensure_liveness(wc, target_id=target_id)
            # Send the scene to the WebSocket client
            wc.update_scene(
                name,
                scene,
                purpose=params.purpose,
                scene_op=params.scene.operation,
                gltf_buffer_postprocessor=params.gltf_buffer_postprocessor,
                gltf_tree_postprocessor=params.gltf_tree_postprocessor,
                target_id=target_id,
            )
        return scene


def _scene_name(obj) -> str:
    import trimesh

    if isinstance(obj, trimesh.Scene):
        file_name = getattr(obj.source, "file_name", None)
        return file_name.split(".")[0] if file_name is not None else "Scene"
    return getattr(obj, "name", None) or "Scene"


class GltfTreePostProcessor:
    def __init__(self, gltf_asset_extras_dict: dict):
        self.gltf_asset_extras_dict = gltf_asset_extras_dict

    def __call__(self, tree):
        if self.gltf_asset_extras_dict is not None:
            extras = tree.get("asset", {}).get("extras", {})
            extras.update(self.gltf_asset_extras_dict)
            tree["asset"]["extras"] = extras
