"""STEP writer backed by the adacpp CAD backend.

Mirrors the public surface of :class:`ada.cadit.step.write.writer.StepWriter`
(``add_shape`` + ``export``) but accumulates opaque adacpp shape handles and
defers the actual OCAF/XCAF STEP write to ``active_backend().write_step`` — so
STEP export works in a pure-adacpp environment with no pythonocc installed.

The OCC StepWriter and this one are selected behind ``ada.cad.doc.DocBackend``
(:class:`OccDocBackend` vs :class:`AdacppDocBackend`).
"""

from __future__ import annotations

import pathlib
import shutil
import tempfile
from typing import Any

from ada.base.units import Units
from ada.cadit.step.write.joined_parts import JoinedStepParts
from ada.config import logger
from ada.visit.colors import Color

#: adapy's schema names -> the values OCCT's ``write.step.schema`` accepts. OCCT ignores a value it
#: does not know -- silently, keeping AP214 -- and "AP242" is not one of its names: AP242 is
#: "AP242DIS". Shared with the pythonocc writer (``ada.occ.step.writer``), which sets the same static.
OCCT_STEP_SCHEMAS = {"AP203": "AP203", "AP214": "AP214IS", "AP242": "AP242DIS"}


#: So many shapes are written at a time. A model with no more than that is one file of OCCT's, as it wrote it.
SHAPES_IN_A_PART = 250


def occt_step_schema(schema: str) -> str:
    """The ``write.step.schema`` value for ``schema`` ("AP203" / "AP214" / "AP242", any case; an
    OCCT name passes through). Raises ``ValueError`` for anything else rather than writing AP214."""
    name = str(schema).strip().upper()
    if name in OCCT_STEP_SCHEMAS:
        return OCCT_STEP_SCHEMAS[name]
    if name in OCCT_STEP_SCHEMAS.values() or name in ("AP214CD", "AP214DIS"):
        return name
    raise ValueError(f"unknown STEP schema {schema!r}; expected one of {sorted(OCCT_STEP_SCHEMAS)}")


class AdacppStepWriter:
    # `schema` is a plain string ("AP203"/"AP214"/"AP242") rather than the
    # StepSchema enum so this module stays free of ada.cadit.step.write.writer,
    # which top-level-imports OCC (the whole point is to avoid pythonocc here).
    def __init__(self, top_level_name: str = "Assembly", units: Units = Units.M, schema: str = "AP214"):
        self.top_level_name = top_level_name
        self.units = units
        self.schema = schema if isinstance(schema, str) else schema.value
        self._shapes: list[Any] = []
        self._names: list[str] = []
        self._colors: list[tuple[float, float, float]] = []
        #: Where a model of several parts is put together: the folder of the file to write, which has room for it.
        self.work_dir: pathlib.Path | str | None = None
        self._folder: tempfile.TemporaryDirectory | None = None
        self._joined: JoinedStepParts | None = None
        # AP203 has one set of approvals for each product, and every part has its own for the root assembly.
        self._in_parts = occt_step_schema(self.schema) != "AP203"

    def add_shape(self, shape: Any, name: str, rgb_color=None, parent=None):
        # `parent` (sub-assembly nesting) is accepted for API parity with the
        # OCC StepWriter but not modelled here — adacpp.write_step builds a flat
        # assembly under one top-level label, which is all current callers need.
        if rgb_color is None:
            rgb = (1.0, 0.0, 0.0)
        elif isinstance(rgb_color, str):
            rgb = Color.from_str(rgb_color).rgb
        else:
            rgb = tuple(float(c) for c in rgb_color)
        if self._in_parts and len(self._shapes) >= SHAPES_IN_A_PART:
            self._write_part()
        self._shapes.append(shape)
        self._names.append(str(name))
        self._colors.append(rgb)

    def _write_part(self) -> None:
        """Write the shapes there are and let go of them."""
        if self._folder is None:
            if self.work_dir is not None:
                pathlib.Path(self.work_dir).mkdir(parents=True, exist_ok=True)
            self._folder = tempfile.TemporaryDirectory(prefix=".step_parts_", dir=self.work_dir)
            self._joined = JoinedStepParts(pathlib.Path(self._folder.name) / "joined.stp")
        part = pathlib.Path(self._folder.name) / "part.stp"
        self._write(part)
        if not self._joined.add(part):
            logger.info("the STEP file is written in one piece: OCCT's root assembly is not laid out as expected")
            self._in_parts = False
            self._folder.cleanup()
            self._folder = self._joined = None
            return
        part.unlink()
        self._shapes, self._names, self._colors = [], [], []

    def _write(self, step_file: pathlib.Path) -> None:
        from ada.cad import active_backend

        active_backend().write_step(
            self._shapes, self._names, self._colors, str(step_file), self.units.value, occt_step_schema(self.schema)
        )

    def export(self, step_file: pathlib.Path | str):
        step_file = pathlib.Path(step_file)
        step_file.parent.mkdir(parents=True, exist_ok=True)
        if self._joined is None:
            self._write(step_file)
            return
        with self._folder:
            self._write_part()
            self._joined.close()
            shutil.move(self._joined.path, step_file)
