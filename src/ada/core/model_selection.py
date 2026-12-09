"""Find a selected element of a loaded model by its tree path, and move it into another model.

WHAT IS SELECTED IS A NAME IN A TREE, NOT AN OBJECT. The viewer's tree is built from the GLB's
``id_hierarchy``, which is ``(name, parent)`` per node and nothing else. So the only way back from a
selection to an object is to read the model again and find the element by the name the tree
showed. Both GLB writers name their nodes after the objects they tessellated
(``Part.get_graph_store``), so for those sources the name IS the join.

NAMES REPEAT, so the tree's path rides along. A plate called ``PL1`` in every deck of a ship is the
normal case, not the edge one. A match must END with the path the caller sends; more than one
survivor is refused by count rather than one of them picked.

THE SELECTION IS RE-PARENTED, NOT COPIED. ``copy_to`` is not implemented for every physical object
(an IFC-read ``Shape`` has none), and a copy would also have to re-derive placement. The source
model is a throwaway parse, so the selected element is moved into a fresh model, placed where its
ancestors put it.

Used by the selection export (``ada.comms.rest.selection_export``) and by the clash check over a
group (``ada.clash.group_model``); neither imports the other for it. Stdlib-only at module level:
the slim API image ships this file for :class:`SelectionError`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator, Sequence

__all__ = [
    "SelectionError",
    "find_selection",
    "mark_added",
    "place_rooted",
    "reparent_selection",
    "scope_to_selection",
]


class SelectionError(ValueError):
    """The selection cannot be found or used, with the reason a user can act on.

    ``detail``, when set, is the same failure in machine-readable form (``{code, message, ...}``):
    an export job stores it as ``error`` in the export's ``.log.json`` beside where the file would
    have been, so a client can offer the fix rather than only print the sentence."""

    def __init__(self, message: str, *, detail: dict | None = None) -> None:
        super().__init__(message)
        self.detail = detail


@dataclass(frozen=True)
class _Candidate:
    obj: Any
    #: Names from the model's top down to (and including) this element, as the GLB tree shows
    #: them. A pipe SEGMENT is its own tree row but the pipe is what gets written, so a segment
    #: candidate carries the segment's chain and the pipe as its object.
    chain: tuple[str, ...]


def _chain(obj: Any) -> tuple[str, ...]:
    return tuple(str(a.name) for a in reversed(obj.get_ancestors(include_self=True)))


def _candidates(model: Any) -> Iterator[_Candidate]:
    """Every node the GLB tree of ``model`` could have shown, with its name chain.

    Mirrors ``Part.get_graph_store``: parts, then each part's own physical objects with pipes
    split into their segments -- the walk that named the tree in the first place.
    """
    for part in model.get_all_subparts(include_self=True):
        part_chain = _chain(part)
        yield _Candidate(part, part_chain)
        for obj in part.get_all_physical_objects(sub_elements_only=True):
            obj_chain = (*part_chain, str(obj.name))
            yield _Candidate(obj, obj_chain)
            for seg in getattr(obj, "segments", None) or ():
                yield _Candidate(obj, (*obj_chain, str(seg.name)))


def _path_matches(chain: tuple[str, ...], want: tuple[str, ...]) -> bool:
    """Whether a candidate's name chain is the tree path the viewer sent.

    Either the chain ENDS with the path (the GLB carries levels above what the viewer sent), or
    every level of the chain appears in the path, in order, the element last: a tree drawn by a
    reader that keeps the source's own levels (an IFC's project, site and building, which the
    viewer's native IFC reader shows) over a model whose reader folds them away."""
    if len(chain) >= len(want) and chain[-len(want) :] == want:
        return True
    if not chain or not want or chain[-1] != want[-1] or len(chain) > len(want):
        return False
    rest = iter(want)
    return all(name in rest for name in chain)


def find_selection(model: Any, element: str, path: Sequence[str] = ()) -> Any:
    """The one object in ``model`` the tree row ``element`` (under ``path``) stands for.

    ``path`` is the names from below the model's own root row down to ``element``, inclusive;
    empty means "match on the name alone". The root row is left out by the caller because the
    viewer relabels it (a provider's model is shown by its site label, a file by its name), so
    it says nothing about the model's own top. A candidate matches when its chain ENDS with the
    path -- the GLB may carry levels above what the caller sent, never fewer.
    """
    want = tuple(str(p) for p in path) or (str(element),)
    if want[-1] != element:
        raise SelectionError(f"the path {list(path)!r} does not end at the selected element {element!r}")
    named = [c for c in _candidates(model) if c.chain[-1] == element]
    if not named:
        raise SelectionError(
            f"no element named {element!r} in the re-read model. The tree was drawn from the GLB, and "
            f"this source's objects do not carry that name -- select the model's root row to export "
            f"the whole model instead"
        )
    matched = [c for c in named if _path_matches(c.chain, want)]
    # One OBJECT can surface as several rows (a pipe through its segments); those are one answer.
    unique = list({id(c.obj): c for c in matched}.values())
    if len(unique) == 1:
        return unique[0].obj
    if not unique:
        raise SelectionError(
            f"{len(named)} element(s) are named {element!r}, but none sits under {' / '.join(want[:-1]) or 'the top'} "
            f"-- the model read now is not the one the tree was drawn from"
        )
    where = "under the same path" if path else "and no path was sent to tell them apart"
    raise SelectionError(
        f"{len(unique)} elements are named {element!r} {where}, so which one was selected cannot "
        f"be told from its name -- refusing rather than exporting one of them"
    )


def mark_added(top: Any) -> None:
    """Make every object under ``top`` something the writers will emit, with its definitions.

    ADDED because that is the IFC writer's whole filter, and the materials and sections are
    registered on the part that now owns each object because the writer resolves them there:
    a model read from a file keeps them wherever its reader put them, often on the old root.
    """
    from ada.base.changes import ChangeAction

    for part in top.get_all_subparts(include_self=True):
        part.change_type = ChangeAction.ADDED
        for obj in part.get_all_physical_objects(sub_elements_only=True):
            obj.change_type = ChangeAction.ADDED
            mat = getattr(obj, "material", None)
            if mat is not None:
                registered = part.add_material(mat)
                registered.change_type = ChangeAction.ADDED
                if registered is not mat:
                    obj.material = registered
            for attr in ("section", "taper"):
                sec = getattr(obj, attr, None)
                if sec is not None and hasattr(sec, "change_type"):
                    part.add_section(sec).change_type = ChangeAction.ADDED


def scope_to_selection(model: Any, element: str | None, path: Sequence[str] = ()) -> Any:
    """An ``Assembly`` holding the selection and everything under it, ready for a writer.

    ``element`` None means the whole model. A model that is already an ``Assembly`` is then
    returned as it is, so a whole-file export goes through exactly the writer path a plain
    conversion of that file would; a bare ``Part`` (what a provider hands back) is wrapped.
    """
    import ada

    if element is None and isinstance(model, ada.Assembly):
        return model

    out = ada.Assembly(str(getattr(model, "name", None) or "selection"), units=model.units)
    target = model if element is None else find_selection(model, element, path)
    # Beneath its whole ancestry: no element lands in the file without the levels above it.
    place_rooted(target, out, {}, keep_root=False)
    for part in list(out.parts.values()):
        mark_added(part)
    return out


def _unique_part_name(parent: Any, name: str) -> str:
    taken = {str(p.name) for p in parent.parts.values()}
    if name not in taken:
        return name
    n = 2
    while f"{name} ({n})" in taken:
        n += 1
    return f"{name} ({n})"


def place_rooted(target: Any, into: Any, shells: dict[int, Any], *, keep_root: bool) -> None:
    """Move ``target`` under ``into`` beneath copies of ALL its ancestors, up to its model's top.

    Each ancestor becomes a part of the same name and placement; ``shells`` maps an ancestor to
    its copy, so selections sharing an ancestor share it in the result. The model's root
    ``Assembly`` is copied only with ``keep_root`` -- when it is dropped, its placement is folded
    into the first level kept, so everything stays where its source put it. ``target`` may be a
    part, one physical object, or a whole model (an ``Assembly``, whose top level moves).
    """
    import ada
    from ada.base.ifc_types import IFC_ENTITY_KEY

    if isinstance(target, ada.Assembly):
        holder = into
        if keep_root:
            holder = shells.get(id(target))
            if holder is None:
                holder = ada.Part(_unique_part_name(into, str(target.name)), placement=target.placement.copy_to())
                into.add_part(holder)
                shells[id(target)] = holder
        for child in list(target.parts.values()):
            holder.add_part(child)
        for direct in list(target.get_all_physical_objects(sub_elements_only=True)):
            holder.add_object(direct)
        return

    ancestors = list(reversed(target.get_ancestors(include_self=False)))
    dropped_root = bool(ancestors) and isinstance(ancestors[0], ada.Assembly) and not keep_root
    if dropped_root:
        ancestors = ancestors[1:]
    parent = into
    for i, anc in enumerate(ancestors):
        shell = shells.get(id(anc))
        if shell is None:
            placement = (
                anc.placement.get_absolute_placement(include_rotations=True).copy_to()
                if i == 0 and dropped_root
                else anc.placement.copy_to()
            )
            shell = ada.Part(_unique_part_name(parent, str(anc.name)), placement=placement)
            # The shell stands for the same element, so it is written as the same IFC entity.
            if IFC_ENTITY_KEY in anc.metadata:
                shell.metadata[IFC_ENTITY_KEY] = anc.metadata[IFC_ENTITY_KEY]
            parent.add_part(shell)
            shells[id(anc)] = shell
        parent = shell
    if isinstance(target, ada.Part):
        if parent is into and dropped_root:
            # A top-level part of a dropped root: the root's placement goes with it.
            target.placement = target.placement.get_absolute_placement(include_rotations=True).copy_to()
        parent.add_part(target)
    else:
        parent.add_object(target)


def reparent_selection(target: Any, into: Any) -> Any:
    """Move ``target`` (a part or one physical object) under ``into``, where its ancestors placed it.

    Returns the part now directly under ``into``. The clash check over a group
    (``ada.clash.group_model``) re-parents each member into its own part this way.
    The source model is left with a dangling entry, never re-read: callers resolve every
    selection they want from one model BEFORE moving any of them.
    """
    from ada import Part

    if isinstance(target, Part):
        # Resolved BEFORE the move: an absolute placement is accumulated through the ancestors,
        # and after the move the only ancestor left is the new, unplaced root.
        # Copied because a resolved placement may be shared with its siblings (it is documented
        # as read-only), and this one is about to become the part's own.
        absolute = target.placement.get_absolute_placement(include_rotations=True).copy_to()
        target.placement = absolute
        into.add_part(target)
        return target
    # A lone object keeps the part it sat in as its holder, so the exported file still names
    # the level it came from and the object stays where that level placed it.
    from ada.base.ifc_types import IFC_ENTITY_KEY

    owner = target.parent
    holder = Part(str(owner.name), placement=owner.placement.get_absolute_placement(include_rotations=True))
    if IFC_ENTITY_KEY in owner.metadata:
        holder.metadata[IFC_ENTITY_KEY] = owner.metadata[IFC_ENTITY_KEY]
    holder.add_object(target)
    into.add_part(holder)
    return holder
