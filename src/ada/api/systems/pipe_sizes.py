"""Nominal pipe size -> outside diameter.

A P&ID line is sized by its *nominal* diameter (DN 100, NPS 4), which is a label rather than a
dimension: a DN 100 steel pipe is 114.3 mm across. The routed run is modelled at its outside
diameter, so the clearance kept from equipment and the hole cut through a wall are the real ones.

The table is ISO 6708 / ASME B36.10 (the two agree on outside diameter for steel pipe). A size
between two rows takes the next row up; one beyond the table is scaled from its last row.
"""

from __future__ import annotations

__all__ = ["DN_OUTSIDE_DIAMETER_MM", "outside_diameter"]

#: DN (mm) -> outside diameter (mm), steel pipe.
DN_OUTSIDE_DIAMETER_MM: dict[int, float] = {
    6: 10.3,
    8: 13.7,
    10: 17.1,
    15: 21.3,
    20: 26.7,
    25: 33.4,
    32: 42.2,
    40: 48.3,
    50: 60.3,
    65: 73.0,
    80: 88.9,
    90: 101.6,
    100: 114.3,
    125: 141.3,
    150: 168.3,
    200: 219.1,
    250: 273.0,
    300: 323.8,
    350: 355.6,
    400: 406.4,
    450: 457.0,
    500: 508.0,
    600: 610.0,
    700: 711.0,
    800: 813.0,
    900: 914.0,
    1000: 1016.0,
    1200: 1219.0,
}


def outside_diameter(nominal_diameter: float) -> float:
    """The outside diameter in metres of a pipe of ``nominal_diameter`` metres (DN 100 = 0.1)."""
    dn = float(nominal_diameter) * 1000.0
    if dn <= 0:
        raise ValueError(f"nominal diameter must be positive, got {nominal_diameter!r}")
    for size in sorted(DN_OUTSIDE_DIAMETER_MM):
        if dn <= size + 1e-6:
            return DN_OUTSIDE_DIAMETER_MM[size] / 1000.0
    largest = max(DN_OUTSIDE_DIAMETER_MM)
    return dn * DN_OUTSIDE_DIAMETER_MM[largest] / largest / 1000.0
