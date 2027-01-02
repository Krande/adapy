"""Which model a result belongs to: a digest of the finite element model, kept beside the deck written from it.

``Assembly.to_fem`` with ``overwrite=False`` reads the result of an earlier run back. The folder's name says nothing
about the model in it, so the digest of the model is written beside the deck (:data:`RECORD_NAME`) and compared before
the result is reused.

Compared is what an analysis is solved for: the nodes, the elements with their types, offsets and hinges, each
element's material, cross-section and orientation, the supports, loads, steps, constraints, springs, masses,
surfaces, amplitudes, interface nodes, reference sets and units, the writer's options and ``to_fem``'s own
(``metadata``, ``formulations``). Not compared: names (other than amplitude and reference-set names solvers
resolve by name), and how elements are grouped into sections, which the writers shorten and merge in the model
itself; the files a deck refers to; and the configuration (:class:`ada.config.Config`).

The mesh is hashed as arrays, so the digest costs a small part of writing the deck.
"""

from __future__ import annotations

import enum
import hashlib
import json
import pathlib
from itertools import chain
from operator import attrgetter
from typing import TYPE_CHECKING, Any, Iterable

import numpy as np

from ada.config import logger

if TYPE_CHECKING:
    from ada import FEM, Assembly
    from ada.fem.formats.general import FEATypes

#: Beside the deck, in the analysis folder.
RECORD_NAME = "adapy_model.json"

#: Changed when a digest of the same model changes: a record of another version can't be compared.
DIGEST_VERSION = 2

#: Attributes that don't change what is solved: where an object sits in the object model, and values cached on it.
_SKIPPED = frozenset(
    "parent name guid refs ref_id_set mat_id id ifc_mat shape temp_range e_therm sigy_therm kappa cp units".split()
)

#: Added to the caller's metadata while a deck is written.
_WRITER_METADATA = ("fem_format", "info")


def model_digest(assembly: Assembly, **options: Any) -> str:
    """The digest of ``assembly``'s finite element model and the writing ``options``, as a hex string."""
    return _Digester().model(assembly, options)


def model_size(assembly: Assembly) -> tuple[int, ...]:
    """Counts of what a writer may add to the model itself, to tell without a second digest whether it did."""
    fems = [part.fem for part in assembly.get_all_parts_in_assembly(include_self=True)]
    steps = [step for fem in fems for step in fem.steps]
    return (
        sum(len(fem.nodes) for fem in fems),
        sum(len(fem.elements) for fem in fems),
        sum(len(fem.constraints) for fem in fems),
        sum(len(step.interactions) for step in steps),
    )


def write_record(analysis_dir: pathlib.Path, fem_format: FEATypes, digests: Iterable[str]) -> None:
    """Keep the digests of the model whose deck is in ``analysis_dir`` (before its writing, and after it when
    the writer changed the model)."""
    record = {"version": DIGEST_VERSION, "fem_format": fem_format.value, "model": sorted(set(digests))}
    (pathlib.Path(analysis_dir) / RECORD_NAME).write_text(json.dumps(record, indent=2), encoding="utf-8")


def read_record(analysis_dir: pathlib.Path, fem_format: FEATypes) -> frozenset[str]:
    """The digests kept beside the deck in ``analysis_dir``; empty when there are none to compare with (a deck only
    written, one of an earlier adapy version, or a result put there by hand)."""
    try:
        record = json.loads((pathlib.Path(analysis_dir) / RECORD_NAME).read_text(encoding="utf-8"))
        if record["version"] != DIGEST_VERSION or record["fem_format"] != fem_format.value:
            return frozenset()
        return frozenset(str(digest) for digest in record["model"])
    except (OSError, ValueError, KeyError, TypeError):
        return frozenset()


def try_model_digest(assembly: Assembly, **options: Any) -> str | None:
    """:func:`model_digest`, or None for a model it can't read: the writer says what is wrong with such a model."""
    try:
        return model_digest(assembly, **options)
    except Exception as e:  # noqa: BLE001 - without a digest a later reuse says it can't compare; writing goes on
        logger.debug(f"no digest of the finite element model: {type(e).__name__}: {e}")
        return None


class _Digester:
    def __init__(self):
        self._memo: dict[int, bytes] = {}
        # An id() is only good while its object lives.
        self._alive: list[Any] = []

    def model(self, assembly: Assembly, options: dict) -> str:
        options = dict(options)
        options["metadata"] = {k: v for k, v in (options.get("metadata") or {}).items() if k not in _WRITER_METADATA}
        parts = list(assembly.get_all_parts_in_assembly(include_self=True))
        has_mesh = any(len(p.fem.nodes) > 0 for p in parts)
        h = hashlib.sha256(self.of(options if has_mesh else (options, assembly.units)))
        for part in parts:
            fem = part.fem
            part_has_mesh = len(fem.nodes) > 0
            if (
                part is not assembly
                and not part_has_mesh
                and not len(fem.ref_points)
                and not len(fem.steps)
                and not len(fem.amplitudes)
                and not len(fem.interface_nodes)
                and not len(fem.ref_sets)
            ):
                continue
            placement = part.placement.get_absolute_placement(include_rotations=True)
            part_header: list[Any] = [placement.origin, placement.xdir, placement.ydir, placement.zdir]
            if part_has_mesh:
                part_header.append(fem.units)
            h.update(self.of(part_header))
            self._fem(h, fem)
        return h.hexdigest()

    def _fem(self, h, fem: FEM) -> None:
        for nodes in (fem.nodes, fem.ref_points):
            h.update(_nodes(nodes))
        for token in self._elements(fem):
            h.update(token)
        h.update(self._sections(fem))
        containers = (
            fem.surfaces,
            fem.connector_sections,
            fem.intprops,
            fem.interactions,
            fem.predefined_fields,
            fem.lcsys,
            fem.constraints,
            fem.fluid_cavities,
            fem.masses,
        )
        for container in containers:
            h.update(self.of(list(container.values())))
        h.update(
            self.of(
                [
                    (key, getattr(amp, "name", None), amp)
                    for key, amp in sorted(fem.amplitudes.items(), key=lambda kv: str(kv[0]))
                ]
            )
        )
        h.update(self.of(sorted(self._interface_node(item) for item in fem.interface_nodes)))
        h.update(self.of(sorted(self._ref_set(rset) for rset in fem.ref_sets)))
        h.update(self.of([fem.bcs, fem.steps, fem.initial_state, fem.subroutine, fem.options]))
        # Metadata can name a node set (the retained nodes of a superelement).
        h.update(b"".join(sorted(self.of(nset) for nset in fem.nsets.values())))

    def _interface_node(self, item: Any) -> bytes:
        from ada import Node
        from ada.fem.base import InterfaceNode
        from ada.fem.elements import Connector, Mass, Spring

        if isinstance(item, Node):
            return self.of(("node", item.id, np.asarray(item.p, dtype=np.float64)))
        if isinstance(item, InterfaceNode):
            node = (
                ("node", item.node.id, np.asarray(item.node.p, dtype=np.float64))
                if isinstance(item.node, Node)
                else item.node
            )
            connector = (
                self._special(item.connector)
                if isinstance(item.connector, (Connector, Mass, Spring))
                else item.connector
            )
            extras = {
                k: v
                for k, v in vars(item).items()
                if k not in ("node", "constraint", "connector") and k.lstrip("_") not in _SKIPPED
            }
            return self.of(("InterfaceNode", node, item.constraint, connector, extras))
        return self.of(item)

    def _ref_set(self, rset: Any) -> bytes:
        return self.of((rset.name, rset.type, _fem_set_member_ids(rset, sort=True)))

    # ---- mesh --------------------------------------------------------------------------------------------------

    def _elements(self, fem: FEM) -> Iterable[bytes]:
        """The same for a mesh held as objects and as arrays."""
        from ada.fem.elements import Connector, Elem, Mass, Spring
        from ada.fem.shapes.definitions import ConnectorTypes, MassTypes, SpringTypes

        by_type: dict[str, tuple[list, list]] = {}
        extras: list[tuple] = []  # of single elements: formulation, offsets, hinges
        specials: list = []
        store = getattr(fem.elements, "store", None)
        if store is not None:
            specials = list(fem.elements._packed_specials)
            for ctype, block in store.blocks.items():
                if isinstance(ctype, (MassTypes, SpringTypes, ConnectorTypes)):
                    continue
                ids, conn = by_type.setdefault(_text(ctype), ([], []))
                ids.append(block.el_ids)
                conn.append(store.node_ids[block.conn].ravel())
                for row, form in enumerate(block.formulations or ()):
                    if form is not None:
                        extras.append((int(block.el_ids[row]), "formulation", form))
                extras += [(int(block.el_ids[row]), "offset", ecc) for row, ecc in block.ecc.items()]
                extras += [(int(block.el_ids[row]), "hinge", hinge) for row, hinge in block.hinge.items()]
            loose = fem.elements._overflow
        else:
            loose = fem.elements

        loose_by_type: dict[Any, tuple[list, list]] = {}
        last_type, ids, conn = None, [], []
        for el in loose:  # every element of a mesh held as objects: as little work on each as can be
            el_type = el._el_type
            if el_type is not last_type or type(el) is not Elem:
                if isinstance(el, (Mass, Spring, Connector)):
                    specials.append(el)
                    continue
                last_type = el_type
                ids, conn = loose_by_type.setdefault(el_type, ([], []))
            ids.append(el._el_id)
            conn.append(el._nodes)
            if el._formulation_override is not None:
                extras.append((el.id, "formulation", el.formulation))
            if el._eccentricity is not None:
                extras.append((el.id, "offset", el.eccentricity))
            if el._hinge_prop is not None:
                extras.append((el.id, "hinge", el.hinge_prop))
        for el_type, (loose_ids, loose_conn) in loose_by_type.items():
            ids, conn = by_type.setdefault(_text(el_type), ([], []))
            ids.append(np.array(loose_ids, dtype=np.int64))
            conn.append(_node_ids(chain.from_iterable(loose_conn)))

        for el_type in sorted(by_type):
            ids, conn = (np.concatenate(arrays).astype(np.int64) for arrays in by_type[el_type])
            order = np.argsort(ids, kind="stable")
            if len(conn) == len(ids) * (len(conn) // max(len(ids), 1)):  # as many nodes on each element
                conn = conn.reshape(len(ids), -1)[order]
            yield el_type.encode() + ids[order].tobytes() + conn.tobytes()
        for el_id, kind, value in sorted(extras, key=lambda x: x[:2]):
            yield f"{el_id} {kind}".encode() + self._extra(kind, value)
        for el in sorted(specials, key=lambda e: (type(e).__name__, str(e.id))):
            yield self._special(el)

    def _extra(self, kind: str, value) -> bytes:
        if kind == "offset":
            ends = [None if e is None else (e.node, e.ecc_vector) for e in (value.end1, value.end2)]
            return self.of([ends, value.sh_ecc_vector])
        if kind == "hinge":
            return self.of([None if e is None else (e.retained_dofs, e.csys) for e in (value.end1, value.end2)])
        from ada.fem.formulations import as_formulation

        return repr(as_formulation(value)).encode()

    def _special(self, el) -> bytes:
        from ada.fem.elements import Connector, Mass

        nodes = None if el.nodes is None else [_node_ref(n) for n in el.nodes]
        values: list[Any] = [type(el).__name__, str(el.id), _text(el.type), nodes]
        if isinstance(el, Connector):
            values += [_node_ref(el.n1), _node_ref(el.n2), el.con_type, el.con_sec, el.csys, el._preload]
        elif isinstance(el, Mass):
            fem_set = getattr(el, "_fem_set", None)
            values += [el._mass, el.point_mass_type, el.units, fem_set if fem_set is not None else el.members]
        else:
            values += [el.stiff]
        return self.of(values)

    def _sections(self, fem: FEM) -> bytes:
        """The properties each element has, whichever sections they are grouped into."""
        elements: dict[bytes, list[np.ndarray]] = {}
        for sec in fem.sections:
            values = [_text(sec.type), sec.material, sec._is_rigid, sec.theory, sec.pretension, sec.compression_ratio]
            if sec.section is not None:
                values += [sec.section.unique_props()]
                if not getattr(sec.theory, "is_axial_only", False):
                    values += [sec.local_y, sec.local_z]
            else:
                values += [sec.thickness, sec.int_points]
            elements.setdefault(self.of(values), []).append(np.array(sec.elset.member_ids, dtype=np.int64))
        h = hashlib.sha256()
        for key in sorted(elements):
            h.update(key + np.sort(np.concatenate(elements[key])).tobytes())
        return h.digest()

    # ---- everything else ---------------------------------------------------------------------------------------

    def of(self, obj: Any) -> bytes:
        """A digest of ``obj`` by value: nodes and elements by id, sets by their members, objects by their
        attributes."""
        if obj is None or isinstance(obj, (bool, np.bool_, str, bytes)):
            return hashlib.sha256(repr(obj).encode()).digest()
        if isinstance(obj, enum.Enum):
            return self.of(_text(obj))
        if isinstance(obj, (int, float, np.integer, np.floating)):
            return hashlib.sha256(repr(float(obj) + 0.0).encode()).digest()
        if isinstance(obj, np.ndarray) and obj.dtype.kind in "iuf":
            return hashlib.sha256(f"{obj.shape}".encode() + (obj.astype(np.float64) + 0.0).tobytes()).digest()
        if isinstance(obj, (list, tuple, np.ndarray)):
            return hashlib.sha256(b"[" + b"".join(self.of(x) for x in obj)).digest()
        if isinstance(obj, (set, frozenset)):
            return hashlib.sha256(b"{" + b"".join(sorted(self.of(x) for x in obj))).digest()
        if isinstance(obj, dict):
            items = sorted((str(k).encode(), self.of(v)) for k, v in obj.items())
            return hashlib.sha256(b":" + b"".join(k + v for k, v in items)).digest()
        if isinstance(obj, pathlib.PurePath):
            return self.of(str(obj))
        known = self._memo.get(id(obj))
        if known is None:
            self._alive.append(obj)
            self._memo[id(obj)] = b"a reference back"
            known = self._memo[id(obj)] = self._object(obj)
        return known

    def _object(self, obj: Any) -> bytes:
        from ada import Node, Part
        from ada.fem import Amplitude, Elem, FemSet, Load
        from ada.fem.steps import StepSolverOptions

        if isinstance(obj, Node):
            return self.of(_node_ref(obj))
        if isinstance(obj, Elem):
            return self.of(("element", str(obj.id)))
        if isinstance(obj, FemSet):
            return self.of((obj.type, _fem_set_member_ids(obj, sort=False)))
        if isinstance(obj, Part):
            return self.of("part")
        if isinstance(obj, StepSolverOptions):  # made when they are first asked for
            return self.of([obj.ABAQUS, obj.CALCULIX])
        if callable(obj) and hasattr(obj, "__qualname__"):
            return self.of(f"{obj.__module__}.{obj.__qualname__}")
        if isinstance(obj, Load):
            obj.dof  # a gravity load's is filled in when it is first asked for
        attributes = getattr(obj, "__dict__", None)
        if attributes is None:
            attributes = {k: getattr(obj, k, None) for k in getattr(type(obj), "__slots__", ())}
        values = {k: v for k, v in attributes.items() if k.lstrip("_") not in _SKIPPED}
        if isinstance(obj, Amplitude):
            values["name"] = obj.name
        return self.of((type(obj).__name__, values))


def _node_ref(node: Any) -> Any:
    from ada import Node

    if isinstance(node, Node):
        if node.id is not None:
            return ("node", node.id)
        return ("node", None, np.asarray(node.p, dtype=np.float64))
    return node


def _fem_set_member_ids(fem_set: Any, *, sort: bool) -> Any:
    """Member identifiers for a ``FemSet``, handling ints fast and falling back cleanly for
    ``None`` (unnumbered nodes, keeping normalized coordinates) and string IDs (e.g. ``Connector``).

    When ``sort`` is False, member order is preserved for order-sensitive constraints (``*EQUATION``,
    ``*MPC``, ``*COUPLING``); when ``sort`` is True, members are sorted deterministically."""
    member_ids = fem_set.member_ids
    if not member_ids:
        return np.empty(0, dtype=np.int64)
    types = set(map(type, member_ids))
    if all(issubclass(t, (int, np.integer)) and t is not bool for t in types):
        try:
            arr = np.array(member_ids, dtype=np.int64)
            return np.sort(arr) if sort else arr
        except OverflowError:
            pass

    from ada import Node

    entries: list[tuple[tuple, Any]] = []
    if getattr(fem_set, "_member_ids", None) is None and getattr(fem_set, "_members", None) is not None:
        for member in fem_set._members:
            mid = member.id
            if mid is None:
                if isinstance(member, Node):
                    coords = np.asarray(member.p, dtype=np.float64)
                    key = (0, 0, tuple(float(c) + 0.0 for c in coords.ravel()))
                    entries.append((key, ("none_node", coords)))
                else:
                    entries.append(((0, 1, ()), ("none", None)))
            elif isinstance(mid, (int, np.integer)) and not isinstance(mid, bool):
                entries.append(((1, int(mid), ()), ("int", int(mid))))
            else:
                entries.append(((2, str(mid), ()), ("str", str(mid))))
    else:
        for mid in member_ids:
            if mid is None:
                entries.append(((0, 1, ()), ("none", None)))
            elif isinstance(mid, (int, np.integer)) and not isinstance(mid, bool):
                entries.append(((1, int(mid), ()), ("int", int(mid))))
            else:
                entries.append(((2, str(mid), ()), ("str", str(mid))))
    if sort:
        entries.sort(key=lambda item: item[0])
    return [value for _, value in entries]


def _node_ids(nodes: Iterable) -> np.ndarray:
    return np.fromiter(map(attrgetter("id"), nodes), dtype=np.int64)


def _nodes(nodes) -> bytes:
    store = getattr(nodes, "store", None)
    if store is not None:
        ids, xyz = store.node_ids, store.coords
    else:
        members = list(nodes)
        ids = _node_ids(members)
        points = list(map(attrgetter("p"), members))
        xyz = (np.concatenate(points) if points else np.zeros(0)).astype(np.float64).reshape(len(members), 3)
    order = np.argsort(ids, kind="stable")
    return hashlib.sha256(ids[order].astype(np.int64).tobytes() + (xyz[order] + 0.0).tobytes()).digest()


def _text(value: Any) -> str:
    return str(value.value) if isinstance(value, enum.Enum) else str(value)
