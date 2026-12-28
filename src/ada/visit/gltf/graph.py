from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterator

from ada.core.guid import create_guid
from ada.visit.gltf.meshes import GroupReference, MergedMesh, MeshRef

if TYPE_CHECKING:
    from ada import Part
    from ada.visit.gltf.json_text import JsonText

#: Entries of the hierarchy and of the draw ranges that are Python objects at the same time.
ROWS_AT_A_TIME = 1 << 16


@dataclass
class GraphStore:
    top_level: GraphNode = field(repr=False)
    nodes: dict[int | str, GraphNode] = field(repr=False)
    hash_map: dict[str, GraphNode] = field(repr=False, default=None)
    draw_ranges: list[GroupReference] = field(default_factory=list, repr=False)
    merged_meshes: dict[int, MergedMesh] = field(default_factory=dict, repr=False)
    edge_mappings: dict[int, list[int]] = field(default_factory=dict, repr=False)
    #: Who minted the ``stable_key`` values on this store's nodes. Opaque to adapy:
    #: it is stored, emitted and compared, never parsed or interpreted (see
    #: :attr:`GraphNode.stable_key`).
    key_domain: str | None = None
    #: Leaf nodes held as arrays, not as a :class:`GraphNode` each (see :class:`GraphNodeBlock`):
    #: the elements and nodes of a FE mesh, which may number millions.
    node_blocks: list[GraphNodeBlock] = field(default_factory=list, repr=False)
    #: Node ids handed out by :meth:`reserve_node_ids` (for ``node_blocks``).
    reserved_ids: int = field(default=0, repr=False)

    def __post_init__(self):
        self.num_meshes = sum(len(n.mesh_indices) for n in self.nodes.values())
        if self.hash_map is None:
            self.hash_map = {n.hash: n for n in self.nodes.values()}

    def to_json_hierarchy(self, suffix: str = "") -> dict[str, dict[str, tuple[str, str | int]]]:
        """Emit the scene-extras hierarchy contract.

        Always emits ``id_hierarchy`` (``{node_id: (name, parent_id)}``, root parent
        ``"*"``) plus one ``draw_ranges_node<buffer_id>`` per merged mesh.

        When at least one node carries a :attr:`GraphNode.stable_key`, two *parallel*
        keys are added alongside::

            "node_keys":       {"5": "<domain>:/SOME-ELEMENT-NAME"}
            "node_key_domain": "<domain>"      # only when :attr:`key_domain` is set

        They are deliberately a separate map rather than a third element on the
        ``id_hierarchy`` tuple: every existing reader of that tuple — in this repo and
        in the native writers/readers outside it — keeps working untouched, and a
        reader that does not know about keys simply never looks at them. When no node
        has a key, the returned dict is exactly what it was before keys existed.
        """
        from ada.visit.gltf.store import create_id_sequence

        return self._extras(self._hierarchy(suffix), create_id_sequence)

    def to_json_texts(self, suffix: str = "") -> dict[str, Any]:
        """:meth:`to_json_hierarchy` for writing to a file: the same keys and content, the
        hierarchy and the draw ranges as :class:`~ada.visit.gltf.json_text.JsonText`, encoded some
        entries at a time instead of held as an object each."""
        from ada.visit.gltf.store import draw_ranges_text

        return self._extras(self._hierarchy_text(suffix), draw_ranges_text)

    def _extras(self, hierarchy: Any, ranges_of: Callable[[GraphStore, MergedMesh], Any]) -> dict[str, Any]:
        """The scene extras, with ``ranges_of(self, mesh)`` as the draw ranges of a merged mesh."""
        node_keys: dict[str | int, str] = {}
        for n in self.nodes.values():
            if n.stable_key is not None:
                node_keys[n.node_id] = n.stable_key

        data = {"id_hierarchy": hierarchy}
        if node_keys:
            data["node_keys"] = dict(reversed(node_keys.items()))
            if self.key_domain is not None:
                data["node_key_domain"] = self.key_domain
        for buffer_id, merged_mesh in self.merged_meshes.items():
            data[f"draw_ranges_node{buffer_id}"] = ranges_of(self, merged_mesh)

        return data

    def _hierarchy(self, suffix: str) -> dict[str, tuple[str, str]]:
        """``{node_id: (name, parent_id)}``."""
        meta: dict[str, tuple[str, str]] = {}
        for ids, names, parents in self._hierarchy_rows(suffix):
            meta.update(zip(ids, zip(names, parents)))
        return meta

    def _hierarchy_text(self, suffix: str) -> JsonText:
        """``{node_id: [name, parent_id]}`` as text."""
        from ada.visit.gltf.json_text import JsonText, quoted

        return JsonText.object_of(
            ",".join(map("%s:[%s,%s]".__mod__, zip(quoted(ids), quoted(names), quoted(parents))))
            for ids, names, parents in self._hierarchy_rows(suffix)
        )

    def _hierarchy_rows(self, suffix: str) -> Iterator[tuple[list[str], list[str], list[str]]]:
        """The ids, names and parent ids of the hierarchy, :data:`ROWS_AT_A_TIME` nodes at a time:
        last node first (by id when there are node blocks)."""
        import numpy as np

        nodes = list(self.nodes.values())
        if not self.node_blocks:
            nodes.reverse()
            for start in range(0, len(nodes), ROWS_AT_A_TIME):
                yield self._node_rows(nodes[start : start + ROWS_AT_A_TIME], suffix)
            return

        # Every node, the GraphNodes and the blocks' alike, in falling id order: the order the
        # GraphNodes alone are in when each one is added with the next id.
        ids = [np.asarray([int(n.node_id) for n in nodes], dtype=np.int64)]
        ids += [np.asarray(b.node_ids) for b in self.node_blocks]
        sizes = [x.size for x in ids]
        order = np.argsort(-np.concatenate(ids), kind="stable")
        del ids
        first_of = np.cumsum([0] + sizes[:-1])
        for start in range(0, order.size, ROWS_AT_A_TIME):
            picked = order[start : start + ROWS_AT_A_TIME]
            sources = np.searchsorted(first_of, picked, side="right") - 1
            # The rows of one source together, each still at its own place in the output.
            by_source = np.argsort(sources, kind="stable")
            rows = np.empty((3, picked.size), dtype=object)
            for at in np.split(by_source, np.flatnonzero(np.diff(sources[by_source])) + 1):
                source = int(sources[at[0]])
                within = picked[at] - first_of[source]
                if source == 0:
                    columns = self._node_rows([nodes[k] for k in within.tolist()], suffix)
                else:
                    columns = self.node_blocks[source - 1].rows(within)
                for column, values in zip(rows, columns):
                    column[at] = values
            yield tuple(rows.tolist())

    def _node_rows(self, nodes: list[GraphNode], suffix: str) -> tuple[list[str], list[str], list[str]]:
        entries = [self._entry(n, suffix) for n in nodes]
        return [n.node_id for n in nodes], [name for name, _ in entries], [parent for _, parent in entries]

    @staticmethod
    def _entry(n: GraphNode, suffix: str) -> tuple[str, str]:
        if n.parent is not None:
            return n.name, n.parent.node_id
        return n.name + suffix, "*"

    def assign_stable_keys_from_hash(self, domain: str, overwrite: bool = False) -> int:
        """Opt in to using each node's ``hash`` (the object guid) as its stable key.

        The guid is the natural identity for objects adapy created itself, and until
        now :meth:`to_json_hierarchy` threw it away. This is the one-line way to keep
        it, under a caller-chosen ``domain`` so the keys stay self-describing.

        Deliberately opt-in rather than a default: turning it on unconditionally would
        add ``node_keys`` to every export ever produced, and a guid is only a *stable*
        identity when the model it came from persists guids across writes — which is
        the caller's knowledge, not this class's.

        Returns the number of nodes keyed.
        """
        self.key_domain = domain
        keyed = 0
        for n in self.nodes.values():
            if n.stable_key is not None and not overwrite:
                continue
            n.stable_key = n.hash
            keyed += 1
        return keyed

    def add_node(self, node: GraphNode) -> GraphNode:
        self.nodes[node.node_id] = node
        self.hash_map[node.hash] = node

        return node

    def reserve_node_ids(self, count: int) -> int:
        """Hand out ``count`` node ids, the next ``count`` :meth:`next_node_id` would give, for
        nodes of a :class:`GraphNodeBlock`; return the first."""
        start = self.next_node_id()
        self.reserved_ids += int(count)
        return start

    def add_node_block(self, block: GraphNodeBlock) -> GraphNodeBlock:
        """Add leaf nodes held as arrays (their ids from :meth:`reserve_node_ids`)."""
        self.node_blocks.append(block)
        return block

    def add_merged_mesh(self, buffer_id: int, merged_mesh: MergedMesh):
        self.merged_meshes[buffer_id] = merged_mesh

    def add_edge_mapping(self, buffer_id: int, mapping: list[int]):
        self.edge_mappings[buffer_id] = mapping

    def add_nodes_from_part(self, part: Part) -> None:
        """Add nodes from Part/Assembly"""
        from itertools import chain

        # Welds compose in via Part.get_all_welds() — see
        # tessellate_part for the rationale (single-source iterator).
        objects = chain(
            part.get_all_physical_objects(pipe_to_segments=True),
            part.get_all_welds(),
        )
        containers = part.get_all_parts_in_assembly()
        root_node = self.hash_map.get(part.guid)

        for p in chain.from_iterable([containers, objects]):
            if p.guid == root_node.hash:
                continue
            if p.guid in self.hash_map.keys():
                continue
            self._ensure_node(p, root_node)

    def _ensure_node(self, obj, root_node: "GraphNode") -> "GraphNode":
        """Return ``obj``'s graph node, creating it — and any missing ancestor —
        on demand so nothing orphans to the scene root.

        ``pipe_to_segments=True`` (see :meth:`add_nodes_from_part`) yields a pipe's
        segments but never the ``Pipe`` container itself, so each segment's parent
        (the pipe) is absent from ``hash_map``; without this the whole pipe would
        flatten to the root of the selection tree. Walking the parent chain here
        materialises the pipe (and, generally, any skipped intermediate) so the
        segments nest under it and it under the pipe's own part."""
        existing = self.hash_map.get(obj.guid)
        if existing is not None:
            return existing
        parent = getattr(obj, "parent", None)
        parent_node = (
            root_node if parent is None or parent.guid == root_node.hash else self._ensure_node(parent, root_node)
        )
        n = self.add_node(GraphNode(obj.name, self.next_node_id(), hash=obj.guid))
        if parent_node is not None:
            n.parent = parent_node
            parent_node.children.append(n)
        return n

    def next_node_id(self):
        return len(self.nodes.keys()) + self.reserved_ids

    def next_buffer_id(self):
        return len(self.merged_meshes.keys())

    @staticmethod
    def from_json_data(data, split_level: int = 3):
        nmap = {i: GraphNode(n["name"], i) for i, n in enumerate(data["nodes"]) if n.get("name") is not None}

        for i, n in nmap.items():
            mesh = data["nodes"][i].get("mesh", None)
            meshes = []
            if mesh is not None:
                meshes = [MeshRef(mesh, n.node_id)]

            for child_index in data["nodes"][i].get("children", []):
                child = nmap.get(child_index)
                if child is None:
                    mesh_index = data["nodes"][child_index].get("mesh", None)
                    if mesh_index is not None:
                        meshes.append(MeshRef(mesh_index, child_index))
                else:
                    child.parent = n
                    n.children.append(child)
            n.mesh_indices = meshes
        top_level = [x for x in nmap.values() if x.parent is None]

        if len(top_level) != 1:
            raise ValueError("Top level nodes must have exactly one child")

        top_level = top_level[0]
        if split_level == 0:
            return GraphStore(top_level, nmap)

        level = 0
        while True:
            children = top_level.children
            if len(children) != 1:
                raise ValueError("Top level nodes must have exactly one child")
            nmap.pop(top_level.node_id)
            top_level = children[0]

            level += 1
            if level >= split_level - 1:
                break

        # Remove parent of top level as this is superfluous
        top_level.parent = None

        return GraphStore(top_level, nmap)

    def __repr__(self):
        return f"GraphStore({self.top_level}, nodes={len(self.nodes)}, meshes={self.num_meshes})"


@dataclass
class GraphNodeBlock:
    """Leaf nodes under one parent, held as arrays rather than a :class:`GraphNode` each.

    Node ``node_ids[k]`` is named ``f"{prefix}{labels[k]}"``. It has no children, no mesh,
    no guid and no stable key -- what the elements and nodes of a FE mesh are in the scene
    hierarchy, where a GraphNode (and a new guid) for each of millions of them cost more
    than the mesh itself.
    """

    prefix: str
    labels: Any
    node_ids: Any
    parent: GraphNode

    def __len__(self) -> int:
        return len(self.node_ids)

    def rows(self, at: Any) -> tuple[list[str], list[str], list[str]]:
        """The ids, names and parent ids of the nodes at the positions ``at``."""
        import numpy as np

        ids = np.asarray(self.node_ids)[at].tolist()
        labels = np.asarray(self.labels)
        labels = labels[at].tolist() if labels.dtype.kind in "iub" else labels[at]
        return list(map(str, ids)), [f"{self.prefix}{x}" for x in labels], [self.parent.node_id] * len(ids)


@dataclass
class GroupRanges:
    """Draw ranges of many nodes as arrays: ``node_ids[k]`` draws ``lengths[k]`` indices from
    ``starts[k]``. What a list of :class:`~ada.visit.gltf.meshes.GroupReference` says, for the
    elements of a FE mesh, without an object each."""

    node_ids: Any
    starts: Any
    lengths: Any

    def __len__(self) -> int:
        return len(self.node_ids)


@dataclass
class GraphNode:
    name: str
    node_id: str | int
    children: list[GraphNode] = field(default_factory=list, repr=False)
    parent: GraphNode | None = field(default=None, repr=False)
    mesh_indices: list[MeshRef] = field(default_factory=list, repr=False)
    hash: str = field(default_factory=create_guid, repr=False)
    #: Optional domain-qualified identity for the real-world thing this node stands
    #: for, e.g. ``"<domain>:/SOME-ELEMENT-NAME"``. Opaque to adapy — it is carried
    #: and compared for equality, never parsed. Two nodes in two different models
    #: sharing a stable key are the same thing; that is the whole of its meaning.
    #: ``None`` (the default) means "no stable identity", and nothing is emitted.
    stable_key: str | None = field(default=None, repr=False)

    def __post_init__(self):
        self.node_id = str(self.node_id)

    def get_safe_name(self):
        return self.name.replace("/", "")

    def __repr__(self):
        parent_node_id = self.parent.node_id if self.parent is not None else None
        return f"{self.__class__.__name__}(name={self.name}, node_id={self.node_id}, parent_node_id={parent_node_id})"
