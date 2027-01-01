from operator import attrgetter

import numpy as np

from ada import FEM, Part
from ada.core.utils import Counter
from ada.fem import Elem
from ada.fem.formats import conversion_report
from ada.fem.shapes.definitions import LineShapes

#: The conversion report's stage for this writer.
STAGE = "usfos writer"

#: How far off the straight line between its ends a three-node beam's middle node may lie, as a fraction of its length,
#: for the two beams it is written as to have its geometry.
STRAIGHT_TOL = 1e-6


def shell_str(part: Part):
    pl_str = "'            Elem ID      np1      np2      np3      np4    mater   geom      ec1    ec2    ec3    ec4\n"
    sec_str = """'            Geom ID     Thick"""
    thick = []
    for fs in sorted(part.fem.sections.shells, key=attrgetter("id")):
        t = fs.thickness
        if t is None:
            raise ValueError("Thickness cannot be None")
        if fs not in thick:
            thick.append(fs)
            sec_str += "\n PLTHICK{:>12}{:>10}".format(fs.id, t)

    sec_str += "\n"

    def write_elem(el: Elem):
        if len(el.nodes) > 4:
            raise ValueError(f'Shell id "{el.id}" consist of {len(el.nodes)} nodes')
        else:
            nodes_str = "".join(["{:>9}".format(no.id) for no in el.nodes])
            if len(el.nodes) == 3:
                return f" TRISHELL{el.id:>11}{nodes_str}{'':>9}{el.fem_sec.material.id:>9}{el.fem_sec.id:>7}"
            else:
                return f" QUADSHEL{el.id:>11}{nodes_str}{el.fem_sec.material.id:>9}{el.fem_sec.id:>7}"

    return sec_str + pl_str + "\n".join(list(map(write_elem, sorted(part.fem.elements.shell, key=attrgetter("id")))))


def second_half_ids(fem: FEM) -> dict[int, int]:
    """``{element id: id of its second beam}`` for the three-node beams of ``fem``, which are reported.

    An Usfos beam has two nodes, so a three-node one is written as two: end 1 to the middle node under the element's
    own id, and the middle node to end 2 under a new one, counted up from the highest element id in the order of the
    elements' ids. One beam from end to end would leave the middle node, and whatever else is on it -- another
    element, a mass, a support -- attached to nothing; two hold it, and follow a middle node that is off the straight
    line between the ends. Prismatic beams in a row are as stiff as one."""
    beams = sorted((el for el in fem.elements.lines if el.type == LineShapes.LINE3), key=attrgetter("id"))
    if not beams:
        return {}
    rep = conversion_report.current()
    how = (
        "a three-node beam is written as two two-node beams over its middle node, the first under the element's id and "
        "the second under a new id, above the highest element id"
    )
    points = np.array([[n.p for n in el.nodes] for el in beams], dtype=float)
    a, m, b = points[:, 0], points[:, 1], points[:, 2]
    axis, to_middle = b - a, m - a
    length2 = np.einsum("ij,ij->i", axis, axis)
    along = np.einsum("ij,ij->i", to_middle, axis) / np.where(length2 > 0.0, length2, 1.0)
    off_line = np.linalg.norm(to_middle - along[:, None] * axis, axis=1)
    bent = off_line > STRAIGHT_TOL * np.sqrt(length2)

    out = {el.id: new_id for new_id, el in enumerate(beams, start=fem.elements.max_el_id + 1)}
    # one finding for all of a kind, with ``[id, second id]`` of each: a model can have as many as it has elements
    ids = np.array(list(out))
    for which, kind, more, details in (
        (~bent, rep.note, "", {}),
        (
            bent,
            rep.approximated,
            "; its middle node is off the straight line between its ends, so the curve through its three nodes becomes "
            "two straight lines",
            {"largest_offset_from_line": float(off_line[bent].max(initial=0.0))},
        ),
    ):
        if which.any():
            new_ids = [[el_id, out[el_id]] for el_id in ids[which].tolist()]
            kind(STAGE, "Elem", str(new_ids[0][0]), how + more, count=len(new_ids), **details, second_ids=new_ids)
    return out


def _middle_offset(el: Elem) -> np.ndarray:
    """The offset at a three-node beam's middle node that keeps its axis straight between its offset ends: between
    the end offsets by the node's place along the element, an end without one counting as zero. Their
    mean when the three nodes are one point."""
    v1, v2 = (
        np.zeros(3) if end is None or end.ecc_vector is None else np.asarray(end.ecc_vector, dtype=float)
        for end in (el.eccentricity.end1, el.eccentricity.end2)
    )
    a, m, b = (np.asarray(n.p, dtype=float) for n in el.nodes)
    l1, l2 = float(np.linalg.norm(m - a)), float(np.linalg.norm(b - m))
    length = l1 + l2
    return v1 + (v2 - v1) * (l1 / length if length > 0.0 else 0.5)


def beam_str(fem: FEM, eccen, second_ids: dict[int, int]):
    """
    The BEAM and UNITVEC records; the offsets they refer to are added to ``eccen``. ``second_ids`` is
    :func:`second_half_ids`.

    # USFOS Strings

    # Beam String
    '            Elem ID     np1      np2   material   geom    lcoor    ecc1    ecc2
    BEAM            1127     1343     1344        1        1       1

    # Unit Vector String
    '            Loc-Coo           dx             dy             dz
    UNITVEC    60000001        0.00000        0.00000        1.00000

    """
    locvecs = []
    no_length = []
    eccen_counter = Counter(1)
    loc_str = "'\n'            Loc-Coo           dx             dy             dz\n"
    bm_str = "'\n'            Elem ID     np1      np2   material   geom    lcoor    ecc1    ecc2\n"

    def write_elem(el: Elem) -> str:
        nonlocal locvecs
        n1 = el.nodes[0]
        n2 = el.nodes[-1]
        fem_sec = el.fem_sec
        if fem_sec is None:
            raise ValueError(f"Element {el.id} is missing a fem section")
        mat = fem_sec.material
        xvec = fem_sec.local_z
        xvec_str = f"{xvec[0]:>13.5f}{xvec[1]:>15.5f}{xvec[2]:>15.5f}"

        if xvec_str in locvecs:
            locid = locvecs.index(xvec_str)
        else:
            locvecs.append(xvec_str)
            locid = locvecs.index(xvec_str)

        if el.eccentricity is not None:
            ecc1_str = " 0"
            ecc_mid_str = " 0"
            ecc2_str = " 0"
            if el.eccentricity.end1 is not None:
                ecc1 = next(eccen_counter)
                eccen.append((ecc1, el.eccentricity.end1.ecc_vector))
                ecc1_str = f" {ecc1}"
            if el.id in second_ids and np.any(middle := _middle_offset(el)):
                ecc_mid = next(eccen_counter)
                eccen.append((ecc_mid, middle))
                ecc_mid_str = f" {ecc_mid}"
            if el.eccentricity.end2 is not None:
                ecc2 = next(eccen_counter)
                eccen.append((ecc2, el.eccentricity.end2.ecc_vector))
                ecc2_str = f" {ecc2}"
        else:
            ecc1_str = ""
            ecc_mid_str = ""
            ecc2_str = ""

        def beam(el_id, a, b, ecc_str) -> str:
            if a.p.tolist() == b.p.tolist():
                no_length.append(el_id)
            return f" BEAM{el_id:>15}{a.id:>8}{b.id:>9}{mat.id:>11}{el.fem_sec.id:>7}{locid + 1:>9}{ecc_str}"

        if el.id not in second_ids:
            return beam(el.id, n1, n2, ecc1_str + ecc2_str)
        middle_node = el.nodes[1]
        return (
            beam(el.id, n1, middle_node, ecc1_str + ecc_mid_str)
            + "\n"
            + beam(second_ids[el.id], middle_node, n2, ecc_mid_str + ecc2_str)
        )

    bm_str += "\n".join(list(map(write_elem, fem.elements.lines)))
    if no_length:
        why = "a beam between two nodes at one point is written as it is; it has no length but what its offsets give it"
        conversion_report.current().note(
            STAGE, "BEAM", str(no_length[0]), why, count=len(no_length), beam_ids=no_length
        )

    for i, loc in enumerate(locvecs):
        loc_str += " UNITVEC{:>13}{:<10}\n".format(i + 1, loc)

    return bm_str + "\n" + loc_str
