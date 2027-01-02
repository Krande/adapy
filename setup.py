"""The package is declared in pyproject.toml. This adds two things about the viewer, src/ada/visit/rendering/
resources/index.zip, which is a build product.

Sources without it give no wheel and no sdist: setuptools would leave the file out without a word, and the package
would install and only fail in ``show()``. ADA_BUILD_WITHOUT_VIEWER=1 builds one all the same. An editable install
needs no viewer: it uses the checkout's, whenever that is built.

A package built from sources whose viewer is older than their src/frontend says so, in a note beside the viewer
that ``show()`` reads (ada/visit/rendering/viewer_age.py). An installed package has no src/frontend to compare with.

An sdist has none either, so it carries the note to the wheel built from it. A viewer that fits gives no note,
and a comparison that fails gives a line in the build's output: neither ever fails the build.
"""

import importlib.util
import os
import pathlib

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist
from setuptools.errors import SetupError

ROOT = pathlib.Path(__file__).resolve().parent
RESOURCES = "ada/visit/rendering/resources"
VIEWER = "index.zip"
NOTE = "index.zip.outdated"
WITHOUT_VIEWER = "ADA_BUILD_WITHOUT_VIEWER"


def need_viewer() -> None:
    if (ROOT / "src" / RESOURCES / VIEWER).is_file():
        return
    if os.environ.get(WITHOUT_VIEWER) == "1":
        print(f"warning: this package has no viewer, as {WITHOUT_VIEWER}=1 allows; show() fails in it")
        return
    raise SetupError(
        f"src/{RESOURCES}/index.zip is missing, so the package would have no viewer. Build it with `pixi run -e "
        f"frontend wbuild`, or set {WITHOUT_VIEWER}=1 to build a package in which show() fails."
    )


def drop_earlier_viewer(folder: pathlib.Path) -> None:
    """Before the files are copied. setuptools packs all that an earlier build left in the build folder, and copies a
    file only if it is newer than the one there, which a viewer that was downloaded or restored need not be."""
    for name in (VIEWER, f"{VIEWER}.inputs", NOTE):
        (folder / name).unlink(missing_ok=True)


def _note() -> str:
    """What the note says; "" when the viewer fits."""
    script = ROOT / "scripts" / "packaging" / "bundle_inputs.py"
    if not script.is_file():
        carried = ROOT / "src" / RESOURCES / NOTE
        return carried.read_text(encoding="utf-8") if carried.is_file() else ""
    spec = importlib.util.spec_from_file_location("_adapy_bundle_inputs", script)
    bundle_inputs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bundle_inputs)
    moved = len(bundle_inputs.moved_since_built(ROOT))
    return f"{moved} of the files it is built from changed since" if moved else ""


def put_note(folder: pathlib.Path) -> None:
    if not folder.is_dir():
        return
    try:
        (folder / NOTE).unlink(missing_ok=True)
        note = _note() if (folder / VIEWER).is_file() else ""
        if note:
            (folder / NOTE).write_text(note, encoding="utf-8")
            print(f"warning: the viewer in this package is older than src/frontend: {note}")
    # The note only informs; no fault in it may cost anybody the package.
    except Exception as exc:  # noqa: BLE001
        print(f"warning: can't tell whether the viewer in this package fits src/frontend: {exc!r}")


class BuildPy(build_py):
    def run(self):
        if not self.editable_mode:  # an editable install uses the checkout's viewer, and compares there
            need_viewer()
            drop_earlier_viewer(pathlib.Path(self.build_lib) / RESOURCES)
        super().run()
        if not self.editable_mode:
            put_note(pathlib.Path(self.build_lib) / RESOURCES)


class Sdist(sdist):
    def run(self):
        need_viewer()
        super().run()

    def make_release_tree(self, base_dir, files):
        drop_earlier_viewer(pathlib.Path(base_dir) / "src" / RESOURCES)
        super().make_release_tree(base_dir, files)
        put_note(pathlib.Path(base_dir) / "src" / RESOURCES)


setup(cmdclass={"build_py": BuildPy, "sdist": Sdist})
