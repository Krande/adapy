"""Does a CAD kernel read from a STEP file the solids its IFC source holds?

A STEP file can be written without an error and still be wrong: solids that read back as nothing or as loose faces,
some of them missing, a tube with flat sides, a hole left out. :func:`read_back_ifc_to_step` measures the solids of
both files and compares the volume and the centre of mass of each.

- The STEP file is read by the active CAD backend, as any CAD program would.
- What is expected comes from ifcopenshell's own exact shapes of the source, openings cut out. Not from its mesh, in
  which a tube is 0.2 % too small. Solids that the IFC reader unites are united here too. What is no closed solid
  there (surfaces, open bodies, a shape ifcopenshell cannot build) is not compared, but counted, with the reason.
- The verdict is ``passed``, ``failed`` or ``not checked``. It is never ``passed`` when nothing was compared, and
  ``failed`` when the kernel cannot read the STEP file at all.

A kernel repairs some faults as it reads (a solid that is inside out, a turned face), so those are not found. Files of
more than :data:`MAX_SOLIDS` solids are not checked.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field

import numpy as np

#: Relative. The coordinates of a STEP file are rounded to 1e-6 m, which changes the volume of a 10 mm plate by up to
#: 1e-4. A circle drawn as n sides loses 6.6 / n^2 of its area, so up to 250 sides are found.
VOLUME_TOL = 1e-4
#: Half of the last digit of a coordinate, in m. Times the area of a solid it is what rounding can do to its volume, and
#: more than :data:`VOLUME_TOL` for anything thinner than 10 mm.
ROUNDING = 0.5e-6
#: Between the centres of mass, in m: far above any rounding, and below any displacement that matters.
PLACE_TOL = 1e-3

MAX_SOLIDS = 2000
MAX_BYTES = 100_000_000
TIME_LIMIT_S = 120
#: Of this process and the one that reads the files together, in bytes, where the caller has no limit of its own. Twice
#: what 2,000 solids in 97 MB of STEP take, a part of them curved: 1.4 GiB, 1.0 of it to read them.
MEMORY_LIMIT = 3 * 1024**3
_WATCH_S = 0.1

PASSED, FAILED, NOT_CHECKED = "passed", "failed", "not checked"
_MARKER, _STAGE = "STEP-READ-BACK ", "STEP-READ-BACK-STAGE "


@dataclass
class Solid:
    name: str
    volume: float  # m3
    centre: tuple[float, float, float]  # of mass, m
    area: float = 0.0  # m2, measured of what is expected only


@dataclass
class ReadBack:
    """The verdict on one STEP file. ``compared`` of ``total`` solids of the source were held against it."""

    verdict: str
    compared: int = 0
    total: int = 0
    reasons: list[str] = field(default_factory=list)  # of a failure, or why it was not checked
    notes: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        shown = self.reasons[:5] + ([f"and {len(self.reasons) - 5} more"] if len(self.reasons) > 5 else [])
        text = f"{self.verdict} ({self.compared} of {self.total} solids compared)"
        return "; ".join([text + (": " if shown else "") + "; ".join(shown), *self.notes])


# -- the solids of either file ----------------------------------------------------------------------- #
def _measured(backend, solid, name: str) -> Solid:
    return Solid(name, float(backend.volume(solid)), tuple(float(c) for c in backend.center_of_mass(solid)))


def _distance(a: Solid, b: Solid) -> float:
    return float(np.linalg.norm(np.subtract(a.centre, b.centre)))


def _same_solid(a: Solid, b: Solid) -> bool:
    return _distance(a, b) < 1e-6 and abs(a.volume - b.volume) <= 1e-9 * abs(a.volume)


def solids_of_step(path: str | os.PathLike) -> tuple[list[Solid], dict[str, list[str]], list[str]]:
    """The solids a CAD kernel reads from a STEP file, what the products without a solid are instead, by name, each once
    for every shell, and notes.

    After a product the reader lists its coloured parts once more, without a name. A part has the identity of what it
    is a part of, but not in a product that is placed: there its size and place tell, which a nameless copy of the part
    would share. So that is noted. What has a name is a product."""
    from ada.cad import active_backend

    backend = active_backend()
    solids: list[Solid] = []
    others: dict[str, list[str]] = {}
    product, parts, unsure = None, [], 0  # the last one with a solid; of several solids, their identities and sizes
    for item in backend.read_step_shapes(pathlib.Path(path).read_bytes(), "M"):
        handles = backend.solids(item.shape)
        if not handles:
            faces = backend.faces(item.shape)
            if not item.name or backend.shape_type(item.shape) == "face":
                continue
            if faces and product is not None:
                known = {backend.face_id(f) for f in backend.faces(product)} - {None}
                if all(backend.face_id(f) in known for f in faces):
                    continue
            why = ["loose faces, not a solid"] * max(len(backend.shells(item.shape)), 1) if faces else ["empty"]
            others.setdefault(item.name, []).extend(why)
            continue
        found = [(backend.face_id(s), _measured(backend, s, item.name)) for s in handles]
        if not item.name and parts:
            if all(i is not None and any(i == j for j, _ in parts) for i, _ in found):
                continue
            if all(any(_same_solid(s, p) for _, p in parts) for _, s in found):
                unsure += len(found)
                continue
        solids += [s for _, s in found]
        product, parts = item.shape, found if backend.shape_type(item.shape) != "solid" else []
    notes = [f"{unsure} without a name taken for parts of the product before them, not for copies"] if unsure else []
    return solids, others, notes


def _as_the_reader_cuts(ifc_file) -> None:
    """Make circles of the openings that the IFC reader takes for circles, such as those drawn as polygons. It does not
    where it has the element's body made with the openings cut out, as they are drawn."""
    from ada.cadit.ifc.read.read_openings import circle_read_for
    from ada.cadit.ifc.read.read_shapes import python_geometries

    for rel in ifc_file.by_type("IfcRelVoidsElement"):
        opening, element = rel.RelatedOpeningElement, rel.RelatingBuildingElement
        circles = []
        for rep in opening.Representation.Representations if opening.Representation else ():
            for item in rep.Items:
                if item.is_a() != "IfcExtrudedAreaSolid" or item.SweptArea.is_a("IfcCircleProfileDef"):
                    continue
                if circle := circle_read_for(item.SweptArea):
                    circles.append((item, circle))
        try:
            if not circles or not python_geometries(element):
                continue
        except Exception:  # noqa: BLE001 - the element is not read either, and found to be missing
            continue
        for item, circle in circles:
            centre = ifc_file.create_entity("IfcCartesianPoint", circle.centre)
            at = ifc_file.create_entity("IfcAxis2Placement2D", centre)
            item.SweptArea = ifc_file.create_entity("IfcCircleProfileDef", "AREA", None, at, circle.radius)


def _united(backend, product, solids: list) -> list | None:
    """The ``(solid, handle)`` of a product, united where the IFC reader unites them, or None where that fails."""
    from ada.cadit.ifc.read.read_shapes import reads_as_union
    from ada.geom.booleans import BoolOpEnum

    try:
        if not reads_as_union(product):
            return solids
    except Exception:  # noqa: BLE001 - the product is not read either, and found to be missing
        return solids
    try:
        body = solids[0][1]
        for _, handle in solids[1:]:
            body = backend.boolean(BoolOpEnum.UNION, body, handle)
        name, made = solids[0][0].name, []
        for handle in backend.solids(body):
            made.append((_measured(backend, handle, name), handle))
            made[-1][0].area = float(backend.area(handle))
    except Exception:  # noqa: BLE001 - whatever a CAD kernel raises
        return None
    return made or None


def _in_3d(representation) -> bool:
    context = representation.ContextOfItems
    while context.is_a("IfcGeometricRepresentationSubContext"):  # its type and dimension are those of its parent
        context = context.ParentContext
    plan = (context.ContextType or "").lower() == "plan" or getattr(context, "CoordinateSpaceDimension", None) == 2
    return not plan and not (representation.RepresentationType or "").endswith("2D")


def _bodies(product) -> list:
    """The body representations of a product: the IFC reader takes the items of all of them. Not the drawn ones, which
    have no solid, unless there are no others."""
    reps = product.Representation.Representations if product.Representation else ()
    bodies = [r for r in reps if r.RepresentationIdentifier == "Body" and r.Items]
    return [r for r in bodies if _in_3d(r)] or bodies


def _products(ifc_file) -> list:
    """The products whose bodies are compared, and count towards the limit: all with a shape but the openings."""
    products = ifc_file.by_type("IfcProduct")
    return [p for p in products if p.Representation and not p.is_a("IfcFeatureElementSubtraction")]


def solids_of_ifc(ifc_file) -> tuple[list[Solid], Counter]:
    """The solids of an opened IFC file (changed by this) that a conversion writes, and how many bodies are not
    compared, by reason.

    The conversion writes the body of every product but the openings, spaces and annotations included."""
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.util.element

    from ada.cad import active_backend
    from ada.cadit.ifc.read.reader_utils import resolve_name
    from ada.cadit.step.ifc_to_step_check import _is_solid

    backend = active_backend()
    settings = ifcopenshell.geom.settings()
    settings.set("iterator-output", ifcopenshell.ifcopenshell_wrapper.NATIVE)
    settings.set("use-world-coords", True)
    settings.set("reorient-shells", True)  # sews the faces of a closed shell to a solid

    _as_the_reader_cuts(ifc_file)
    solids: list[Solid] = []
    skipped: Counter = Counter()
    for product in _products(ifc_file):
        if not (bodies := _bodies(product)):
            skipped["no body, only other representations"] += 1
            continue
        name = product.Name or resolve_name(ifcopenshell.util.element.get_psets(product), product)
        of_product: list[tuple] = []  # each solid and its handle
        left_out = skipped.total()
        for body in bodies:
            of_body = []
            ifcopenshell.get_log()  # empties it
            try:
                shape = ifcopenshell.geom.create_shape(settings, product, body, geometry_library="opencascade").geometry
                items = [(shape.item_id(i), shape.item(i).serialize()) for i in range(shape.size())]
            except Exception:  # noqa: BLE001 - ifcopenshell has no exact shape of some bodies, such as a cone
                items = []
            if not items or "[error]" in ifcopenshell.get_log():
                skipped["ifcopenshell cannot build it"] += 1
                continue
            for item_id, brep in items:
                if not _is_solid(ifc_file.by_id(item_id)):
                    skipped["a surface, or not stated to be closed"] += 1
                    continue
                handles = backend.solids(backend.deserialize_brep(brep))
                found = [_measured(backend, s, name) for s in handles]
                if not found or any(s.volume <= 0 for s in found):
                    skipped["no closed solid in ifcopenshell"] += 1
                    continue
                for solid, handle in zip(found, handles):
                    solid.area = float(backend.area(handle))
                of_body += zip(found, handles)
            # The same solid in two representations is one.
            of_product += [(s, h) for s, h in of_body if not any(_same_solid(s, other) for other, _ in of_product)]
        if len(of_product) > 1 and (united := _united(backend, product, of_product)) is not of_product:
            if united is None or skipped.total() > left_out:
                skipped["part of a union that cannot be built here"] += len(of_product)
                continue
            of_product = united
        solids += [s for s, _ in of_product]
    return solids, skipped


# -- one against the other --------------------------------------------------------------------------- #
def _volume_tol(want: Solid) -> float:
    return max(VOLUME_TOL * want.volume, ROUNDING * want.area)


def _together(solids: list[Solid]) -> Solid:
    volume = sum(s.volume for s in solids)
    centre = np.sum([np.multiply(s.centre, s.volume) for s in solids], axis=0) / (volume or 1.0)
    return Solid(solids[0].name, volume, tuple(centre), sum(s.area for s in solids))


def _same_volume(want: Solid, got: Solid) -> bool:
    return abs(got.volume - want.volume) <= _volume_tol(want)


def _same_place(want: Solid, got: Solid) -> bool:
    return _distance(want, got) <= PLACE_TOL


def _deviation(want: Solid, got: Solid) -> str:
    if got.volume <= 1e-12 * want.volume:  # 1e-9 is a file in mm read as one in m
        return "empty"
    said = []
    if not _same_volume(want, got):
        said.append(
            f"volume off by {got.volume / want.volume - 1:+.3%} ({got.volume:.6g} instead of {want.volume:.6g} m3)"
        )
        scale = (got.volume / want.volume) ** (1 / 3)
        for unit in (10.0, 100.0, 1000.0, 25.4, 304.8):
            if min(abs(scale / unit - 1), abs(scale * unit - 1)) < 1e-3:
                said.append(f"as if its length unit were wrong by a factor of {unit:g}")
    if not _same_place(want, got):
        said.append(f"centre off by {_distance(want, got):.4g} m")
    return ", ".join(said)


def _pair_alike(wants: list[Solid], gots: list[Solid], last_two: bool = True) -> tuple[list, list, list]:
    """Pairs of the same place, then of the same volume, where only one of either side fits, and with ``last_two`` the
    only two left. Returns them and what is left of both sides."""
    pairs = []
    for by_place in (True, False):
        if not wants or not gots:
            break
        centres, volumes = np.array([s.centre for s in gots]), np.array([s.volume for s in gots])
        fits = np.array(
            [
                (
                    np.linalg.norm(centres - w.centre, axis=1) <= PLACE_TOL
                    if by_place
                    else np.abs(volumes - w.volume) <= _volume_tol(w)
                )
                for w in wants
            ]
        )
        found = np.argwhere(fits & (fits.sum(axis=0) == 1) & (fits.sum(axis=1, keepdims=True) == 1))
        pairs += [(wants[i], gots[j]) for i, j in found]
        rows, columns = set(found[:, 0]), set(found[:, 1])
        wants = [w for i, w in enumerate(wants) if i not in rows]
        gots = [g for j, g in enumerate(gots) if j not in columns]
    if last_two and len(wants) == len(gots) == 1:
        return [*pairs, (wants[0], gots[0])], [], []
    return pairs, wants, gots


def compare(
    expected: list[Solid], found: list[Solid], others: dict[str, list[str]] | None = None, all_known: bool = False
) -> tuple[list, list]:
    """``(faults, notes)`` of the solids ``found`` in a STEP file against those ``expected`` in it, paired one to one:
    by name, size and place, then by size and place, and what is left by what still agrees. Never by order.

    ``all_known``: ``expected`` is all the source holds, so a solid that fits none of them is a fault and not a note;
    but not beside a group compared as a whole, to which it may belong."""
    faults, notes = [], []
    grouped = False
    left, free = list(expected), list(found)

    volumes, centres = np.array([s.volume for s in found]), np.array([s.centre for s in found]).reshape(-1, 3)
    names, is_free = np.array([s.name for s in found], dtype=object), np.ones(len(found), dtype=bool)
    for by_name in (True, False):
        unpaired = []
        for want in left:
            far = np.linalg.norm(centres - want.centre, axis=1)
            fits = is_free & (np.abs(volumes - want.volume) <= _volume_tol(want)) & (far <= PLACE_TOL)
            if by_name:
                fits &= names == want.name
            if fits.any():
                is_free[np.argmin(np.where(fits, far, np.inf))] = False
            else:
                unpaired.append(want)
        left = unpaired
    free = [s for s, still in zip(found, is_free) if still]

    # What is left of one name: pairs, or a group in which nothing says which is which.
    groups = defaultdict(list)
    for want in left:
        groups[want.name].append(want)
    nameless = []
    for name, wants in groups.items():
        gots = [s for s in free if s.name == name]
        free = [s for s in free if s.name != name]
        if gots and len(gots) != len(wants):
            want, got = _together(wants), _together(gots)
            if _same_volume(want, got) and _same_place(want, got):  # touching solids written as one, or one as several
                notes.append(f"{len(wants)} solids {name!r} compared as a group, read back as {len(gots)}")
                grouped = True
                continue
        pairs, wants, gots = _pair_alike(wants, gots)
        faults += [f"{name!r}: {_deviation(want, got)}" for want, got in pairs]
        if wants and gots:
            said = _deviation(_together(wants), _together(gots)) or "the same together, but not one by one"
            faults.append(f"{name!r}: {len(gots)} instead of {len(wants)} solids, compared as a group: {said}")
            grouped = True
        else:
            nameless += wants
            free += gots

    # The reader does not always give a solid the name of its product.
    alike, nameless, free = _pair_alike(nameless, free, last_two=False)
    unread = {name: list(reasons) for name, reasons in (others or {}).items()}  # each explains one solid
    left = []
    for want in nameless:
        if unread.get(want.name):
            faults.append(f"{want.name!r}: {unread[want.name].pop(0)}")
        else:
            left.append(want)
    pairs, nameless, free = _pair_alike(left, free)
    faults += [f"{want.name!r} (read back as {got.name!r}): {_deviation(want, got)}" for want, got in alike + pairs]
    faults += [f"{want.name!r}: missing" for want in nameless]

    extra = 0
    for got in free:
        if any(_same_volume(want, got) and _same_place(want, got) for want in expected):
            faults.append(f"{got.name!r}: written twice")
        elif all_known and not grouped:
            faults.append(f"{got.name!r}: not in the source ({got.volume:.6g} m3)")
        else:
            extra += 1
    if extra:
        notes.append(f"{extra} more in the STEP file, not compared")
    return faults, notes


def _says_nothing_of_the_file(error: Exception, path) -> bool:
    """Whether an error raised while a STEP file was read is not the file's: memory, disk, or the installation."""
    if isinstance(error, (MemoryError, ImportError, OSError, NotImplementedError, AttributeError, TypeError)):
        return True
    if any(text in str(error) for text in ("filesystem error", "bad_alloc", "OutOfMemory")):
        return True
    # The kernel reads a temporary copy, and calls one that was cut short unreadable.
    return shutil.disk_usage(tempfile.gettempdir()).free < os.path.getsize(path)


def _too_large(size: int, solids: int) -> str:
    if size > MAX_BYTES:
        return f"a file of more than {MAX_BYTES / 1e6:.0f} MB; large files are not read"
    return f"{solids} solids; files of more than {MAX_SOLIDS} are not read" if solids > MAX_SOLIDS else ""


def check(ifc_path: str | os.PathLike, step_path: str | os.PathLike, on_stage=lambda stage: None) -> ReadBack:
    """Compare the STEP file with the IFC file it was made from, in this process and without a limit.

    The STEP file is read first: one the kernel cannot read is a failure, whatever the source is like."""
    from ada.cad import active_backend
    from ada.cadit.ifc.store import open_ifc_file
    from ada.cadit.step.ifc_to_step_check import step_content

    active_backend()  # an error here is of neither file
    on_stage("reading the STEP file")
    try:
        size = os.path.getsize(step_path)
        try:
            stated = step_content(step_path).solids if size <= MAX_BYTES else 0
        except ValueError:  # no number where one should be: the kernel decides
            stated = 0
        if why := _too_large(size, stated):
            return ReadBack(NOT_CHECKED, reasons=[why])
        found, others, notes = solids_of_step(step_path)
    except Exception as error:  # noqa: BLE001 - whatever a CAD kernel raises
        if _says_nothing_of_the_file(error, step_path):
            return ReadBack(NOT_CHECKED, reasons=[f"reading the STEP file: {type(error).__name__}: {error}"])
        return ReadBack(FAILED, reasons=[f"the CAD kernel cannot read the file: {error}"])
    if stated > len(found):
        notes.append(f"the STEP file states {stated} solids, {len(found)} were read")

    on_stage("reading the IFC file")
    try:
        size = os.path.getsize(ifc_path)
        ifc_file = open_ifc_file(ifc_path) if size <= MAX_BYTES else None
        items = sum(len(r.Items) for p in _products(ifc_file) for r in _bodies(p)) if ifc_file else 0
        if why := _too_large(size, items):
            return ReadBack(NOT_CHECKED, reasons=[why])
        expected, skipped = solids_of_ifc(ifc_file)
    except Exception as error:  # noqa: BLE001 - says nothing of the STEP file
        return ReadBack(NOT_CHECKED, reasons=[f"reading the IFC file: {type(error).__name__}: {error}"])

    on_stage("comparing them")
    total = len(expected) + sum(skipped.values())
    notes += [f"{n} not compared: {why}" for why, n in skipped.items()]
    if not expected:
        return ReadBack(NOT_CHECKED, 0, total, ["the source has no solid to compare"], notes)
    faults, said = compare(expected, found, others, all_known=not skipped)
    return ReadBack(FAILED if faults else PASSED, len(expected), total, faults, said + notes)


def _memory_of(pid: int | str) -> int:
    """The memory of a process in bytes that the system cannot take back by itself; 0 where /proc does not tell."""
    try:
        status = pathlib.Path(f"/proc/{pid}/status").read_text()
    except OSError:  # it has ended, or there is no /proc
        return 0
    return sum(int(line.split()[1]) * 1024 for line in status.splitlines() if line.startswith(("RssAnon", "RssShmem")))


def _run_watched(command: list[str], env: dict, time_limit_s: float, memory_limit: int) -> tuple[str, int, str, str]:
    """``(why it was ended, exit code, stdout, stderr)`` of a command that is ended at either limit."""
    why, end = "", time.monotonic() + time_limit_s
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env)
        try:
            while process.poll() is None and not why:
                left = memory_limit - _memory_of("self")
                if _memory_of(process.pid) > left:
                    why = f"needs more than {max(left, 0) / 1e6:.0f} MB"
                elif time.monotonic() >= end:
                    why = f"not finished in {time_limit_s:.4g} s"
                else:
                    time.sleep(min(_WATCH_S, max(end - time.monotonic(), 0)))
        finally:  # also when this process is interrupted
            process.kill()
            process.wait()
        texts = []
        for stream in (out, err):
            stream.seek(0)
            texts.append(stream.read().decode(errors="replace"))
    return why, process.returncode, *texts


def read_back_ifc_to_step(
    ifc_path, step_path, time_limit_s: float = TIME_LIMIT_S, memory_limit: int | None = None
) -> ReadBack:
    """:func:`check` in a process of its own, which stays in the process group of this one. A crash of a CAD kernel, or
    the end of the time or of the memory, is ``not checked``.

    ``memory_limit``: bytes, for this process and that one together (default :data:`MEMORY_LIMIT`). It is not watched
    where there is no /proc."""
    command = [sys.executable, "-m", "ada.cadit.step.read_back", str(ifc_path), str(step_path)]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    why, code, out, err = _run_watched(command, env, time_limit_s, memory_limit or MEMORY_LIMIT)
    lines = out.splitlines()
    stage = next((line[len(_STAGE) :] for line in reversed(lines) if line.startswith(_STAGE)), "starting")
    if why:
        return ReadBack(NOT_CHECKED, reasons=[f"{why}, while {stage}"])
    for line in lines:
        if line.startswith(_MARKER):
            return ReadBack(**json.loads(line[len(_MARKER) :]))
    ended = f"signal {-code}" if code < 0 else f"exit code {code}"
    last = (err.strip().splitlines() or ["no message"])[-1][:200]
    return ReadBack(NOT_CHECKED, reasons=[f"the check ended with {ended}, while {stage}: {last}"])


def _main(ifc_path: str, step_path: str) -> None:
    result = check(ifc_path, step_path, on_stage=lambda stage: print("\n" + _STAGE + stage, flush=True))
    print("\n" + _MARKER + json.dumps(asdict(result)), flush=True)


if __name__ == "__main__":
    _main(*sys.argv[1:3])
