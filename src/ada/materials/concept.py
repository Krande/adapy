from __future__ import annotations

import copy
from typing import TYPE_CHECKING

from ada.base.root import Root
from ada.base.units import Units

if TYPE_CHECKING:
    from ada.cadit.ifc.store import IfcStore

    from .metals import CarbonSteel, Metal


class Material(Root):
    """The base material class. Currently only supports Metals. Default material model is S355 carbon steel.

    Material property values on :attr:`model` (``E``, ``sig_y``, ``sig_u``, ``rho``, plasticity
    stresses, thermal curves) are always stored in SI units (Pa, kg/m^3) regardless of :attr:`units`.
    Changing :attr:`units` records the owning model's length unit without mutating material values.
    """

    def __init__(
        self,
        name,
        mat_model: Metal | CarbonSteel = None,
        mat_id=None,
        parent=None,
        metadata=None,
        units=Units.M,
        guid=None,
        ifc_store: IfcStore = None,
    ):
        super(Material, self).__init__(name, guid, metadata, units, ifc_store=ifc_store)
        from .metals import CarbonSteel

        if mat_model is None:
            mat_model = CarbonSteel("S355")

        self._mat_model = mat_model
        mat_model.parent = self
        self._mat_id = mat_id
        self._ifc_mat = None
        self._parent = parent
        self._refs = []

    def __eq__(self, other: Material):
        """
        Assuming uniqueness of Material Name and parent

        TODO: Make this check for same Material Model parameters

        :param other:
        :return:
        """
        # other_parent = other.__dict__['_parent']
        # other_name = other.__dict__['_name']
        # if self.name == other_name and other_parent == self.parent:
        #     return True
        # else:
        #     return False

        if self is other:
            return True

        for key, val in self.__dict__.items():
            if "parent" in key or key == "_mat_id":
                continue
            if other.__dict__[key] != val:
                return False

        return True

    def __hash__(self):
        return hash(self.guid)

    def copy_to(self, new_name: str = None, parent=None) -> Material:
        """Make a copy of the material with a new name and parent"""
        if new_name is None:
            new_name = self.name

        og_parent = self.model.parent
        self.model.parent = None  # We temporarily remove the parent to avoid circular references in the deepcopy
        new_mat = Material(new_name, mat_model=copy.deepcopy(self.model), parent=parent)
        self.model.parent = og_parent
        return new_mat

    @property
    def id(self):
        return self._mat_id

    @id.setter
    def id(self, value):
        self._mat_id = value

    @property
    def model(self) -> CarbonSteel:
        return self._mat_model

    @model.setter
    def model(self, value):
        value.parent = self
        self._mat_model = value

    @property
    def units(self):
        """Length unit of the model the material belongs to. Material values always stay in SI (Pa, kg/m^3)."""
        return self._units

    @units.setter
    def units(self, value):
        """Update the owning model's length unit without mutating material property values."""
        self._units = Units.from_str(value) if isinstance(value, str) else value

    @property
    def refs(self):
        return self._refs

    def _ref_ids(self) -> set[int]:
        """``{id(ref)}`` of :attr:`refs`, cached on the material as ``Materials.add`` caches it (``_ref_id_set``), so a
        membership test is a set lookup rather than a scan of a list that can hold tens of thousands of objects."""
        ids = getattr(self, "_ref_id_set", None)
        if ids is None or len(ids) != len(self._refs):
            ids = {id(r) for r in self._refs}
            self._ref_id_set = ids
        return ids

    def link_ref(self, obj) -> None:
        """Add ``obj`` to :attr:`refs` unless it is already there (by identity)."""
        ids = self._ref_ids()
        if id(obj) not in ids:
            self._refs.append(obj)
            ids.add(id(obj))

    def unlink_ref(self, obj) -> None:
        """Remove ``obj`` from :attr:`refs` if it is there (by identity)."""
        ids = self._ref_ids()
        if id(obj) not in ids:
            return
        for i, r in enumerate(self._refs):
            if r is obj:
                del self._refs[i]
                break
        ids.discard(id(obj))

    def __repr__(self):
        return f'Material(Name: "{self.name}" Material Model: "{self.model}'
