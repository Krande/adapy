"""The browser converts STEP/IFC with the server's tessellation tolerances.

A browser conversion stores its product under the same derived key the server writes, so a
browser default that differed from ``ada.cad.registry``'s (it was 20 degrees against 10) made
the mesh a user saw depend on who converted the file last.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ada.cad.registry import (
    DEFAULT_STREAM_TESS_ANGULAR_DEG,
    DEFAULT_STREAM_TESS_DEFLECTION,
)

NATIVE_CONVERT = Path(__file__).resolve().parents[3] / "src" / "frontend" / "src" / "utils" / "nativeConvert"

pytestmark = pytest.mark.skipif(not NATIVE_CONVERT.is_dir(), reason="no frontend sources in this checkout")


def _ts_constant(text: str, name: str) -> float:
    m = re.search(rf"export const {name} = ([0-9.]+);", text)
    assert m, f"{name} not found"
    return float(m.group(1))


def test_browser_defaults_are_the_servers():
    text = (NATIVE_CONVERT / "tessDefaults.ts").read_text(encoding="utf-8")
    assert _ts_constant(text, "DEFAULT_DEFLECTION") == DEFAULT_STREAM_TESS_DEFLECTION
    assert _ts_constant(text, "DEFAULT_ANGULAR_DEG") == DEFAULT_STREAM_TESS_ANGULAR_DEG


def test_no_browser_converter_keeps_a_default_of_its_own():
    for path in NATIVE_CONVERT.glob("*.ts"):
        if path.name == "tessDefaults.ts":
            continue
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"const DEFAULT_(DEFLECTION|ANGULAR_DEG)\s*=", text), path.name
