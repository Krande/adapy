from __future__ import annotations

import pathlib
import warnings
from typing import TYPE_CHECKING, Literal

from ada.cad.no_kernel import NoCadKernelError
from ada.visit.render_params import RenderParams
from ada.visit.scene_converter import SceneConverter

if TYPE_CHECKING:
    import trimesh
    from IPython.display import HTML

    from ada import FEM, Assembly, Part
    from ada.base.physical_objects import BackendGeom
    from ada.fem.results.common import FEAResult
    from ada.visit.rendering.renderer_react import RenderBackend


Renderer = Literal["react", "trimesh"]

#: The keyword arguments of ``show()`` that only the removed websocket viewer used. Still accepted, and
#: ignored, so a script written for it keeps running.
REMOVED_WEBSOCKET_ARGUMENTS: frozenset[str] = frozenset(
    {
        "host",
        "ws_port",
        "port",
        "server_exe",
        "server_args",
        "run_ws_in_thread",
        "unique_viewer_id",
        "unique_id",
        "liveness_timeout",
        "ping_timeout",
        "force_ws",
        "add_ifc_backend",
    }
)


def ignore_removed_websocket_arguments(where: str, kwargs: dict, stacklevel: int = 3) -> None:
    """Ignore the arguments in ``kwargs`` that belonged to the websocket viewer, with one
    DeprecationWarning naming them; any other keyword is a TypeError, as for an unknown argument."""
    unknown = [k for k in kwargs if k not in REMOVED_WEBSOCKET_ARGUMENTS]
    if unknown:
        raise TypeError(f"{where}() got an unexpected keyword argument {unknown[0]!r}")
    if kwargs:
        names = ", ".join(sorted(kwargs))
        warnings.warn(
            f"{where}(): {names} only applied to the websocket viewer, which is gone; the argument is ignored "
            "(show() opens the local viewer, or runtime='static' for a page with the model inlined)",
            DeprecationWarning,
            stacklevel=stacklevel,
        )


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
    local REST viewer) or ``"static"`` (the viewer page with the model inlined, served from this
    process). None reads ``$ADA_VIEWER_RUNTIME``. A notebook shows the inlined page in its output
    whatever the runtime."""

    def __init__(
        self,
        renderer: Renderer = "react",
        embed_glb: bool = False,
        render_backend: RenderBackend | None = None,
        runtime: str | None = None,
        **deprecated_kwargs,
    ):
        ignore_removed_websocket_arguments("RendererManager", deprecated_kwargs)
        self.renderer = resolve_renderer(renderer)
        self.runtime = runtime
        # The viewer's draw backend for a viewer this opens; None keeps the one it last used.
        self.render_backend = render_backend
        self._is_in_notebook = None
        self.embed_glb = embed_glb

    def start_server(self, **deprecated_kwargs) -> None:
        """Make sure the local viewer runs, starting it if it does not. Kept for compatibility with code
        written for the websocket viewer's ``start_server()``; ``show()`` and
        :meth:`send_glb_file_to_viewer` start the viewer themselves, so calling this first is optional."""
        ignore_removed_websocket_arguments("RendererManager.start_server", deprecated_kwargs)
        from ada.visit.local_runtime import connect

        connect()

    def send_glb_file_to_viewer(self, name, glb_file: str | pathlib.Path, target_id=None, params: RenderParams = None):
        """Open the GLB file ``glb_file`` (plain or gzip) in the local viewer as ``name``, the way ``show()``
        does; returns the key it is stored under. Kept for compatibility with code written for the
        websocket viewer: ``target_id`` named one of its viewers and is ignored (with a DeprecationWarning
        when given). ``params.scene`` asks for the model to be added to what is shown rather than
        replacing it."""
        import gzip

        from ada.comms.fb_wrap_model_gen import SceneOperationsDC
        from ada.visit.local_runtime import show_glb
        from ada.visit.rendering.render_backend import is_gzip_file

        if target_id is not None:
            warnings.warn(
                "send_glb_file_to_viewer(): target_id named a websocket viewer and is ignored; "
                "the file is opened in the local viewer",
                DeprecationWarning,
                stacklevel=2,
            )
        path = pathlib.Path(glb_file)
        glb = gzip.decompress(path.read_bytes()) if is_gzip_file(path) else path.read_bytes()
        replace = params is None or params.scene is None or params.scene.operation != SceneOperationsDC.ADD
        return show_glb(glb, name, replace=replace, render_backend=self.render_backend)

    def is_in_notebook(self):
        if self._is_in_notebook is None:
            from ada.visit.utils import in_notebook

            self._is_in_notebook = in_notebook()

        return self._is_in_notebook

    def render(
        self,
        obj: BackendGeom | Part | Assembly | FEAResult | FEM | trimesh.Scene,
        params: RenderParams,
        auto_embed_glb_in_notebook=True,
        force_embed_glb=False,
        always_use_external_viewer=False,
        **deprecated_kwargs,
    ) -> HTML | None:
        """
        Render the given object using the specified renderer.


        Parameters:
        - obj: The object to render, can be a BackendGeom, Part, Assembly, FEAResult, FEM, or trimesh.Scene.
        - params: RenderParams object containing rendering parameters.
        - auto_embed_glb_in_notebook: If True, automatically embeds GLB in Jupyter Notebook.
        - force_embed_glb: If True, forces embedding of GLB in the viewer.
        - always_use_external_viewer: If True, always uses an external viewer even if in a notebook.
        """
        from ada.visit.glb_export import export_env

        ignore_removed_websocket_arguments("RendererManager.render", deprecated_kwargs)
        # Tessellate as adapy's GLB export does (the stream engine, the CDT seam weld), whichever
        # writer draws it below.
        with export_env(obj):
            return self._render(obj, params, auto_embed_glb_in_notebook, force_embed_glb, always_use_external_viewer)

    def _render(self, obj, params, auto_embed_glb_in_notebook, force_embed_glb, always_use_external_viewer):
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
                return renderer_obj.get_notebook_renderer_widget(embed_base64_glb=encoded)
            return self._serve_static(renderer_obj, params, encoded)

        from ada.visit.local_runtime import resolve_runtime

        runtime = resolve_runtime(self.runtime)
        if runtime == "local" and not params.serve_html:
            try:
                return self._render_local(obj, params, converter, native_glb)
            except NoCadKernelError:
                raise  # there is nothing to show: the static page needs the same GLB
            except Exception as e:  # noqa: BLE001 - any failure to reach the viewer falls back the same way
                from ada.config import logger

                logger.warning(
                    f"show(): the local viewer could not show {getattr(obj, 'name', obj)!r} ({e}); "
                    "showing the static page instead"
                )
                runtime = "static"
        return self._serve_static(renderer_obj, params, encoded_glb())

    @staticmethod
    def _serve_static(renderer_obj, params: RenderParams, encoded: str):
        return renderer_obj.serve_html(
            web_port=params.serve_web_port,
            embed_base64_glb=encoded,
            gltf_buffer_postprocessor=params.gltf_buffer_postprocessor,
            gltf_tree_postprocessor=params.gltf_tree_postprocessor,
        )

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


def _scene_name(obj) -> str:
    import trimesh

    if isinstance(obj, trimesh.Scene):
        file_name = getattr(obj.source, "file_name", None)
        return file_name.split(".")[0] if file_name is not None else "Scene"
    return getattr(obj, "name", None) or "Scene"
