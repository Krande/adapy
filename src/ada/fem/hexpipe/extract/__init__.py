"""Plate extraction: a solid B-rep -> the thin planar plates (:class:`~ada.fem.hexpipe.models.PlateSpec`)
that fill it.

The reverse of the input reconstruction (:mod:`ada.fem.hexpipe.input`: PlateSpecs -> built bodies ->
snaps / projections / kink trim -> one-part fuse). Typical use is a round trip through an external
CAD editor: the one-part solid goes out as STEP, comes back edited, and ``extract_plates`` turns it into
PlateSpecs again -- with ``guide=`` the original PlateSpecs so unchanged plates keep their identity.

:mod:`.body` is the other half of that: it reads ONE body that is still a separate solid, and gives a plate's
description only when it builds the same body again (:func:`~ada.fem.hexpipe.input.step_model.read_model` uses it).

Entry point: :func:`extract_plates` -> :class:`ExtractionResult` (plates with provenance, remainder
solids, fill ratio, excess volume, warnings). All geometry goes through the :mod:`ada.cad`
CadBackend (via :class:`~ada.fem.hexpipe.geom.facade.Kernel`); 2D work is shapely on a fixed grid.
Units are metres, as in the rest of hexpipe (the default tolerances assume it).

Algorithm
---------
1. **Face catalogue** (:mod:`.faces`). Every planar face: outward normal (``face_infos`` gives the
   surface normal; the sign comes from an inside probe on both sides of a point of the face),
   level along a canonical direction axis, boundary loops as a 2D polygon in that direction's frame,
   and its circular edges. Normals within ``angle_tol`` share one direction frame.
2. **Face pairing** (:mod:`.pairing`). Per direction, faces on one plane with one outward side merge
   into a *sheet*. A bottom sheet (outward against the axis) at ``lo`` and a top sheet at ``hi > lo``
   whose projections overlap bound a plate. Pairs are taken **nearest first** (smallest gap, then
   largest overlap); a region taken is removed from both sheets, so a face pairs with the nearest
   opposing face. A region is a plate only if its area >= ``min_plate_area``, its width (2 x the
   largest inscribed circle) >= ``min_aspect`` x gap -- a narrower region is a plate seen edge-on,
   e.g. a side face facing the far side of a junction -- and the solid holds material at its
   mid-level (no air gaps). The gap snaps to the nearest of ``thicknesses`` within ``thickness_tol``
   (the plate keeps its mid-plane). Coplanar regions of one range form a *slab*; each connected
   component of a slab is one plate.
3. **Stacked plates** (:func:`.pairing.split_stacked`). A thicker region sharing one face level
   with a thinner slab and bordered by it (>= 75 % of its boundary) is read as the thinner plate
   running through plus a doubler on top (the forward layer split). An insert plate set into a
   thinner one is geometrically the same; ``stacked="merge"`` or guided mode keeps it whole.
4. **Junctions** (:mod:`.junctions`). The slabs are built with the forward builder and fused with the
   input (``fragment``); the input pieces no plate covers are leftovers. A slab *claims* the part of
   a leftover that runs through its whole thickness next to one of its plates (sections just inside
   both faces and at mid-level, then checked exactly: the prism ``claim x [lo, hi]`` must lie in the
   leftover). Per leftover the best claim wins, by these rules in order:

   a. guided: the claim lies in the footprint of the original plate of that slab;
   b. **continuity** -- the share of the claim's boundary along the slab's own outline. The through
      plate surrounds the block (a hole or notch: share ~1), the abutting plate touches it on one
      side (~1/2): the through plate wins, as in the forward pipeline where the abutting plate is
      trimmed at the through plate's face. Shares within ``score_tie`` tie;
   c. the **thicker** plate (the forward overlap rule);
   d. the **larger** slab (outline area) -- e.g. an L-corner of equal plates goes to the longer one;
   e. slab order (deterministic).

   Rounds repeat until nothing is claimed.
5. **Residual pairing**. The leftovers' own faces (cut faces included) are paired once more with the
   same rules, then the junctions are resolved again. What still stays is the **remainder**
   (BREP text in :attr:`ExtractionResult.remainder`, with its volume and a warning) -- never dropped.
   Leftovers below ``min_plate_area x sliver`` m3 are counted as ``sliver_volume``.
6. **Fill check**. The final PlateSpecs are rebuilt by the forward pipeline (``rebuild_mode="build"``:
   the forward plate builder + ``single_part`` fuse; ``"reconstruct"``: the full input
   reconstruction) and fused with the input: ``fill_ratio = vol(rebuilt ∩ input) / vol(input)``,
   ``excess_volume = vol(rebuilt − input)``.

Outlines carry exact arcs: runs of 3+ outline points on one of the faces' circular edges become
centre-marker arcs (``(cx, cy, -r)`` corners, <= 90 deg each) and collinear points are dropped.

Guided mode (:mod:`.guide`)
---------------------------
``guide=`` the original PlateSpecs. A plate matches an original with a parallel normal, mid-planes
within half the larger thickness + ``guide_offset_tol`` and outline overlap >= ``guide_min_overlap``;
assignment is one-to-one, preferring the same thickness, then the larger overlap. A component that
covers several originals (coplanar butt-welded plates of one thickness show no seam) is split along
their footprints first, and junction claims inside an original's footprint win. Matched plates keep
name, frame (origin, xdir, normal sign), metadata and the exact original thickness when within
``thickness_tol``; ``status`` is ``kept`` or ``changed`` with ``changes`` among ``thickness`` /
``offset`` / ``outline``. Unmatched plates are ``new``, a second plate of one original is a ``split``,
originals no plate matched are listed in ``removed``. Cutters of the originals are not carried (their
effect is in the outline or the remainder).

Tolerances (defaults, metres)
-----------------------------
``angle_tol`` 1e-4 rad (direction clusters), ``plane_tol`` 1e-5 (one plane), ``thickness_tol`` 5e-4
(snap), ``min_thickness`` 2e-3 (thinner pairs are skins, e.g. left by a snap), ``min_plate_area``
1e-4 m2, ``min_aspect`` 2, ``sliver`` 1e-5 (2D slivers narrower than 2 x sliver dropped; adjacency
uses 10 x sliver), ``score_tie`` 0.1, ``grid`` 1e-9 (shapely precision).

Limits (this phase)
-------------------
* Planar plates only. Curved faces are counted and warned about; a curved shell (rolled plate, pipe)
  ends in the remainder. Curved shells plug in at the face catalogue (cylinder/cone faces with a
  coaxial partner at radius ``r +/- t``) and pairing (a pair = offset surfaces), with a curved
  PlateSpec counterpart.
* Non-prismatic volume is remainder: tapers (a 1:4 thinning becomes two plates + the wedge),
  oblique junction wedges (a 45-deg brace or a 20-deg kink leave 0.1-0.3 % wedges), weld fillets.
  Could become cutters / bevelled ends of the adjacent plate.
* Geometric ambiguities a fused solid cannot resolve: L-corner ownership of equal plates, cruciform
  of equal plates, doubler vs insert plate, butt-welded coplanar plates of one thickness -- the rules
  above pick one; guided mode resolves them from the originals.
* Plate outlines are polygons with arcs (no free-form edges); arcs are refit only from circular
  edges of planar faces of the same direction.
"""

from .api import (
    ExtractedPlate,
    ExtractionResult,
    PlateSource,
    PlateStatus,
    RebuildMode,
    StackedMode,
    extract_plates,
    fuse_solids,
    plate_area,
    plate_slab,
    rebuild,
)
from .pairing import STANDARD_THICKNESSES

__all__ = [
    "STANDARD_THICKNESSES",
    "ExtractedPlate",
    "ExtractionResult",
    "PlateSource",
    "PlateStatus",
    "RebuildMode",
    "StackedMode",
    "extract_plates",
    "fuse_solids",
    "plate_area",
    "plate_slab",
    "rebuild",
]
