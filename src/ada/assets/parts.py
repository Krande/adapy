"""One GLB for several nodes of one published subject (``POST /assets/build`` with ``nodes``).

A saved group's bodies usually all come out of ONE published model. Loaded node by node, fifty of
them are fifty builds, fifty downloads and fifty models in the scene. Here core builds (or reuses)
each node's GLB exactly as a request for that node alone would -- same key, same summary, so the
two share their cache -- and merges them into one model, stored under a key of its own.

No provider knows about this: :class:`PartsBuilder` wraps whichever builder serves the claim's
capability and calls it once per node that is not built yet, or per node when the build is forced.

THE MERGED TREE. A node's GLB carries the levels above it (site, framework, ...) as well as the
node. Those levels are shared: each appears once, by name and position. From a part's own row down
nothing is shared, so two parts with equal names stay two rows. ``parts`` in the summary says which
row each node is (``row``) and, for every element drawn, its id in the merged model and in the
node's own GLB (``ids``) -- what a clash run over the node's GLB, or a pick in the merged one, is
translated by.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import struct
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from ada.assets.build import (
    BuildError,
    BuildProvenance,
    BuildSummary,
    NothingToBuild,
    parse_build_summary,
    patch_glb_provenance,
)
from ada.assets.builders import (
    BuildRequest,
    empty_build_summary,
    finish_build_summary,
    invoke_builder,
)
from ada.config import logger

__all__ = ["MAX_PARTS", "PartsBuilder", "merge_part_glbs", "parts_fingerprint", "parts_node"]

#: Most nodes one request may name.
MAX_PARTS = 5000

#: In every merged build's fingerprint: raise it when the merged document changes shape.
_MERGE_VERSION = 2

#: What a part may hold at its top level. Anything else (textures, skins, a document extension)
#: indexes or describes things this merge does not carry over, and is refused rather than dropped.
_MERGEABLE = {
    "asset",
    "scene",
    "scenes",
    "nodes",
    "meshes",
    "accessors",
    "bufferViews",
    "buffers",
    "materials",
    "extensionsUsed",
    "extensionsRequired",
}
_DRAW, _FACES = "draw_ranges_", "face_ranges_"


def parts_node(nodes: Sequence[str]) -> str:
    """The node segment a build of exactly these nodes is stored under."""
    blob = "\n".join(sorted(set(nodes))).encode("utf-8")
    return f"group-{hashlib.sha256(blob).hexdigest()[:16]}"


def parts_fingerprint(parts: Sequence[tuple[str, str]]) -> str:
    """The fingerprint of a merge of ``(node, that node's own build fingerprint)``."""
    blob = json.dumps([_MERGE_VERSION, sorted(parts)], separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def _read_plain(data: bytes) -> tuple[dict, bytes]:
    """A GLB's JSON and binary chunk, unpacked when it is meshopt-packed."""
    doc, binary = _chunks(data)
    if "EXT_meshopt_compression" not in (doc.get("extensionsUsed") or []):
        return doc, binary
    from ada.visit.gltf.meshopt import meshopt_decompress_glb

    with tempfile.TemporaryDirectory(prefix="ada-parts-") as tmp:
        packed, plain = Path(tmp) / "packed.glb", Path(tmp) / "plain.glb"
        packed.write_bytes(data)
        meshopt_decompress_glb(packed, plain)
        return _chunks(plain.read_bytes())


def _chunks(data: bytes) -> tuple[dict, bytes]:
    if len(data) < 20 or data[:4] != b"glTF":
        raise BuildError("a part of the group is not a GLB")
    doc, binary, at = None, b"", 12
    while at + 8 <= len(data):
        length, kind = struct.unpack_from("<I4s", data, at)
        chunk = data[at + 8 : at + 8 + length]
        if kind == b"JSON":
            doc = json.loads(chunk.decode("utf-8"))
        elif kind == b"BIN\0":
            binary = chunk
        at += 8 + length
    if doc is None:
        raise BuildError("a part of the group is a GLB without a JSON chunk")
    return doc, binary


def _says_nothing(extensions: Any) -> bool:
    """Whether a document's extensions are only adapy's own block with no objects in it, as every
    adapy-written GLB carries: left out of the merge without losing anything."""
    blocks = extensions or {}
    return set(blocks) <= {"ADA_EXT_data"} and not any(
        block.get("simulation_objects") or block.get("design_objects") for block in blocks.values()
    )


def _write_glb(doc: dict, binary: bytes) -> bytes:
    body = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    body += b" " * (-len(body) % 4)
    binary += b"\0" * (-len(binary) % 4)
    total = 12 + 8 + len(body) + 8 + len(binary)
    return b"".join(
        (
            b"glTF",
            struct.pack("<II", 2, total),
            struct.pack("<I4s", len(body), b"JSON"),
            body,
            struct.pack("<I4s", len(binary), b"BIN\0"),
            binary,
        )
    )


class _Tree:
    """One part's ``id_hierarchy``, with its links read the way the viewer reads them."""

    def __init__(self, raw: Mapping[str, Any]):
        self.rows = {str(k): (str(v[0]), None if v[1] is None else str(v[1])) for k, v in raw.items()}

    def parent(self, rid: str) -> str | None:
        p = self.rows[rid][1]
        return p if p in self.rows and p != rid else None

    def path(self, rid: str) -> list[str]:
        """Ids from the part's top down to ``rid``."""
        out, seen = [], set()
        cur: str | None = rid
        while cur is not None and cur not in seen:
            seen.add(cur)
            out.append(cur)
            cur = self.parent(cur)
        return out[::-1]


def merge_part_glbs(
    parts: Sequence[tuple[str, bytes]], identity: Mapping[str, Any] | None = None
) -> tuple[bytes, list[dict]]:
    """``(node, GLB)`` of each part as one GLB, and per part ``{node, row, ids}``.

    The buffers are copied byte for byte (no re-tessellation, no vertex or face reorder), so every
    draw range still spans the same triangles. Rows are numbered from 0, the synthetic top row, in
    part order, so the same parts always give the same ids. ``identity`` (the subject the nodes are
    of) goes into the scene's extras with the parts, as ``ada_parts``: what the viewer reads them by."""
    out: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "ada.assets.parts"},
        "scene": 0,
        "nodes": [],
        "meshes": [],
        "accessors": [],
        "bufferViews": [],
        "materials": [],
    }
    hierarchy: dict[str, list] = {"0": ["group", "*"]}
    levels: dict[tuple[str, str], str] = {}
    extras: dict[str, Any] = {}
    scene_nodes: list[int] = []
    used: set[str] = set()
    required: set[str] = set()
    materials: dict[str, int] = {}
    binary = bytearray()
    placed: list[dict] = []
    up_axis: str | None = None

    def new_row(name: str, parent: str) -> str:
        rid = str(len(hierarchy))
        hierarchy[rid] = [name, parent]
        return rid

    for n, (node, data) in enumerate(parts):
        doc, chunk = _read_plain(data)
        unknown = sorted(set(doc) - _MERGEABLE - ({"extensions"} if _says_nothing(doc.get("extensions")) else set()))
        if unknown or len(doc.get("buffers") or []) > 1:
            raise BuildError(
                f"the model of {node!r} cannot be merged with others (it has {', '.join(unknown) or 'several buffers'})"
            )
        scene = (doc.get("scenes") or [{}])[doc.get("scene", 0)]
        part_extras = scene.get("extras") or {}
        axis = str(part_extras.get("up_axis") or "").upper() or None
        if n and axis != up_axis:
            raise BuildError(f"the model of {node!r} has another up axis than the rest of the group")
        up_axis = axis

        # --- rows: the levels above the part are shared, the part itself is its own
        tree = _Tree(part_extras.get("id_hierarchy") or {})
        ranges = {k[len(_DRAW) :]: v for k, v in part_extras.items() if k.startswith(_DRAW)}
        drawn = [str(rid) for by_id in ranges.values() for rid in by_id]
        for rid in drawn:
            tree.rows.setdefault(rid, (rid, None))
        if not drawn:
            raise BuildError(f"the model of {node!r} names no elements, so it cannot be merged with others")
        paths = [tree.path(rid) for rid in dict.fromkeys(drawn)]
        common = paths[0]
        for p in paths[1:]:
            same = 0
            while same < min(len(common), len(p)) and common[same] == p[same]:
                same += 1
            common = common[:same]
        parent = "0"
        for rid in common[:-1]:
            key = (parent, tree.rows[rid][0])
            if key not in levels:
                levels[key] = new_row(tree.rows[rid][0], parent)
            parent = levels[key]
        ids: dict[str, str] = {}
        # Several tops with nothing above them: the part's row is made for them, named after the node.
        top = ids.setdefault(common[-1], new_row(tree.rows[common[-1]][0], parent)) if common else new_row(node, parent)

        def row_of(rid: str) -> str:
            """The merged id of a row at or below the part's own; made on first use, parents first."""
            chain = tree.path(rid)
            if common:
                chain = chain[chain.index(common[-1]) + 1 :] if common[-1] in chain else []
            at = top
            for r in chain:
                if r not in ids:
                    ids[r] = new_row(tree.rows[r][0], at)
                at = ids[r]
            return ids.get(rid, top)

        above = set(common[:-1])
        for rid in tree.rows:
            # A level that draws nothing in this part, beside the way down to it, is not the part's.
            if rid not in above and (not common or common[-1] in tree.path(rid)):
                row_of(rid)

        # --- geometry: everything shifted past what is there already
        base = {k: len(out[k]) for k in ("nodes", "meshes", "accessors", "bufferViews")}
        binary += b"\0" * (-len(binary) % 4)
        shift = len(binary)
        binary += chunk
        for view in doc.get("bufferViews") or []:
            out["bufferViews"].append({**view, "buffer": 0, "byteOffset": shift + view.get("byteOffset", 0)})
        for accessor in doc.get("accessors") or []:
            if "sparse" in accessor:
                raise BuildError(f"the model of {node!r} cannot be merged with others (it has sparse accessors)")
            moved = dict(accessor)
            if "bufferView" in moved:
                moved["bufferView"] += base["bufferViews"]
            out["accessors"].append(moved)
        material_at = []
        for material in doc.get("materials") or []:
            key = json.dumps(material, sort_keys=True)
            if key not in materials:
                materials[key] = len(out["materials"])
                out["materials"].append(material)
            material_at.append(materials[key])
        for mesh in doc.get("meshes") or []:
            primitives = []
            for primitive in mesh.get("primitives") or []:
                moved = {
                    **primitive,
                    "attributes": {a: i + base["accessors"] for a, i in primitive["attributes"].items()},
                }
                if "indices" in moved:
                    moved["indices"] += base["accessors"]
                if "material" in moved:
                    moved["material"] = material_at[moved["material"]]
                if "targets" in moved:
                    moved["targets"] = [{a: i + base["accessors"] for a, i in t.items()} for t in moved["targets"]]
                primitives.append(moved)
            out["meshes"].append({**mesh, "primitives": primitives})
        for i, gltf_node in enumerate(doc.get("nodes") or []):
            moved = dict(gltf_node)
            if "mesh" in moved:
                moved["mesh"] += base["meshes"]
            if "children" in moved:
                moved["children"] = [c + base["nodes"] for c in moved["children"]]
            old = moved.get("name")
            if "mesh" in moved or old in ranges:
                # The viewer pairs a mesh with its ranges by this name, so it must be unique.
                name = f"node{base['nodes'] + i}"
                moved["name"] = name
                if "mesh" in moved and out["meshes"][moved["mesh"]].get("name"):
                    out["meshes"][moved["mesh"]] = {**out["meshes"][moved["mesh"]], "name": name}
                for prefix in (_DRAW, _FACES):
                    by_id = part_extras.get(f"{prefix}{old}")
                    if by_id:
                        extras[f"{prefix}{name}"] = {row_of(str(rid)): span for rid, span in by_id.items()}
            out["nodes"].append(moved)
        scene_nodes += [i + base["nodes"] for i in scene.get("nodes") or []]
        dropped = set(doc.get("extensions") or {})
        used |= set(doc.get("extensionsUsed") or []) - dropped
        required |= set(doc.get("extensionsRequired") or []) - dropped
        placed.append(
            {
                "node": node,
                "name": hierarchy[top][0],
                "row": top,
                "ids": {row_of(rid): rid for rid in dict.fromkeys(drawn)},
            }
        )

    for name, values in (("extensionsUsed", used), ("extensionsRequired", required)):
        values.discard("EXT_meshopt_compression")
        if values:
            out[name] = sorted(values)
    if not out["materials"]:
        del out["materials"]
    if identity is not None:
        extras["ada_parts"] = {**identity, "parts": placed}
    out["buffers"] = [{"byteLength": len(binary) + (-len(binary) % 4)}]
    out["scenes"] = [
        {
            "nodes": scene_nodes,
            "extras": {"id_hierarchy": hierarchy, **extras, **({"up_axis": up_axis} if up_axis else {})},
        }
    ]
    return _write_glb(out, bytes(binary)), placed


@dataclasses.dataclass(frozen=True)
class _Part:
    request: BuildRequest
    options: Mapping[str, Any]
    exclude_nodes: tuple[str, ...]
    prefix: str
    key: str
    provider_version: str | None

    @classmethod
    def read(cls, raw: Mapping[str, Any]) -> "_Part":
        fields = {f.name: raw.get(f.name) for f in dataclasses.fields(BuildRequest)}
        prefix = str(raw["derived_prefix"])
        return cls(
            request=BuildRequest(**fields),
            options=raw.get("options") or {},
            exclude_nodes=tuple(raw.get("exclude_nodes") or ()),
            prefix=prefix,
            key=f"{prefix}/summary.json",
            provider_version=raw.get("provider_version"),
        )


class PartsBuilder:
    """The builder of a merged build: ``builder`` once per part, then the merge.

    ``parts`` are the parts' own build descriptions (``NodeBuildPlan.conversion_options``). Called
    like any builder, so the worker's handler and a queue-less server run it unchanged. ``rebuild``
    builds every part again and stores it, whatever is stored: what a forced build asks for."""

    accepts_exclude_nodes = False

    def __init__(self, builder: Any, parts: Sequence[Mapping[str, Any]], *, rebuild: bool = False):
        self._builder = builder
        self._rebuild = rebuild
        self._parts = [_Part.read(p) for p in parts]

    def build(
        self,
        options: Mapping[str, Any],
        *,
        request: BuildRequest,
        storage: Any,
        scope: Any,
        derived_prefix: str,
        on_progress: Any = None,
        cancel_event: Any = None,
    ) -> BuildSummary:
        started = _now()
        glbs: list[tuple[str, bytes]] = []
        listed: list[dict] = []
        counts: dict[str, int] = {}
        warnings: list[str] = []
        for i, part in enumerate(self._parts):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("cancelled")
            if on_progress is not None:
                on_progress(f"part {i + 1} of {len(self._parts)}", 0.1 + 0.7 * i / len(self._parts))
            summary, glb = self._part(part, storage, scope, cancel_event)
            node = str(part.request.node)
            if glb is None:
                listed.append({"node": node, "empty": True, "error": summary.error})
                continue
            glbs.append((node, glb))
            listed.append({"node": node, "glb_key": summary.glb_key})
            warnings += [w for w in summary.warnings if w not in warnings]
            for name, value in summary.counts.items():
                counts[name] = counts.get(name, 0) + value
        if not glbs:
            raise NothingToBuild("none of the group's nodes has anything to draw")

        if on_progress is not None:
            on_progress("merge", 0.85)
        subject = {k: getattr(request, k) for k in ("provider", "collection", "subject", "revision")}
        merged, placed = merge_part_glbs(glbs, subject)
        by_node = {p["node"]: p for p in placed}
        provenance = BuildProvenance(
            **{f.name: getattr(request, f.name) for f in dataclasses.fields(BuildRequest)},
            built_at=_now(),
            started_at=started,
        )
        data = self._packed(patch_glb_provenance(merged, provenance))
        glb_key = f"{derived_prefix}/model.glb"
        storage.put_bytes(glb_key, data)
        return BuildSummary(
            ok=True,
            glb_key=glb_key,
            provenance=provenance,
            glb_size=len(data),
            counts=counts,
            warnings=tuple(warnings),
            parts=tuple({**entry, **by_node.get(entry["node"], {})} for entry in listed),
        )

    def _part(self, part: _Part, storage: Any, scope: Any, cancel_event: Any) -> tuple[BuildSummary, bytes | None]:
        """One node's summary and GLB: the stored build when there is one (never with ``rebuild``),
        else built and stored just as a request for the node alone does."""
        if not self._rebuild:
            try:
                stored = parse_build_summary(storage.get_bytes(part.key))
                if stored.empty:
                    return stored, None
                if stored.ok:
                    return stored, storage.get_bytes(stored.glb_key)
            except (FileNotFoundError, KeyError):
                pass  # not built yet, or its GLB is gone
            except BuildError as exc:
                logger.warning("asset build: the stored summary of %s is unreadable, building again: %s", part.key, exc)
        try:
            result, honoured = invoke_builder(
                self._builder,
                part.options,
                exclude_nodes=part.exclude_nodes,
                request=part.request,
                storage=storage,
                scope=scope,
                derived_prefix=part.prefix,
                on_progress=None,
                cancel_event=cancel_event,
            )
            summary = finish_build_summary(
                result, honoured, part.request, derived_prefix=part.prefix, exclude_nodes=part.exclude_nodes
            )
        except NothingToBuild as exc:
            summary = empty_build_summary(part.request, str(exc), provider_version=part.provider_version)
        storage.put_bytes(part.key, json.dumps(summary.to_dict()).encode("utf-8"), content_encoding="gzip")
        return summary, None if summary.empty else storage.get_bytes(summary.glb_key)

    @staticmethod
    def _packed(data: bytes) -> bytes:
        """``data`` packed for the download as the other built GLBs are (small ones stay as they are)."""
        from ada.visit.gltf.meshopt import DEFAULT_MIN_BYTES, meshopt_compress_glb

        if len(data) < DEFAULT_MIN_BYTES:
            return data
        with tempfile.TemporaryDirectory(prefix="ada-parts-") as tmp:
            plain = Path(tmp) / "plain.glb"
            plain.write_bytes(data)
            return Path(meshopt_compress_glb(plain, Path(tmp) / "packed.glb")).read_bytes()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
