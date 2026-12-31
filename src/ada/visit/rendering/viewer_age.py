"""Says so, once, when the built-in viewer is older than its sources.

The viewer (``resources/index.zip``) is a build product, and not every merge that changes ``src/frontend``
rebuilds it. Whoever takes main's sources after such a merge gets a page without the newest changes. A package
built from them has a note about it beside the viewer (setup.py). In a checkout the two are compared here, with the script that made the viewer's stamp.
"""

from __future__ import annotations

import functools
import importlib.util
import pathlib

from ada.config import logger

NOTE_SUFFIX = ".outdated"
_BUILD = "`pixi run -e frontend wbuild`"


def _in_checkout(viewer_zip: pathlib.Path) -> str | None:
    """The message for a viewer in a checkout; None when it fits, or isn't in one."""
    root = viewer_zip.parents[5]  # <root>/src/ada/visit/rendering/resources/index.zip
    script = root / "scripts" / "packaging" / "bundle_inputs.py"
    if not script.is_file() or not (root / "src" / "frontend").is_dir():
        return None
    spec = importlib.util.spec_from_file_location("_adapy_bundle_inputs", script)
    bundle_inputs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bundle_inputs)
    if root / bundle_inputs.BUNDLE != viewer_zip:
        return None
    moved = len(bundle_inputs.moved_since_built(root))
    if not moved:
        return None
    return (
        f"The viewer in this checkout is older than its src/frontend: {moved} of the files it is built from changed "
        f"since. Newer features may be missing in it. {_BUILD} builds the viewer of this checkout."
    )


def _message(viewer_zip: pathlib.Path) -> str | None:
    note = viewer_zip.with_name(viewer_zip.name + NOTE_SUFFIX)
    if note.is_file():
        return (
            "This adapy was built from sources whose viewer is older than their src/frontend: "
            f"{note.read_text(encoding='utf-8').strip()}. Newer features may be missing in it. Install a released "
            f"package, or run {_BUILD} in a checkout and install that."
        )
    return _in_checkout(viewer_zip)


def warn_if_older(viewer_zip: pathlib.Path) -> None:
    """Log one warning per process when ``viewer_zip`` is older than its sources. Never raises."""
    _warn_once(pathlib.Path(viewer_zip).resolve())


@functools.cache
def _warn_once(viewer_zip: pathlib.Path) -> None:
    try:
        message = _message(viewer_zip)
    # The model must be shown whatever is wrong with a stamp or a note.
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"can't tell whether the viewer {viewer_zip} fits its sources: {exc!r}")
        return
    if message:
        logger.warning(message)
