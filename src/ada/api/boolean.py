from __future__ import annotations

from ada.base.physical_objects import BackendGeom
from ada.base.units import Units
from ada.core.utils import Counter
from ada.geom.booleans import BoolOpEnum


class Boolean(BackendGeom):
    _name_gen = Counter(1, "Bool")
    """A boolean object applied to the parent object (and all preceding booleans in its boolean stack) 
    using one of the boolean operators; DIFFERENCE (default), UNION or INTERSECT.
    """

    def __init__(
        self,
        primitive,
        bool_op: BoolOpEnum = BoolOpEnum.DIFFERENCE,
        metadata=None,
        parent=None,
        units=None,
        guid=None,
    ):
        from ada.api.primitives.base import Shape

        if issubclass(type(primitive), Shape) is False:
            raise ValueError(f'Unsupported primitive type "{type(primitive)}"')

        # The units are the primitive's, or a change to what this was thought to be in would leave it as it is.
        units = primitive.units if units is None else units
        super(Boolean, self).__init__(primitive.name, guid=guid, metadata=metadata, units=units)
        self._primitive = primitive
        self._bool_op = bool_op
        self._parent = parent
        self._ifc_opening = None

    @property
    def bool_op(self) -> BoolOpEnum:
        return self._bool_op

    @property
    def primitive(self):
        return self._primitive

    @property
    def units(self):
        return self._units

    @units.setter
    def units(self, value):
        if isinstance(value, str):
            value = Units.from_str(value)
        if value != self._units:
            self.primitive.units = value
            self._units = value

    def operation(self, host=None):
        """This boolean as the ``BooleanOperation`` a geometry of ``host`` carries: the primitive's
        solid placed where it is in ``host``'s frame.

        A primitive builds its solid in its own local system (``Shape.solid_geom``) and a consumer
        applies its placement; an operand is not a consumer, so a box given a ``placement`` cut the
        host where its local origin lies, i.e. nowhere near the box. Its placement relative to the
        host is applied here."""
        from ada.geom.booleans import BooleanOperation
        from ada.geom.rigid import move_geometry

        geom = self.primitive.solid_geom()
        matrix = _relative_matrix(self.primitive, host)
        return BooleanOperation(geom if matrix is None else move_geometry(geom, matrix), self.bool_op)

    def __repr__(self):
        return f"Bool(type={self.primitive})"


def _relative_matrix(primitive, host):
    """The primitive's local-to-host 4x4 transform, or None when it is the identity."""
    import numpy as np

    m = primitive.world_matrix()
    if m is None:
        return None
    m = np.asarray(m, dtype=float)
    h = host.world_matrix() if host is not None and hasattr(host, "world_matrix") else None
    if h is not None:
        m = np.linalg.inv(np.asarray(h, dtype=float)) @ m
    return None if np.allclose(m, np.eye(4)) else m
