class UnableToCreateSolidOCCGeom(Exception):
    pass


class UnableToCreateSurfaceOCCGeom(Exception):
    pass


class UnableToCreateCurveOCCGeom(Exception):
    pass


class UnableToCreateTesselationFromSolidOCCGeom(Exception):
    pass


class UnableToSampleEdges(UnableToCreateTesselationFromSolidOCCGeom):
    """The CAD backend cannot give points along the edges of a shape."""


class UnableToBuildNSidedWires(Exception):
    pass


class UnableToTransformOCCShape(Exception):
    pass
