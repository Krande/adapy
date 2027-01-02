from ada import PrimExtrude
from ada.api.walls import WallInsert


class Window(WallInsert):
    def __init__(self, name, width, height, depth, **kwargs):
        super().__init__(name, width, height, depth, **kwargs)
        self._metadata["ifc_type"] = "IfcWindow"

    def build_geom(self):
        normal = self.placement.zdir
        origin = self.placement.origin - self.placement.zdir * self.depth
        points = [(0, 0), (self.width, 0), (self.width, self.height), (0, self.height)]
        prim = PrimExtrude(
            self.name,
            points,
            self.depth,
            origin=origin,
            normal=normal,
            xdir=self.placement.xdir,
            parent=self,
            units=self.units,
        )
        self.add_shape(prim)


class Door(WallInsert):
    def __init__(self, name, width, height, depth, units="m", **kwargs):
        super().__init__(name, width, height, depth, units=units, **kwargs)
        self._metadata["ifc_type"] = "IfcDoor"

    def build_geom(self):
        origin = self.placement.origin - self.placement.zdir * self.depth
        points = [(0, 0), (self.width, 0), (self.width, self.height), (0, self.height)]

        prim = PrimExtrude(
            self.name,
            points,
            self.depth,
            origin=origin,
            normal=self.placement.zdir,
            xdir=self.placement.xdir,
            parent=self,
            units=self.units,
        )

        self.add_shape(prim)
