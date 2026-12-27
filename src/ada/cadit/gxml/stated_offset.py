"""The curve offset of a beam in a Genie XML, as the file states it.

A beam holds the offset at its two ends, ``e1`` and ``e2``, as global vectors. On a straight beam that is
all there is to it. Along a curve it is not: an offset that varies in global axes and one that varies in the
axes of the curve differ between the same two ends, and a wrapper (``reparameterized_beam_curve_offset``,
``curve_end_offset``) moves the points between them. So the reader keeps the statement on the beam and the
writer repeats it, as long as the beam still has the offset it was read with.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from ada import Beam

REPARAMETERIZED = "reparameterized_beam_curve_offset"
END_OFFSET = "curve_end_offset"

#: How much an offset may differ from the one read and still be it, in the model's unit.
_SAME = 1e-9


@dataclass(frozen=True)
class StatedOffset:
    """``end1`` and ``end2`` are components in the beam's axes at that end where ``local``, else in the beam's
    parent system. ``taken`` is what the beam took from it: the offsets of the section's centroid at its ends."""

    end1: tuple
    end2: tuple
    local: bool
    wrapper: str | None
    keep_axial: tuple[bool, bool]
    taken: np.ndarray

    def keep_on(self, bm: Beam) -> None:
        bm._gxml_stated_offset = self

    @staticmethod
    def of(bm: Beam) -> StatedOffset | None:
        """The offset ``bm`` was read with. None where there is none, or the beam has got another since."""
        stated = getattr(bm, "_gxml_stated_offset", None)
        if stated is None:
            return None
        return stated if np.abs(offsets_of(bm) - stated.taken).max() <= _SAME else None

    def to_element(self, bm: Beam) -> ET.Element:
        from ada.api.transforms import to_global_vectors

        ends = [np.asarray(o, dtype=float) for o in (self.end1, self.end2)]
        if not self.local:
            ends = [np.asarray(to_global_vectors(bm, o), dtype=float) for o in ends]
        root = inner = ET.Element("curve_offset")
        if self.wrapper is not None:
            keep = {}
            if self.wrapper == END_OFFSET:
                keep = {
                    f"keep_axial_eccentricity_at_end{i}": str(k).lower() for i, k in enumerate(self.keep_axial, start=1)
                }
            inner = ET.SubElement(ET.SubElement(root, self.wrapper, keep), "curve_offset")
        system = {"use_local_system": str(self.local).lower()}
        if np.allclose(*ends, rtol=0.0, atol=_SAME):
            ET.SubElement(ET.SubElement(inner, "constant_curve_offset", system), "constant_offset", _xyz(ends[0]))
        else:
            varying = ET.SubElement(inner, "linear_varying_curve_offset", system)
            for i, o in enumerate(ends, start=1):
                ET.SubElement(varying, f"offset_end{i}", _xyz(o))
        return root


def offsets_of(bm: Beam) -> np.ndarray:
    """The offset of the section's centroid at each end of ``bm``, as vectors in its parent system."""
    axes = (bm.xvec, bm.yvec, bm.up)
    data = bm.offset_helper.curve_offset_local(axes=axes, strict_centroid=False)
    return np.array([data.end1, data.end2], dtype=float) @ np.array([list(v) for v in axes], dtype=float)


def _xyz(o) -> dict[str, str]:
    return {k: f"{float(v) + 0.0:.12g}" for k, v in zip("xyz", o)}
