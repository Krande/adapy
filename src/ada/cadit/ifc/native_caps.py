"""Deprecated compatibility shim: use :mod:`ada.cad.adacpp_caps` instead."""

from __future__ import annotations

import warnings

from ada.cad.adacpp_caps import (
    WRITE_TYPED_MIN_WRITER_RECORDS,
    member_records_version,
    native_writes_typed,
    writer_records_version,
)

warnings.warn(
    "ada.cadit.ifc.native_caps is deprecated; import from ada.cad.adacpp_caps instead.",
    DeprecationWarning,
    stacklevel=2,
)

__all__ = [
    "WRITE_TYPED_MIN_WRITER_RECORDS",
    "member_records_version",
    "native_writes_typed",
    "writer_records_version",
]
