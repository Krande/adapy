"""Usfos element node ordering.

Usfos' writer only emits first-order shells and 2-node beams (a three-node beam as
two of them), whose node ordering is the corner cycle adapy native already uses, so
nothing is permuted.
"""

from __future__ import annotations

from ada.fem.shapes.node_order import NodeOrder

USFOS_ORDER = NodeOrder("usfos")
