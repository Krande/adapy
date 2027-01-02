from __future__ import annotations

import math
from enum import Enum
from typing import TYPE_CHECKING, NamedTuple, Optional

import numpy as np

from ada.core.vector_utils import (
    is_exact_identity_rot_matrix,
    is_identity_rot_matrix,
    vectors_are_close,
)
from ada.sections.categories import BaseTypes

if TYPE_CHECKING:
    from ada import Beam, Direction, Placement, Point


class Justification(Enum):
    NA = "neutral axis"
    TOS = "top of steel"
    CUSTOM = "custom"
    UNSET = "unset"

    # New semantic values (explicit)
    FLUSH_TOP = "flush_top"
    FLUSH_BOTTOM = "flush_bottom"

    @staticmethod
    def from_str(label: str) -> "Justification":
        label = label.strip().lower()

        if label in ("na", "neutral axis"):
            return Justification.NA
        if label in ("tos", "top of steel"):
            return Justification.TOS
        if label in ("custom",):
            return Justification.CUSTOM
        if label in ("unset",):
            return Justification.UNSET

        # New explicit strings
        if label in ("flush_top", "flush top"):
            return Justification.FLUSH_TOP
        if label in ("flush_bottom", "flush bottom"):
            return Justification.FLUSH_BOTTOM

        raise ValueError(f"Unknown justification string: {label}")


def resolve_justification(beam: "Beam", just: Justification) -> Optional["Direction"]:
    from ada import Direction

    # ---- validation ----
    if not isinstance(just, Justification):
        raise ValueError(f"Unknown justification: {just}")

    if just == Justification.NA:
        return Direction(0, 0, 0)

    # Top of steel is the top of the profile on the node line: flush top (an angle's origin, a T's flange top).
    if just == Justification.TOS:
        just = Justification.FLUSH_TOP

    if just in (Justification.CUSTOM, Justification.UNSET):
        return None

    sec = beam.section
    zv = beam.up

    sign = 1.0 if just == Justification.FLUSH_TOP else -1.0

    if sec.type in (BaseTypes.TUBULAR, BaseTypes.CIRCULAR):
        return sign * zv * float(sec.r)

    if sec.h is None:
        return Direction(0, 0, 0)

    if sec.type == BaseTypes.ANGULAR:
        if just == Justification.FLUSH_TOP:
            return Direction(0, 0, 0)
        return (-zv) * float(sec.h)

    if sec.type == BaseTypes.CHANNEL:
        # flush at the top or the bottom, and centred sideways on its centroid, as GeniE has it
        sideways = float(section_centroid_offset_local(sec, strict=False)[1])
        return sign * zv * float(sec.h) / 2.0 + beam.yvec * sideways

    return sign * zv * float(sec.h) / 2.0


# todo this is the old method, remove when calls are updates
def get_offset_from_justification(beam: "Beam", just: Justification) -> Optional["Direction"]:
    """
    Backward-compatible name.
    Keep for now; later we can deprecate and rename everywhere to resolve_justification().
    """
    return resolve_justification(beam, just)


# todo remove and replace this function??
def get_justification(beam: Beam) -> Justification:
    """Justification line"""

    # todo instead use beam.justification
    #  the below tries to set justification bases on some logic, instead, the justification should be set when creating a beam?

    # Check if both self.e1 and self.e2 are None
    if beam.section.type in (beam.section.TYPES.TUBULAR, beam.section.TYPES.CIRCULAR):
        bm_height = beam.section.r * 2
    else:
        bm_height = beam.section.h

    if beam.e1 is None and beam.e2 is None:
        return Justification.NA
    elif beam.e1 is None or beam.e2 is None:
        return Justification.CUSTOM
    elif beam.e1.is_equal(beam.e2) and beam.e1.is_equal(beam.up * bm_height / 2):
        return Justification.TOS
    else:
        return Justification.CUSTOM


def section_centroid_offset_local(section, strict: bool = True) -> np.ndarray:
    """Where the section's centroid sits relative to its profile origin, as local ``(x, y, z)``.

    Only ANGULAR, TPROFILE and CHANNEL sections carry a correction: every other type is drawn with its
    origin on its centroid (an I, a box, a tube) or has no usable centroid (GENERAL, whose Cgy/Cgz are
    frequently undefined in Sesam GBEAMG records), so those return zero and demand nothing.

    - ANGULAR: the profile hangs below its origin (z in ``[-h, 0]``), so the centroid is ``Cgz - h``.
    - TPROFILE: the origin is mid-height, so the centroid is ``Cgz - h/2``.
    - CHANNEL: the origin is at mid-height on the back of the web, so the centroid is beside it, towards the
      flanges, and above or below it too where the flanges differ. It is that of the outline the solid is drawn
      with, its fillets included (``ada.sections.properties.channel_centroid``).

    The sideways place of the centroid of an ANGULAR is not in it: its solid has the back of its web on the line.

    One of the first two lacking ``Cgz`` (or ``h``) raises ValueError when ``strict``. Otherwise -- the
    FEM paths, which must still write a deck for a section read from a file that never said where its
    centroid is -- the section is taken as centred, and that is recorded in the conversion report as
    an approximation rather than left as a silent zero.
    """
    sec_type = section.type
    if sec_type == BaseTypes.CHANNEL:
        from ada.sections.properties import channel_centroid

        y, z = channel_centroid(section)
        return np.array([0.0, y, z], dtype=float)
    if sec_type not in (BaseTypes.ANGULAR, BaseTypes.TPROFILE):
        return np.zeros(3)

    p = section.properties
    h = float(section.h) if section.h is not None else None
    problem = None
    if getattr(p, "Cgz", None) is None:
        problem = f"missing geometric centroid (Cgz). section.properties: {p}"
    elif h is None:
        problem = "requires h to compute the centroid offset."
    if problem is not None:
        msg = f"Section '{section.name}', section type: {sec_type} {problem}"
        if strict:
            raise ValueError(msg)
        from ada.fem.formats import conversion_report

        conversion_report.current().approximated(
            "beam eccentricity",
            "Section",
            section.name,
            "no geometric centroid; the section is taken as centred on its profile origin when an offset is "
            "carried to the FEM",
            type=str(sec_type),
        )
        return np.zeros(3)
    cgz = float(p.Cgz)
    dz = cgz - h if sec_type == BaseTypes.ANGULAR else cgz - h / 2.0
    return np.array([0.0, 0.0, dz], dtype=float)


def beam_no_offset_reference() -> str:
    """What a beam that states no offset (no ``e1``/``e2``, justification NA/UNSET) has on its node line:
    ``"centroid"`` (the default, as GeniE) or ``"origin"`` (the profile origin: an angle's web top, a T's
    mid-height, mid-height on the back of a channel's web). ``Config().geom_beam_no_offset_reference``; every
    consumer of the no-offset rule reads it here, so the solid, the COG, the FEM eccentricity and the exporters agree.
    """
    from ada.config import BEAM_NO_OFFSET_REFERENCES, Config, _beam_no_offset_reference

    value = getattr(Config(), "geom_beam_no_offset_reference", BEAM_NO_OFFSET_REFERENCES[0])
    return _beam_no_offset_reference(value)


def _flush_taper(beam: "Beam") -> Justification | None:
    """The flush alignment the ``taper_type`` of a tapered channel states. The other tapered sections have theirs in
    their solid alone."""
    if getattr(beam, "taper", None) is None or beam.section.type != BaseTypes.CHANNEL:
        return None
    from ada.api.beams.beam_tapered import TaperTypes

    return {
        TaperTypes.FLUSH_TOP: Justification.FLUSH_TOP,
        TaperTypes.FLUSH_BOTTOM: Justification.FLUSH_BOTTOM,
    }.get(beam.taper_type)


def end_centroid_offsets_local(beam: "Beam", strict: bool = True) -> tuple[np.ndarray, np.ndarray]:
    """:func:`section_centroid_offset_local` at each end of ``beam``: they differ on a tapered channel. Any other
    tapered beam is taken with its first section."""
    add = section_centroid_offset_local(beam.section, strict=strict)
    taper = getattr(beam, "taper", None)
    if taper is None or beam.section.type != BaseTypes.CHANNEL or taper.type != BaseTypes.CHANNEL:
        return add, add
    return add, section_centroid_offset_local(taper, strict=strict)


def no_offset_node_line_local(section, strict: bool = False) -> np.ndarray:
    """Where the node line of a beam that states no offset sits against the profile origin, as local
    ``(x, y, z)``: the centroid's place (:func:`section_centroid_offset_local`) under ``"centroid"``, zero
    under ``"origin"`` (:func:`beam_no_offset_reference`). What a reader that gets the profile's placement
    from a file (an IFC extrusion's position) moves it by to find the node line."""
    if beam_no_offset_reference() == "origin":
        return np.zeros(3)
    return section_centroid_offset_local(section, strict=strict)


def _pure_translation(place_abs: "Placement") -> np.ndarray | None:
    """The origin of ``place_abs`` as a float array when its rotation is the identity to the last bit
    (moving a point by it is then exactly ``p + origin``), else None."""
    if not (place_abs._xdir is None and place_abs._ydir is None and place_abs._zdir is None):
        if not is_exact_identity_rot_matrix(place_abs.rot_matrix):
            return None
    return np.asarray(place_abs.origin, dtype=float)


def _offset_axes(beam: "Beam", axes) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The axes the offsets of ``beam`` are along, from its own. ``Beam.up`` need not be square to an inclined beam. That
    of a channel is made so, as its solid has it (``geom_beams.straight_beam_frame``); the other sections take it as it
    is."""
    x, y, up = (np.asarray(v, dtype=float) for v in axes)
    if beam.section.type == BaseTypes.CHANNEL:
        slope = float(up @ x)
        if slope != 0.0:
            square = up - slope * x
            size = math.sqrt(float(square @ square))
            up = square / size if size > 1e-12 else up
    return x, y, up


class CurveOffsetResult(NamedTuple):
    end1: tuple[float, float, float]
    end2: tuple[float, float, float]
    avg: tuple[float, float, float]
    is_varying: bool


class OffsetHelper:
    def __init__(self, beam: Beam):
        self.beam = beam

    def _local_axes_in_absolute(self, place_abs: "Placement" = None, ident_place: "Placement" = None):
        """
        Returns (xvec, yvec, up) expressed in the absolute/global system,
        respecting self.placement rotations (same logic as exporter).

        ``place_abs`` optionally supplies the beam's precomputed absolute
        placement so callers that already resolved it (the shared COG/length
        path) don't walk the ancestry again. ``ident_place`` likewise supplies
        the global reference frame, which is the same object for every beam.
        """
        from ada import Placement

        xvec = self.beam.xvec
        yvec = self.beam.yvec
        up = self.beam.up

        if self.beam.placement is not None:
            if place_abs is None:
                place_abs = self.beam.placement.get_absolute_placement(include_rotations=True)

            # Only transform if rotation differs
            if not is_identity_rot_matrix(place_abs.rot_matrix):
                if ident_place is None:
                    ident_place = Placement()
                ori_vectors = place_abs.transform_array_from_other_place(
                    np.asarray([xvec, yvec, up]), ident_place, ignore_translation=True
                )
                xvec = ori_vectors[0]
                yvec = ori_vectors[1]
                up = ori_vectors[2]

        return xvec, yvec, up

    def _point_to_absolute(
        self, p: np.ndarray, place_abs: "Placement" = None, ident_place: "Placement" = None
    ) -> np.ndarray:
        """
        Transforms a point p from the beam's local system into absolute/global,
        using self.placement. If identity, returns p unchanged.

        ``place_abs`` and ``ident_place`` optionally supply the beam's
        precomputed absolute placement and the shared global reference frame
        (see _local_axes_in_absolute).
        """
        from ada import Placement

        if self.beam.placement is None:
            return p

        if place_abs is None:
            place_abs = self.beam.placement.get_absolute_placement(include_rotations=True)
        if ident_place is None:
            ident_place = Placement()

        # include translation
        return place_abs.transform_array_from_other_place(np.asarray([p]), ident_place, ignore_translation=False)[0]

    def curve_offset_local(self, axes=None, strict_centroid: bool = True) -> CurveOffsetResult:
        """
        Compute local (x,y,z) curve offsets for Genie / COG, at end1 and end2.

        Returns a CurveOffsetResult object with:
          - end1: (ox1, oy1, oz1)
          - end2: (ox2, oy2, oz2)
          - avg:  (ox,  oy,  oz)
          - is_varying: bool

        Notes:
        - Uses geometric centroid Cgy/Cgz.
        - Uses sign convention: local offsets start from -e.
        - ``axes`` optionally supplies the precomputed (x,y,up) absolute basis
          from _local_axes_in_absolute so the shared COG/length path doesn't
          recompute it here.
        - ``strict_centroid=False`` takes an ANGULAR/TPROFILE section with no centroid as centred
          instead of raising (see :func:`section_centroid_offset_local`).
        - One of ``e1``/``e2`` alone means zero at the other end. ``Justification.CUSTOM`` with neither
          raises ValueError: nothing says where the beam is.
        """

        # where the centroid sits relative to the profile origin, at each end
        add1, add2 = end_centroid_offsets_local(self.beam, strict=strict_centroid)
        if self.beam.justification != Justification.CUSTOM and self.has_centroid_on_line():
            # No offset stated: the section CENTROID is on the node line -- what "neutral axis" says, what
            # GeniE does (no GECCEN, and a beam with no curve offset drawn on its centroid) and what the Sesam
            # writer carries. Before this, the profile ORIGIN was on the node line, so an angle or a T with no
            # offset was drawn, tied (Abaqus) and written back to GeniE (-0.1354 for an HP220x10) one
            # centroid shift off it.
            zero = (0.0, 0.0, 0.0)
            return CurveOffsetResult(end1=zero, end2=zero, avg=zero, is_varying=False)

        # Absolute axes for the beam's local basis (x, y, up) expressed in global coords
        if axes is None:
            axes = self._local_axes_in_absolute()
        x_abs, y_abs, up_abs = _offset_axes(self.beam, axes)

        def abs_vec_to_local_components(v_abs: np.ndarray) -> np.ndarray:
            """Project an absolute/global vector onto (x,y,up) -> local components."""
            return np.array(
                [float(np.dot(v_abs, x_abs)), float(np.dot(v_abs, y_abs)), float(np.dot(v_abs, up_abs))],
                dtype=float,
            )

        # --- e1/e2 as absolute vectors ---
        e1_abs = np.array([*self.beam.e1], dtype=float) if self.beam.e1 is not None else np.zeros(3)
        e2_abs = np.array([*self.beam.e2], dtype=float) if self.beam.e2 is not None else np.zeros(3)

        # ------------------------------------------------------------------
        # Fallback: derive numeric e from justification intent (if no e1/e2)
        # ------------------------------------------------------------------
        if self.beam.e1 is None and self.beam.e2 is None:

            just = self.beam.justification
            sec0 = self.beam.section
            zv_abs = np.asarray(self.beam.up, dtype=float)  # beam.up is "top" in absolute coords
            if sec0.type == sec0.TYPES.CHANNEL:
                zv_abs = up_abs  # also in a part that is turned

            # If imported from Genie, prefer explicit aligned metadata
            alignment_str = None
            if getattr(self.beam, "metadata", None):
                alignment_str = self.beam.metadata.get("aligned_curve_offset_alignment")

            if alignment_str == "flush_top":
                just = Justification.FLUSH_TOP
            elif alignment_str == "flush_bottom":
                just = Justification.FLUSH_BOTTOM
            # Top of steel is flush top: the top of the profile on the node line (``resolve_justification``). This
            # was -h/2 * up, which put the BOTTOM of the steel on the node line.
            if just == Justification.TOS:
                just = Justification.FLUSH_TOP

            if just in (Justification.NA, Justification.UNSET):
                just = _flush_taper(self.beam) or just

            if just in (Justification.NA, Justification.UNSET):
                # ``geom_beam_no_offset_reference = "origin"``: the profile ORIGIN is on the node line, i.e. a zero
                # ``e``, and the centroid sits one centroid shift (``section_centroid_offset_local``) off it.
                e1_abs = np.zeros(3)
                e2_abs = np.zeros(3)
            elif just in (Justification.FLUSH_TOP, Justification.FLUSH_BOTTOM):
                flush_factor = 1.0 if just == Justification.FLUSH_TOP else -1.0

                # --- section-specific rules (match Genie semantics) ---
                if sec0.type == sec0.TYPES.ANGULAR:
                    # An angle's profile hangs below its origin (z in [-h, 0]), so flush_top is the
                    # origin on the node line and flush_bottom is the origin h ABOVE it: e = -h * up,
                    # the same vector ``resolve_justification`` gives. This was +h * up, which put the
                    # profile 2h below the node and gave an HP220x10 -0.35543 where GeniE has +0.08457.
                    if just == Justification.FLUSH_TOP:
                        e_abs = zv_abs * 0.0
                    else:
                        e_abs = -zv_abs * float(sec0.h)

                elif sec0.type in (sec0.TYPES.TUBULAR, sec0.TYPES.CIRCULAR):
                    # A round bar has a radius and no h, as a tube (``resolve_justification`` agrees):
                    # flush top / bottom on its radius, not a TypeError on ``float(None)``.
                    e_abs = flush_factor * zv_abs * float(sec0.r)

                else:
                    e_abs = flush_factor * zv_abs * (float(sec0.h) / 2.0)

                e1_abs = np.array(e_abs, dtype=float)
                e2_abs = np.array(e_abs, dtype=float)
                if sec0.type == sec0.TYPES.CHANNEL:
                    # GeniE's flush beam has its centroid straight above or below the line
                    h2 = float(getattr(self.beam, "taper", sec0).h)
                    e1_abs = e1_abs + y_abs * add1[1]
                    e2_abs = flush_factor * zv_abs * (h2 / 2.0) + y_abs * add2[1]
            elif just == Justification.CUSTOM:
                raise ValueError(f"Beam '{self.beam.name}': custom justification needs e1 or e2, and it has neither")
            else:
                raise ValueError(f"Unknown justification: {just}")

        # --- your sign convention: local offsets start from -e ---
        off1_abs = -e1_abs
        off2_abs = -e2_abs

        # Convert absolute offsets -> LOCAL components (x,y,up)
        off1 = abs_vec_to_local_components(off1_abs)
        off2 = abs_vec_to_local_components(off2_abs)

        # --- geometric centroid adjustment ---
        off1 = off1 + add1
        off2 = off2 + add2

        is_varying = not vectors_are_close(off1, off2)
        avg = 0.5 * (off1 + off2)

        return CurveOffsetResult(
            end1=(float(off1[0]), float(off1[1]), float(off1[2])),
            end2=(float(off2[0]), float(off2[1]), float(off2[2])),
            avg=(float(avg[0]), float(avg[1]), float(avg[2])),
            is_varying=bool(is_varying),
        )

    def has_offset_intent(self) -> bool:
        """Whether the beam says where it sits against its nodes: an explicit ``e1``/``e2``, or a
        flush alignment (``justification`` or the GeniE ``aligned_curve_offset`` it was read from).

        A beam that says neither sits as ``Config().geom_beam_no_offset_reference`` says
        (:func:`beam_no_offset_reference`): by default its centroid is on the node line, which is what GeniE
        does and what the Sesam deck has always carried (no GECCEN); under ``"origin"`` its profile origin
        is, and an angle or a T then carries its centroid shift as an eccentricity
        (:meth:`centroid_offset_local`).
        """
        if self.beam.e1 is not None or self.beam.e2 is not None:
            return True
        if self.beam.justification in (Justification.FLUSH_TOP, Justification.FLUSH_BOTTOM, Justification.TOS):
            return True
        if _flush_taper(self.beam) is not None:
            return True
        md = getattr(self.beam, "metadata", None) or {}
        return md.get("aligned_curve_offset_alignment") in ("flush_top", "flush_bottom")

    def has_centroid_on_line(self) -> bool:
        """Whether the beam states no offset and has its centroid on its line for that. Under ``"origin"`` only a
        channel on a curved path does (``geom_beams.profile_on_path``)."""
        if self.has_offset_intent():
            return False
        if beam_no_offset_reference() == "centroid":
            return True
        if self.beam.section.type != BaseTypes.CHANNEL:
            return False
        from ada.api.beams import BeamCurved, BeamRevolve, BeamSweep

        return isinstance(self.beam, (BeamCurved, BeamRevolve, BeamSweep))

    def centroid_offset_local(self, axes=None) -> CurveOffsetResult | None:
        """The offset from each end node to the section **centroid**, in the beam's local frame --
        what a FEM eccentricity (Sesam GECCEN) holds. None when the beam states no offset
        (:meth:`has_offset_intent`) and such a beam has its centroid on the node line (the default
        ``geom_beam_no_offset_reference``). Under ``"origin"`` a beam that states no offset gets the
        centroid's place against its profile origin: zero for an I or a box, the centroid shift for an
        angle, a T or a channel.

        It is :meth:`curve_offset_local` -- ``-e`` plus the centroid's place against the profile
        origin -- taken in the beam's own, unrotated frame (``axes`` defaults to ``(xvec, yvec, up)``)
        so the caller can carry it to global coordinates with the beam's placement. The components are along the
        beam's axes either way.
        """
        if self.has_centroid_on_line():
            return None
        if axes is None and self.beam.section.type != BaseTypes.CHANNEL:
            axes = (self.beam.xvec, self.beam.yvec, self.beam.up)
        # A channel takes its ``e1``/``e2`` in the axes of the world, as its solid and its COG do. In a turned part the
        # other sections take them in the axes of the part here.
        return self.curve_offset_local(axes=axes, strict_centroid=False)

    def curve_offset_global(self) -> tuple[np.ndarray, np.ndarray]:
        """The FEM eccentricity of each end as a global vector: from the end node to the section centroid
        (:meth:`centroid_offset_local`), in the absolute system the mesh nodes are in (the placement applied).
        Zero for a beam that states no offset (:meth:`has_offset_intent`) while ``geom_beam_no_offset_reference``
        is ``"centroid"``; under ``"origin"`` such an angle or T gets its centroid shift. What the mesher puts on
        the beam's elements (Sesam GECCEN) and the Code_Aster writer its offset nodes on."""
        from ada.api.transforms import to_global_vectors

        data = self.centroid_offset_local()
        if data is None:
            return np.zeros(3), np.zeros(3)
        xv, yv, up = _offset_axes(self.beam, (self.beam.xvec, self.beam.yvec, self.beam.up))

        def to_vector(comp) -> np.ndarray:
            return np.asarray(to_global_vectors(self.beam, comp[0] * xv + comp[1] * yv + comp[2] * up), dtype=float)

        return to_vector(data.end1), to_vector(data.end2)

    def _offset_endpoints_abs(self) -> tuple[np.ndarray, np.ndarray]:
        """Absolute, offset-adjusted beam endpoints ``(start, end)`` (see :meth:`_offset_frame_abs`)."""
        start, end, _ = self._offset_frame_abs()
        return start, end

    def _offset_frame_abs(self, *, general: bool = False):
        """Absolute, offset-adjusted beam endpoints and the absolute beam axes: ``(start, end, (x, y, up))``.

        A beam whose absolute placement does not rotate -- no placement, the identity, or a pure
        translation, the common case -- takes a fast path: its axes are its own and its nodes only
        move by the placement's origin, so no reference placement is built and no matrix product
        is taken. It gives the same numbers as the general path (``general=True``), which is kept
        for every rotated placement.
        """
        placement = self.beam.placement
        if placement is None:
            shift = None
        else:
            place_abs = placement.get_absolute_placement(include_rotations=True)
            shift = _pure_translation(place_abs)
            if shift is None or general:
                return self._offset_frame_abs_general(place_abs)

        p1_abs = np.asarray(self.beam.n1.p, dtype=float)
        p2_abs = np.asarray(self.beam.n2.p, dtype=float)
        if shift is not None:
            p1_abs = p1_abs + shift
            p2_abs = p2_abs + shift
        axes = (self.beam.xvec, self.beam.yvec, self.beam.up)
        return (*self._apply_curve_offsets(p1_abs, p2_abs, axes), axes)

    def _apply_curve_offsets(self, p1_abs: np.ndarray, p2_abs: np.ndarray, axes) -> tuple[np.ndarray, np.ndarray]:
        """``p1_abs``/``p2_abs`` shifted by the end1/end2 curve offsets, in the absolute ``axes``."""
        x_abs, y_abs, up_abs = _offset_axes(self.beam, axes)

        # Curve offsets at BOTH ends (local components in beam basis)
        data = self.curve_offset_local(axes=axes)
        ox1, oy1, oz1 = data.end1
        ox2, oy2, oz2 = data.end2

        off1_abs = float(ox1) * x_abs + float(oy1) * y_abs + float(oz1) * up_abs
        off2_abs = float(ox2) * x_abs + float(oy2) * y_abs + float(oz2) * up_abs

        return p1_abs + off1_abs, p2_abs + off2_abs

    def _offset_frame_abs_general(self, place_abs: "Placement" = None):
        """The general path of :meth:`_offset_frame_abs`, for any absolute placement.

        The endpoints are the beam-line nodes transformed to global coords and
        shifted by the end1/end2 curve offsets:

            start = p1_abs + off1_abs
            end   = p2_abs + off2_abs

        get_cog (their midpoint) and get_effective_length (their distance) are
        both derived from these, so sharing this resolves the curve offsets,
        the absolute basis and the endpoint transforms only once per beam. The
        beam's absolute placement is resolved a single time here and threaded
        into the helpers rather than re-walking the ancestry in each.
        """
        from ada import Placement

        ident_place = Placement()
        if place_abs is None and self.beam.placement is not None:
            place_abs = self.beam.placement.get_absolute_placement(include_rotations=True)

        # Endpoints of the *beam line* in absolute/global coordinates
        p1_abs = np.asarray(
            self._point_to_absolute(self.beam.n1.p.copy(), place_abs=place_abs, ident_place=ident_place), dtype=float
        )
        p2_abs = np.asarray(
            self._point_to_absolute(self.beam.n2.p.copy(), place_abs=place_abs, ident_place=ident_place), dtype=float
        )

        # Local beam basis expressed in absolute/global coords (placement rotation applied)
        axes = self._local_axes_in_absolute(place_abs=place_abs, ident_place=ident_place)
        return (*self._apply_curve_offsets(p1_abs, p2_abs, axes), axes)

    def get_cog(self) -> "Point":
        """
        Beam COG in global coordinates: the midpoint of the offset-adjusted
        absolute endpoints. Correctly handles per-end axial/transverse offsets
        and placement rotation/translation (see _offset_endpoints_abs).
        """
        from ada import Point

        start_abs, end_abs = self._offset_endpoints_abs()
        return Point(0.5 * (start_abs + end_abs))

    def get_effective_length(self) -> float:
        """
        Beam length after curve offsets (including axial components).
        """
        start_abs, end_abs = self._offset_endpoints_abs()
        return float(np.linalg.norm(end_abs - start_abs))

    def get_cog_and_length(self) -> tuple["Point", float]:
        """COG (endpoint midpoint) and effective length from a single offset
        solve. Part.calculate_cog needs both per beam; computing them together
        halves the curve-offset / placement / transform work versus calling
        get_cog and get_effective_length separately.
        """
        from ada import Point

        start_abs, end_abs = self._offset_endpoints_abs()
        cog = Point(0.5 * (start_abs + end_abs))
        length = float(np.linalg.norm(end_abs - start_abs))
        return cog, length

    def get_cog_line(self) -> Point:
        """
        Midpoint of the beam line between n1 and n2 ONLY (no eccentricities).
        Returned in absolute/global coordinates (placement applied).
        """
        from ada import Point

        p1 = self.beam.n1.p.copy()
        p2 = self.beam.n2.p.copy()
        mid = 0.5 * (p1 + p2)

        mid_abs = self._point_to_absolute(mid)

        return Point(mid_abs)
