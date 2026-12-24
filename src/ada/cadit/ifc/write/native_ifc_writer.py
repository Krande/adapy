"""Native IFC writer: emit via adacpp's C++ ifc_emit (no ifcopenshell/OCC).

Writes the backend-neutral export plan (``ada.cadit.ifc.plan``) -- the same walk of the model, the
same class / GlobalId / property-set / material / opening decisions the ifcopenshell writer makes --
as adacpp records: each product's NGEOM blob + out-of-band record (colour, world transforms,
spatial path, and the product / member description the installed adacpp reads). The native
emitter decodes the blob and writes the analytic IFC solid (IfcExtrudedAreaSolid /
IfcSweptDiskSolid / IfcBooleanResult / IfcAdvancedBrep / ...) + IfcStyledItem + the spatial tree.

Blob source per shape: a lazy ``ShapeProxy`` hands over its stored blob as-is (zero re-encode); any
other physical object is serialized from its parametric ``solid_geom()`` through the NGEOM encoder.
An object with neither (a raw-OCC import), or a solid or face the emitter leaves out, fails the
write with :class:`~ada.cadit.ngeom.export.NativeExportUnsupported` naming what it could not write,
and nothing is left at the destination: a partial IFC is never written. (An object the export plan
itself cannot describe is left out by both IFC writers alike, and logged.)

What the record carries depends on the installed adacpp (``ada.cadit.ifc.native_caps``):

- ``ifc_member_records_version() >= 1``: a straight beam and a flat plate are written as the
  MEMBER the ifcopenshell writer writes (IfcBeam / IfcPlate with axis, profile, half-space cuts,
  openings with the booleans' own GlobalIds, material and property sets; ``native_member_records``).
- ``ifc_writer_records_version() >= 1``: every product carries its plan description (class,
  predefined type, own GlobalId, material, property sets, openings) and the file its project,
  spatial structure, groups and systems (``model=``). Until then the emitter derives products'
  GlobalIds from their order and writes the Part tree as nested spatial zones.

Emits through ``stream_ngeom_to_ifc`` (records pulled lazily, bounded memory) when the adacpp build
has it, else the older parallel-list ``blobs_to_ifc``.
"""

from __future__ import annotations

import pathlib

from ada.config import logger


def native_ifc_writer_available() -> bool:
    """True if adacpp's native NGEOM-blobs->IFC emitter is importable."""
    try:
        import adacpp  # noqa: F401

        return hasattr(adacpp.cad, "blobs_to_ifc") or hasattr(adacpp.cad, "stream_ngeom_to_ifc")
    except Exception:
        return False


def native_ifc_member_records() -> int:
    """The member-description version the installed adacpp writer reads (``native_caps``)."""
    from ada.cadit.ifc.native_caps import member_records_version

    return member_records_version()


def _legacy_paths(plan) -> dict[str, list[tuple[int, str]]]:
    """Each container's instance path for the legacy record form: one ``(id, name)`` level per
    plan level below the site, outermost first. The emitter writes them as nested spatial zones."""
    by_guid = {lv.guid: lv for lv in plan.levels}
    site = plan.levels[0].guid if plan.levels else None
    ids: dict[str, int] = {}
    out: dict[str, list[tuple[int, str]]] = {}

    def path(guid):
        if guid in out:
            return out[guid]
        lv = by_guid.get(guid)
        if lv is None or guid == site:
            return []
        p = [*path(lv.parent), (ids.setdefault(guid, len(ids) + 1), lv.name)]
        out[guid] = p
        return p

    for lv in plan.levels:
        path(lv.guid)
    return out


def product_record(product, blob_placed: bool = True) -> dict:
    """A plan product as adacpp's generic product description (``ifc_writer_records_version``)."""
    from ada.cadit.ifc.write.native_member_records import opening_records

    rec = product.as_record()
    if product.material is not None:
        rec["material"] = dict(product.material)
    if product.color is not None:
        rec["color"] = list(product.color)
    openings = opening_records(product)
    if openings:
        rec["openings"] = openings
    if product.axis:
        rec["axis"] = [tuple(p) for p in product.axis]
    if not blob_placed:
        rec.pop("placement", None)  # the record's single transform places the blob
    return rec


def plan_model_record(plan) -> dict:
    """The plan's project, spatial structure, groups and relations as adacpp's ``model=`` dict."""
    spatial = []
    for lv in plan.levels:
        rec = lv.as_record()
        if lv.parent is None or lv is plan.levels[0]:
            rec.pop("parent", None)
        if lv.ports:
            rec["ports"] = [p.as_record() for p in lv.ports]
        spatial.append(rec)
    groups = []
    for g in plan.groups:
        rec = g.as_record()
        rec["members"] = list(g.members)
        if g.services:
            rec["services"] = list(g.services)
        groups.append(rec)
    return {
        "project": plan.project.as_record(),
        "spatial": spatial,
        "groups": groups,
        "relations": [dict(r) for r in plan.relations],
    }


def beam_material_profile(obj) -> dict:
    """``{"material_profile": ...}`` for a beam typed by its section, where the installed adacpp
    reads it (writer records >= 2: IfcMaterialProfileSetUsage, as the ifcopenshell writer
    associates a beam's material); else ``{}``."""
    from ada import Beam
    from ada.cadit.ifc.native_caps import writer_records_version
    from ada.cadit.ifc.plan.model import material_profile_record

    if not isinstance(obj, Beam) or writer_records_version() < 2:
        return {}
    return {"material_profile": material_profile_record(obj)}


def _exact_sweep(geom) -> dict | None:
    """The ``sweep`` body record of a plain fixed-reference sweep with no booleans (written as an
    IfcFixedReferenceSweptAreaSolid instead of the blob's sampled stations), else None."""
    from ada.cadit.ifc.write.native_member_records import sweep_record
    from ada.geom import solids as geo_so

    if not isinstance(geom.geometry, geo_so.FixedReferenceSweptAreaSolid) or geom.bool_operations:
        return None
    try:
        return sweep_record(geom.geometry)
    except Exception as exc:  # noqa: BLE001 - not expressible: the blob is written instead
        logger.debug(f"native IFC writer: sweep {geom.id} written from its blob ({exc})")
        return None


def schema_info(schema: str = "IFC4X3_ADD2"):
    """The schema answers the plan's entity choices need (``plan.classes.IfcSchemaInfo``), for a
    file written natively in ``schema``: from ifcopenshell's schema tables where it is installed
    (a lookup, no file), else taken as stated (adacpp validates what it writes)."""
    from ada.cadit.ifc.plan.classes import PassThroughSchemaInfo

    try:
        import ifcopenshell.ifcopenshell_wrapper  # noqa: F401

        from ada.cadit.ifc.write.entity_choice import IfcOpenShellSchemaInfo

        return IfcOpenShellSchemaInfo.for_schema(schema)
    except Exception:  # noqa: BLE001 - no ifcopenshell (the browser): pass requests through
        return PassThroughSchemaInfo(schema)


def _shape_records(assembly, plan=None, schema: str = "IFC4X3_ADD2"):
    """(name, blob, rgba|None, transforms|None, paths|None[, description]) per emittable product
    + the products this writer could not encode (``"<name> (<type>): <why>"``), from the export plan."""
    import numpy as np

    from ada import Beam, PipeSegElbow, PipeSegStraight, Plate, PlateCurved
    from ada.api.fasteners import Weld
    from ada.api.shapes import ShapeProxy
    from ada.cadit.ifc.native_caps import member_records_version, writer_records_version
    from ada.cadit.ifc.plan.model import (
        build_export_plan,
        csg_items,
        mesh_items,
        plate_brep_shell,
    )
    from ada.cadit.ifc.write.native_member_records import (
        member_record,
        pipe_body_record,
    )
    from ada.cadit.ngeom.serialize import _Encoder, _Unsupported
    from ada.geom import Geometry

    if plan is None:
        from ada.cadit.ifc.plan.model import prepare_model_for_export

        prepare_model_for_export(assembly)
        plan = build_export_plan(assembly, schema_info(schema))
    with_members = member_records_version() >= 1
    with_products = writer_records_version() >= 1
    with_profiles = writer_records_version() >= 2
    with_csg = writer_records_version() >= 3
    paths_by_level = _legacy_paths(plan)
    records: list[tuple] = []
    skipped: list[str] = []

    def legacy_path(product) -> list | None:
        levels = paths_by_level.get(product.parent) or []
        return [levels + [(0, product.name)]] if levels else None

    for prod in plan.products:
        obj = prod.source
        name = prod.name
        if isinstance(obj, Weld):
            if not with_products:
                continue  # the legacy record form has no weld (IfcFastener) to write it as
            try:
                geom = obj.geometry.solid_geom()
                enc = _Encoder()
                blob = enc.finish([(enc.root(geom), name)])
            except Exception as ex:  # noqa: BLE001
                skipped.append(f"{name} (Weld): not serializable: {ex}")
                continue
            records.append((name, bytes(blob), None, None, None, product_record(prod)))
            continue
        member = (
            member_record(obj, prod, tapered=with_products, parametric=with_profiles)
            if with_members and not isinstance(obj, ShapeProxy)
            else None
        )
        if member is not None:
            if with_products:  # the member keys ride on the product description
                rec = {**product_record(prod), **member, **beam_material_profile(obj)}
                if "material_profile" in rec and type(obj) is Beam:
                    # One profile def per section, shared by its members, as the ifcopenshell
                    # writer's get_profile_def(section) (writer records level 2).
                    rec["profile"] = {**rec["profile"], "key": obj.section.guid}
                records.append((name, b"", member.get("color"), None, None, rec))
            else:
                records.append((name, b"", member.get("color"), None, legacy_path(prod), member))
            continue
        if isinstance(obj, ShapeProxy) and obj.ngeom_blob() is not None:
            rec = obj._shape_store.record(obj._store_index)
            col = rec.color if rec.color is not None else obj.color
            rgba = [float(c) for c in col][:4] if col is not None else None
            # ShapeRecord transforms are 4x4 (column-major-decoded); flatten back to 16-float
            # column-major for the wire.
            mats = rec.transforms or None
            tfs = [list(np.asarray(m, dtype="float32").flatten(order="F")) for m in mats] if mats else None
            ip = rec.instance_paths or None
            paths = [[(int(r), str(nm)) for (r, nm) in lvl] for lvl in ip] if ip else None
            row = (name, bytes(obj.ngeom_blob()), rgba, tfs, paths)
            if with_products and (tfs is None or len(tfs) <= 1):
                # A single stored transform places the blob; without one the plan's placement does.
                row = (name, row[1], rgba, tfs, None, product_record(prod, blob_placed=tfs is None))
            elif with_csg and tfs:
                # One shape placed several times: the first placement is the product, every other
                # one a mapped item of its body on a product of its own.
                from ada.core.guid import create_guid

                row = (name, row[1], rgba, tfs[:1], None, product_record(prod, blob_placed=False))
                records.append(row)
                for k, tf in enumerate(tfs[1:], start=1):
                    inst = {
                        **product_record(prod),
                        "guid": create_guid(f"{prod.guid}:instance:{k}"),
                        "placement": [float(v) for v in np.eye(4).flatten(order="F")],
                        "mapped_items": [{"source": prod.guid, "transform": [float(v) for v in tf]}],
                    }
                    inst.pop("openings", None)
                    records.append((f"{name}_{k}", b"", rgba, None, None, inst))
                continue
            records.append(row)
            continue
        # Non-proxy (or a proxy without a stored blob): serialize the parametric solid_geom().
        try:
            if with_csg and not prod.openings:
                items = csg_items(obj)
                if items is not None:
                    records.append((name, b"", prod.color, None, None, {**product_record(prod), "items": items}))
                    continue
            if with_products and isinstance(obj, (PipeSegStraight, PipeSegElbow)):
                try:
                    body = pipe_body_record(obj, parametric=with_profiles)
                except Exception as exc:  # noqa: BLE001 - not expressible: the blob is written instead
                    logger.debug(f"native IFC writer: pipe segment {name} written from its blob ({exc})")
                    body = None
                if body is not None:
                    records.append((name, b"", prod.color, None, None, {**product_record(prod), **body}))
                    continue
            if with_csg and type(obj) is Plate and not obj.booleans:
                shell = plate_brep_shell(obj)
                if shell is not None:  # a spline-edged plate: its analytic B-rep, as IfcAdvancedBrep
                    from ada.geom.solids import AdvancedBrep

                    enc = _Encoder()
                    blob = enc.finish([(enc.root(Geometry(obj.guid, AdvancedBrep(shell), obj.color)), name)])
                    tfs = [list(np.asarray(prod.placement, dtype="float32"))]
                    rec = product_record(prod, blob_placed=False)
                    records.append((name, bytes(blob), prod.color, tfs, None, rec))
                    continue
            geom = obj.solid_geom()
            if with_csg and not geom.bool_operations:
                items = mesh_items(geom.geometry)
                if items is not None:
                    records.append((name, b"", prod.color, None, None, {**product_record(prod), "items": items}))
                    continue
            if with_products:
                sweep = _exact_sweep(geom)
                if sweep is not None:
                    rec = {**product_record(prod), "sweep": sweep, **beam_material_profile(obj)}
                    records.append((name, b"", prod.color, None, None, rec))
                    continue
            rec = product_record(prod, blob_placed=False) if with_products else None
            if rec is not None and rec.get("openings") and isinstance(obj, (Plate, PlateCurved)):
                # The openings state these cuts already: the body keeps the half-space cuts alone.
                half_spaces = [cut.operation(obj) for cut in prod.cuts]
                geom = Geometry(geom.id, geom.geometry, geom.color, bool_operations=half_spaces)
            enc = _Encoder()
            idx = enc.root(geom)
            blob = enc.finish([(idx, name)])
        except _Unsupported as ex:
            skipped.append(f"{name} ({type(obj).__name__}): unsupported by the NGEOM encoder: {ex}")
            continue
        except Exception as ex:
            skipped.append(f"{name} ({type(obj).__name__}): not serializable: {ex}")
            continue
        # solid_geom() is local to the object: its world placement rides as the (single) transform
        # (none for the identity).
        placed = not np.allclose(np.asarray(prod.placement), np.eye(4).flatten(order="F"))
        tfs = [list(np.asarray(prod.placement, dtype="float32"))] if placed or with_products else None
        if with_products:
            records.append((name, bytes(blob), prod.color, tfs, None, rec))
        else:
            records.append((name, bytes(blob), prod.color, tfs, legacy_path(prod)))
    if with_products:
        for port in plan.site_ports:  # a product with no body and no container
            records.append((port.name, b"", None, None, None, port.as_record()))
    if with_csg:
        # Part instances: mapped items of their source's body (the sources precede in the stream).
        written = {r[5].get("guid") for r in records if len(r) > 5 and r[5]}
        for proxy, mapped in plan.instances:
            items = [{"source": src, "transform": tf} for src, tf in mapped if src in written]
            if items:
                records.append((proxy.name, b"", None, None, None, {**proxy.as_record(), "mapped_items": items}))
    return records, skipped, plan


#: How many of the objects it could not write a refusal names (the count is always complete).
_NAMED_SKIPS = 10


def native_write_ifc(
    assembly, out_path: str | pathlib.Path, schema: str = "IFC4X3_ADD2", *, tolerant: bool = False
) -> dict:
    """Write ``assembly`` to an IFC file natively. Returns the losslessness audit dict
    (solids_in/out, faces_in/out/dropped, drop_reasons).

    Every product is written or nothing is: one this writer cannot encode, one the export plan
    cannot describe, or a solid or face the emitter leaves out, raises
    :class:`~ada.cadit.ngeom.export.NativeExportUnsupported` and leaves no file at ``out_path`` (an
    existing one is kept); the ifcopenshell writer writes such a model. It also raises when no shape
    yields an NGEOM blob and the installed adacpp cannot write a model without products (writer
    records < 1).

    ``tolerant=True`` writes the model without the products the export plan could not describe
    instead of refusing it, and lists them in the audit dict's ``plan_skipped``
    (``[{"name", "reason"}]``)."""
    import adacpp

    from ada.base.units import Units
    from ada.cadit.ifc.native_caps import writer_records_version
    from ada.cadit.ngeom.export import NativeExportUnsupported, whole_or_nothing

    records, skipped, plan = _shape_records(assembly, schema=schema)
    if skipped:
        more = f" (+{len(skipped) - _NAMED_SKIPS} more)" if len(skipped) > _NAMED_SKIPS else ""
        raise NativeExportUnsupported(
            f"native IFC writer: {len(skipped)} object(s) have no NGEOM-serializable geometry: "
            + "; ".join(skipped[:_NAMED_SKIPS])
            + more
        )
    if not records and writer_records_version() < 1:
        raise NativeExportUnsupported("native IFC writer: no shape yields an NGEOM blob (stored or via solid_geom())")
    if plan.skipped:
        named = "; ".join(f"{n}: {why}" for n, why in plan.skipped[:_NAMED_SKIPS])
        more = f" (+{len(plan.skipped) - _NAMED_SKIPS} more)" if len(plan.skipped) > _NAMED_SKIPS else ""
        if not tolerant:
            raise NativeExportUnsupported(
                f"native IFC writer: the export plan cannot describe {len(plan.skipped)} object(s): {named}{more}"
            )
        logger.warning(
            "native IFC writer: %d object(s) the export plan cannot describe are left out: %s%s",
            len(plan.skipped),
            named,
            more,
        )

    unit_scale = 0.001 if assembly.units == Units.MM else 1.0
    with whole_or_nothing(pathlib.Path(out_path)) as tmp:
        if hasattr(adacpp.cad, "stream_ngeom_to_ifc"):
            kwargs = {}
            if writer_records_version() >= 1:
                from ada.cadit.ifc.plan.model import (
                    file_header_record,
                    owner_history_record,
                )

                model = plan_model_record(plan)
                model["file"] = file_header_record(assembly, out_path)
                owner = owner_history_record(getattr(assembly, "user", None))
                if owner is not None:
                    model["owner_history"] = owner
                kwargs["model"] = model
            stats = adacpp.cad.stream_ngeom_to_ifc(records, str(tmp), schema=schema, unit_scale=unit_scale, **kwargs)
        else:
            # Older adacpp: the parallel-list form (colour sentinel alpha=-1 for "no colour").
            blobs = [r[1] for r in records]
            colors = [r[2] if r[2] is not None else [0.0, 0.0, 0.0, -1.0] for r in records]
            transforms = [r[3] or [] for r in records]
            paths = [r[4] or [] for r in records]
            stats = adacpp.cad.blobs_to_ifc(blobs, colors, transforms, paths, str(tmp), schema, unit_scale)
        stats = dict(stats or {})
        for key, what in (("solids_skipped", "solid(s)"), ("faces_dropped", "face(s)")):
            if stats.get(key):
                raise NativeExportUnsupported(
                    f"native IFC writer: the emitter left out {stats[key]} {what}: {stats.get('drop_reasons')}"
                )
    if plan.skipped:
        stats["plan_skipped"] = [{"name": n, "reason": why} for n, why in plan.skipped]
    return stats
