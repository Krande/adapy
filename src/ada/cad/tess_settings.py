"""One immutable value for everything a tessellation run reads.

The stream/native tessellators used to read their knobs (``ADA_STREAM_TESS_*``,
``ADAPY_CAD_BACKEND``) from ``os.environ`` deep inside the call, so callers selected a
track by writing the process environment and restoring it afterwards. Light jobs run on
threads, so two conversions in one process raced on that global state, and a value one
conversion set (the adaptive model scale) leaked into the next.

:class:`TessSettings` is resolved ONCE per run -- a ``CadConfig`` / plan first, the
environment as the default -- and passed explicitly down the call chain (into the STEP
stream converter, its spawn pool's worker processes, the native converters and the
``BatchTessellator``). The environment variables keep working as defaults.

Where a whole scene build has to run under settings it was not handed explicitly (a
viewer render, a comparison profile), :func:`tess_settings_scope` scopes them in a
:class:`contextvars.ContextVar` -- local to the running thread / task -- instead of the
process environment.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from ada.cad import CadBackend
    from ada.cad.registry import CadConfig

_SCOPED: contextvars.ContextVar["TessSettings | None"] = contextvars.ContextVar("ada_tess_settings", default=None)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_flag(name: str) -> bool | None:
    from ada.cad.registry import _TESS_ENV_FALSY

    v = os.environ.get(name)
    if v is None:
        return None
    return v.strip().lower() not in _TESS_ENV_FALSY  # "" is off


@dataclass(frozen=True)
class TessSettings:
    """Tessellation settings for one run.

    ``pipeline`` is the adacpp NGEOM stream kernel (``libtess2``, ``cdt``, ...), ``None``
    for the backend's own mesher. ``backend`` names the CAD backend (``"adacpp"`` /
    ``"occ"``), ``None`` for the active one. ``adaptive`` ``None`` leaves the choice to the
    call path's default; ``model_scale`` is the model reference size adaptive density
    relaxes against (0 = none, ``None`` = not pinned: a whole-file converter estimates it
    for the model it converts).
    """

    pipeline: str | None = None
    backend: str | None = None
    deflection: float | None = None
    angular_deg: float | None = None
    adaptive: bool | None = None
    model_scale: float | None = None
    face_regions: bool = False
    strict: bool = False
    simplify: bool = False
    simplify_threshold: float = 0.75
    simplify_target_error: float = 0.0
    fallback_angular_deg: float | None = None

    def __post_init__(self):
        from ada.cad.registry import (
            DEFAULT_STREAM_TESS_ANGULAR_DEG,
            DEFAULT_STREAM_TESS_DEFLECTION,
        )

        if self.deflection is None:
            object.__setattr__(self, "deflection", DEFAULT_STREAM_TESS_DEFLECTION)
        if self.angular_deg is None:
            object.__setattr__(self, "angular_deg", DEFAULT_STREAM_TESS_ANGULAR_DEG)
        if self.pipeline == "":
            object.__setattr__(self, "pipeline", None)

    # --- construction -----------------------------------------------------------------------

    @classmethod
    def from_env(cls) -> "TessSettings":
        """The settings the ``ADA_STREAM_TESS_*`` / ``ADAPY_CAD_BACKEND`` environment selects."""
        from ada.cad.registry import (
            DEFAULT_STREAM_TESS_ANGULAR_DEG,
            DEFAULT_STREAM_TESS_DEFLECTION,
        )

        ang = _env_float("ADA_STREAM_TESS_ANGULAR", DEFAULT_STREAM_TESS_ANGULAR_DEG)
        fallback = os.environ.get("ADA_STREAM_TESS_FALLBACK_ANGULAR")
        return cls(
            pipeline=(os.environ.get("ADA_STREAM_TESS_PIPELINE") or "").strip() or None,
            backend=(os.environ.get("ADAPY_CAD_BACKEND") or "").strip() or None,
            deflection=_env_float("ADA_STREAM_TESS_DEFLECTION", DEFAULT_STREAM_TESS_DEFLECTION),
            angular_deg=ang,
            adaptive=_env_flag("ADA_STREAM_TESS_ADAPTIVE"),
            model_scale=(
                _env_float("ADA_STREAM_TESS_MODEL_SCALE", 0.0)
                if os.environ.get("ADA_STREAM_TESS_MODEL_SCALE") is not None
                else None
            ),
            face_regions=bool(_env_flag("ADA_STREAM_TESS_FACE_REGIONS")),
            strict=bool(_env_flag("ADA_STREAM_TESS_STRICT")),
            simplify=bool(os.environ.get("ADA_STREAM_SIMPLIFY")),
            simplify_threshold=_env_float("ADA_STREAM_SIMPLIFY_THRESHOLD", 0.75),
            simplify_target_error=_env_float("ADA_STREAM_SIMPLIFY_TARGET_ERROR", 0.0),
            fallback_angular_deg=_env_float("ADA_STREAM_TESS_FALLBACK_ANGULAR", ang) if fallback else None,
        )

    @classmethod
    def current(cls) -> "TessSettings":
        """The settings in scope (see :func:`tess_settings_scope`), else the environment's."""
        scoped = _SCOPED.get()
        return scoped if scoped is not None else cls.from_env()

    @classmethod
    def resolve(cls, cad_config: "CadConfig | None" = None, **overrides) -> "TessSettings":
        """``cad_config`` (when given) over the current settings, then ``overrides``.

        A config selects its track completely: an OCC-track config clears any stream
        pipeline the environment carries rather than inheriting it."""
        base = cls.current()
        if cad_config is not None:
            base = base.with_cad_config(cad_config)
        return base.replace(**overrides) if overrides else base

    def with_cad_config(self, cad_config: "CadConfig") -> "TessSettings":
        from ada.cad.registry import CadBackendName, TessellationPath

        cad_config.validate()
        track = cad_config.track
        if track is None:
            path = cad_config.path
            backend = path.backend if isinstance(path, TessellationPath) else CadBackendName.OCC
            pipeline = path.pipeline if isinstance(path, TessellationPath) else None
        else:
            backend, pipeline = track.backend, track.pipeline
        kw: dict = {"backend": backend.value, "pipeline": pipeline}
        if pipeline is not None:
            kw.update(deflection=cad_config.deflection, angular_deg=cad_config.angular_deg)
            kw["simplify"] = bool(cad_config.simplify)
        else:
            kw["simplify"] = False
        return self.replace(**kw)

    def replace(self, **changes) -> "TessSettings":
        return dataclasses.replace(self, **changes)

    # --- derived answers --------------------------------------------------------------------

    def is_adaptive(self, default: bool) -> bool:
        return default if self.adaptive is None else bool(self.adaptive)

    def adaptive_model_scale(self, default: bool) -> float:
        """``model_scale`` when adaptive density is on for this call path, else 0."""
        return (self.model_scale or 0.0) if self.is_adaptive(default) else 0.0

    def fallback_angular(self) -> float:
        return self.angular_deg if self.fallback_angular_deg is None else self.fallback_angular_deg

    def cad_backend(self) -> "CadBackend":
        """The CAD backend these settings name (the active one when unnamed)."""
        from ada.cad import _scoped_backend, active_backend
        from ada.cad.registry import check_settings_backend

        check_settings_backend(self.backend)  # before active_backend, which may refuse the variable
        be = active_backend()
        if self.backend is None or _same_backend(be.name, self.backend):
            return be
        return _scoped_backend(self.backend)


def _same_backend(active_name: str, wanted: str) -> bool:
    aliases = {"pythonocc-core": "occ", "pyocc": "occ"}
    return aliases.get(active_name, active_name) == aliases.get(wanted, wanted)


def scoped_settings() -> TessSettings | None:
    """The settings set by an enclosing :func:`tess_settings_scope`, if any."""
    return _SCOPED.get()


@contextlib.contextmanager
def tess_settings_scope(settings: TessSettings) -> Iterator[TessSettings]:
    """Make ``settings`` the current ones for the block, in this thread / task only."""
    token = _SCOPED.set(settings)
    try:
        yield settings
    finally:
        _SCOPED.reset(token)
