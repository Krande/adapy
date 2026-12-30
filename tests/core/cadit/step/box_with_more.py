"""A STEP file of one box with more beside it, made for the tests of what a conversion leaves out."""

import ada

#: A square in a plane, as a face (#9017) and as a line (#9018), beside the box.
SQUARE = """\
#9001=CARTESIAN_POINT('',(5.,0.,0.));
#9002=DIRECTION('',(0.,0.,1.));
#9003=DIRECTION('',(1.,0.,0.));
#9004=AXIS2_PLACEMENT_3D('',#9001,#9002,#9003);
#9005=PLANE('',#9004);
#9012=CARTESIAN_POINT('',(6.,0.,0.));
#9013=CARTESIAN_POINT('',(6.,1.,0.));
#9014=CARTESIAN_POINT('',(5.,1.,0.));
#9015=POLY_LOOP('',(#9001,#9012,#9013,#9014));
#9016=FACE_OUTER_BOUND('',#9015,.T.);
#9017=FACE_SURFACE('',(#9016),#9005,.T.);
#9018=POLYLINE('',(#9001,#9012,#9013,#9014,#9001));
"""
EXTRUDED = "#9100=EXTRUDED_FACE_SOLID('',#9017,#9002,2.);\n"
CURVES = "#9100=GEOMETRIC_CURVE_SET('',(#9018));\n"


def reads_every_solid() -> bool:
    """Whether the adacpp build writes the primitives (as a CSG_SOLID) and the swept faces of a STEP file too, and
    counts what it does not read. 0.63.1 passes over those."""
    import adacpp

    return "not_exact" in (adacpp.cad.stream_step_to_step.__doc__ or "")


def box_faces(open_: bool):
    from ada.geom.surfaces import OpenShell
    from ada.geom.sweep_brep import extrusion_to_shell

    box = ada.PrimExtrude("box", [(0, 0), (1, 0), (1, 2), (0, 2)], 3.0).solid_geom().geometry
    shell = extrusion_to_shell(box).outer
    return OpenShell(cfs_faces=shell.cfs_faces[:-1]) if open_ else shell


def box_file(path, more: str = "", *, open_: bool = False, items: str = ""):
    """A STEP file of one box, 1 x 2 x 3, with the statements ``more``; as a surface without a lid if ``open_``.
    ``items``, as ``#1,#2``, are put beside the box in its shape representation, where a CAD kernel looks for them."""
    from ada.cadit.step.write.ap242_stream import Ap242StreamWriter

    with open(path, "w") as fh, Ap242StreamWriter(fh) as writer:
        assert writer.add_solid_instances(box_faces(open_), name="box", instances=[(None, None)]) == 1
    head, end, tail = path.read_text().rpartition("ENDSEC;")
    if items:
        head, representation, rest = head.partition("=ADVANCED_BREP_SHAPE_REPRESENTATION(")
        head += representation + rest.replace(",(", f",({items},", 1)
    path.write_text(head + (SQUARE + more if more else "") + end + tail)
    return path


def findings_of(report):
    return {(f.kind, f.keyword): f.count for f in report.findings}
