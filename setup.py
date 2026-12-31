"""The package is declared in pyproject.toml. This adds one thing: a package built from sources whose viewer is
older than their src/frontend says so, in a note beside the viewer that ``show()`` reads
(ada/visit/rendering/viewer_age.py). An installed package has no src/frontend to compare with.

An sdist has none either, so it carries the note to the wheel built from it. A viewer that fits gives no note,
and a comparison that fails gives a line in the build's output: neither ever fails the build.
"""

import importlib.util
import pathlib

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist

ROOT = pathlib.Path(__file__).resolve().parent
RESOURCES = "ada/visit/rendering/resources"
NOTE = "index.zip.outdated"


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
        # build/lib may still hold the note of an earlier build.
        (folder / NOTE).unlink(missing_ok=True)
        note = _note()
        if note:
            (folder / NOTE).write_text(note, encoding="utf-8")
            print(f"warning: the viewer in this package is older than src/frontend: {note}")
    # The note only informs; no fault in it may cost anybody the package.
    except Exception as exc:  # noqa: BLE001
        print(f"warning: can't tell whether the viewer in this package fits src/frontend: {exc!r}")


class BuildPy(build_py):
    def run(self):
        super().run()
        if not self.editable_mode:  # an editable install compares in the checkout
            put_note(pathlib.Path(self.build_lib) / RESOURCES)


class Sdist(sdist):
    def make_release_tree(self, base_dir, files):
        super().make_release_tree(base_dir, files)
        put_note(pathlib.Path(base_dir) / "src" / RESOURCES)


setup(cmdclass={"build_py": BuildPy, "sdist": Sdist})
