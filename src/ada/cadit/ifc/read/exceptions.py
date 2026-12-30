class NoIfcAxesAttachedError(Exception):
    pass


class UnableToConvertBoolResToBeamException(Exception):
    pass


class NotStatedByWallError(Exception):
    """The body of an IfcWall is none that the points, thickness, offset and height of a ``Wall`` state exactly."""
