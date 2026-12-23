"""Write a Sesam GeniE workspace file (``.gnx``).

A ``.gnx`` is what GeniE saves a workspace as — the file the OS associates
with GeniE, so double-clicking one opens the model directly, where a plain
concept XML must be imported into a workspace by hand. It is a zip of six
members:

======================  ===========================================================
``modelData.xml``       the concept model — the same ``DNV_structure_concept_protocol``
                        document ``to_genie_xml`` writes, EXCEPT the ACIS body is
                        not embedded: every ``<flat_plate>`` keeps its
                        ``<sat_reference>`` face names and the body lives beside it
``acisGeometry.sat``    that ACIS body, as SAT text (an empty-body SAT when the
                        model has no sheet geometry)
``acisFaceFacets.bin``  GeniE's facet cache for the body; four zero bytes when
                        empty, and GeniE re-facets a body whose cache is empty
``modelData.js``        the journal — comment lines saying which GeniE started and
                        ended the session
``assemblyType.txt``    ``0`` (single assembly)
``lastUsedLicenseFileName.txt``  ``GENIE``
======================  ===========================================================

Two entry points: :func:`write_gnx` builds the workspace from a
:class:`~ada.Part` (the SAT body from the same face engine ``to_genie_xml``
uses, so the plate faces GeniE reads are the ones the concept XML names), and
:func:`gnx_from_genie_xml` repacks an existing concept XML — one carrying an
embedded SAT sequence, such as the streaming FEM-to-XML writer's — into a
workspace by lifting the body out into its own member.
"""

from __future__ import annotations

import datetime
import io
import pathlib
import xml.etree.ElementTree as ET
import zipfile
from typing import TYPE_CHECKING, Callable
from xml.parsers import expat

from ada.cadit.sat.exceptions import ACISBinaryBodyError
from ada.cadit.sat.sab import (
    GNX_BINARY_BODY,
    GNX_TEXT_BODY,
    SAB_SIGNATURE,
    is_sab,
    sat_text_of_body,
)

from ..sat_helpers import join_sat_bodies, xml_elem_to_sat_text
from ..xml_parse import genie_xml_root_from_bytes, read_genie_xml_root

if TYPE_CHECKING:
    from ada import Part

GNX_LICENSE_FILE = "GENIE"
GNX_ASSEMBLY_TYPE = "0"

#: GeniE's compatibility option for the body format, as ``modelData.xml`` names it.
WRITE_BINARY_OPTION = "WriteACISBinaryFile"

#: What GeniE writes for a workspace with no sheet geometry: the ACIS header
#: and a single empty body. Byte-for-byte the shape of the real file's member,
#: down to the CRLF line ends.
_EMPTY_SAT = (
    "2000 0 1 0           \r\n"
    "18 SESAM - gmGeometry 14 ACIS 33.0.1 NT 24 {stamp} \r\n"
    "1000 9.9999999999999995e-07 1e-10 \r\n"
    "-0 body $-1 -1 -1 $-1 $-1 $-1 $-1 F #\r\n"
    "End-of-ACIS-data "
)


def _stamp(now: datetime.datetime | None = None) -> str:
    # ACIS header timestamp shape: "Mon Mar 02 13:54:43 2026".
    now = now or datetime.datetime.now()
    return now.strftime("%a %b %d %H:%M:%S %Y")


def _journal(now: datetime.datetime | None = None) -> str:
    now = now or datetime.datetime.now()
    when = now.strftime("%d-%b-%Y %H:%M:%S")
    from ada import __version__

    return f"// ada-py {__version__} wrote this workspace {when}\r\n"


def _strip_embedded_sat(root: ET.Element) -> str | None:
    """Remove ``<geometry>`` blocks carrying an embedded SAT from the tree and
    return the concatenated SAT text they held (None when there were none).

    Per-plate ``<geometry><sheet><sat_reference>`` blocks are NOT geometry
    carriers and stay: they are the face names the body is read by.
    """

    sat_parts: list[str] = []
    for parent in root.iter():
        for geom in list(parent.findall("geometry")):
            carriers = geom.findall("sat_embedded") + geom.findall("sat_embedded_sequence")
            if not carriers:
                continue
            for el in carriers:
                sat_parts.append(xml_elem_to_sat_text(el))
            parent.remove(geom)
    if not sat_parts:
        return None
    return "".join(sat_parts)


def _body_member(gnx_path: pathlib.Path, sat_text: str, binary_acis: bool) -> tuple[str, bytes | str]:
    """The body member's name and content: the SAT text, or that text packed to SAB.

    GeniE V9.3 decides the format by the member name alone (measured), so the binary body must be
    ``acisGeometry.sab``. A body holding something the packer was not verified on is refused
    rather than written approximately.
    """
    if not binary_acis:
        return GNX_TEXT_BODY, sat_text
    from ada.cadit.sat.sab_codec import SabUnsupported, pack

    try:
        return GNX_BINARY_BODY, pack(sat_text)
    except SabUnsupported as e:
        raise ACISBinaryBodyError(
            f"{gnx_path.name}: the ACIS body cannot be written as binary SAB: {e}. "
            f"Write the workspace with binary_acis=False (text SAT, which every GeniE version reads)."
        ) from e


def _set_binary_option(root: ET.Element, binary_acis: bool) -> None:
    """Make the workspace XML say which body format it carries.

    GeniE keeps the choice as ``<option value=".." option="WriteACISBinaryFile" />`` under
    ``model/rules/compatibility/compatibility_options`` (twice in its own saves). An option
    already there -- a GeniE export being repacked -- is set to match the body written. Where
    there is none, one is added only for a binary body, so the text workspace is what it
    always was.
    """
    model = root.find("./model")
    if model is None:
        return
    value = "true" if binary_acis else "false"
    blocks = model.findall("./rules/compatibility/compatibility_options")
    for block in blocks:
        options = [o for o in block.findall("option") if o.get("option") == WRITE_BINARY_OPTION]
        for option in options:
            option.set("value", value)
        if not options:
            ET.SubElement(block, "option", {"value": value, "option": WRITE_BINARY_OPTION})
    if blocks or not binary_acis:
        return
    rules = model.find("./rules")
    if rules is None:
        rules = ET.Element("rules")
        # GeniE's own order: units, structure_domain, utilities, rules, ...
        after = [i for i, el in enumerate(model) if el.tag in ("units", "structure_domain", "utilities")]
        model.insert(after[-1] + 1 if after else 0, rules)
    compatibility = rules.find("./compatibility")
    if compatibility is None:
        compatibility = ET.SubElement(rules, "compatibility", {"user_defined_compatibility": "false"})
    block = ET.SubElement(compatibility, "compatibility_options")
    ET.SubElement(block, "option", {"value": value, "option": WRITE_BINARY_OPTION})


def _write_workspace_zip(gnx_path: pathlib.Path, xml_text: str, sat_text: str, binary_acis: bool = False) -> None:
    body_name, body = _body_member(gnx_path, sat_text, binary_acis)
    gnx_path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now()
    with zipfile.ZipFile(gnx_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("lastUsedLicenseFileName.txt", GNX_LICENSE_FILE)
        z.writestr("modelData.js", _journal(now))
        z.writestr(body_name, body)
        # An empty facet cache: GeniE re-facets the body on load.
        z.writestr("acisFaceFacets.bin", b"\x00\x00\x00\x00")
        z.writestr("assemblyType.txt", GNX_ASSEMBLY_TYPE)
        z.writestr("modelData.xml", xml_text)


def _as_declared_ascii(xml_text: str) -> str:
    """Fold any non-ASCII character to a numeric character reference.

    Both members written below declare ``encoding="ASCII"``, because that is what
    GeniE declares. A model carrying ``§`` or ``Ø`` in a name would make that
    declaration a lie — the very defect ``read_genie_xml_root`` exists to recover
    from, and one GeniE itself chokes on. ``&#167;`` is plain ASCII on the wire and
    resolves back to the same character in any XML parser, so the declaration stays
    true without changing what the model says.
    """
    return xml_text.encode("ascii", errors="xmlcharrefreplace").decode("ascii")


def _finish_root(root: ET.Element, workspace_name: str) -> str:
    model = root.find("./model")
    if model is not None:
        # The workspace's model name is the workspace's own name — what the
        # title bar shows, and what GeniE would have set on save.
        model.set("name", workspace_name)
    body = _as_declared_ascii(ET.tostring(root, encoding="unicode"))
    return '<?xml version="1.0" encoding="ASCII"?>\n' + body


def write_gnx(
    part: "Part",
    gnx_file: str | pathlib.Path,
    writer_postprocessor: Callable[[ET.Element, "Part"], None] | None = None,
    binary_acis: bool = False,
) -> pathlib.Path:
    """Write ``part`` as a GeniE workspace.

    The concept model is the same one ``to_genie_xml(embed_sat=True)`` writes;
    the ACIS body goes into its own member instead of the XML. A model with no
    sheet geometry (beams only) gets GeniE's empty-body SAT.

    ``binary_acis`` writes the body as ``acisGeometry.sab`` (Standard ACIS
    Binary, what GeniE V9.3 writes with "Write ACIS files in binary format" on)
    and sets that option in the XML. Off by default: GeniE before V9.3 opens a
    binary workspace as an empty model without a message (measured on V8.13-02).
    """

    from .write_xml import build_xml_tree

    gnx_path = pathlib.Path(gnx_file)
    tree, sw = build_xml_tree(part, embed_sat=True, writer_postprocessor=writer_postprocessor)
    root = tree.getroot()
    if sw is not None and not sw.is_empty:
        sat_text = sw.to_str().replace("\r\n", "\n").replace("\n", "\r\n")
    else:
        sat_text = _EMPTY_SAT.format(stamp=_stamp())
    _set_binary_option(root, binary_acis)
    xml_text = _finish_root(root, gnx_path.stem)
    _write_workspace_zip(gnx_path, xml_text, sat_text, binary_acis)
    return gnx_path


def gnx_from_genie_xml(
    xml_file: str | pathlib.Path, gnx_file: str | pathlib.Path | None = None, binary_acis: bool = False
) -> pathlib.Path:
    """Repack a concept XML on disk into a workspace.

    An embedded SAT sequence (the streaming FEM-to-XML writer's output, or a
    GeniE export with "embed geometry") is lifted into ``acisGeometry.sat``. A
    plain-polygon XML has no body to lift; it is written with the empty-body
    SAT and GeniE builds the ACIS from the polygons on load, exactly as it does
    when importing that XML by hand.

    ``binary_acis`` as for :func:`write_gnx`.
    """

    xml_path = pathlib.Path(xml_file)
    gnx_path = pathlib.Path(gnx_file) if gnx_file is not None else xml_path.with_suffix(".gnx")
    root = read_genie_xml_root(xml_path)
    sat_text = _strip_embedded_sat(root)
    if sat_text:
        sat_text = sat_text.replace("\r\n", "\n").replace("\n", "\r\n")
    else:
        sat_text = _EMPTY_SAT.format(stamp=_stamp())
    _set_binary_option(root, binary_acis)
    xml_text = _finish_root(root, gnx_path.stem)
    _write_workspace_zip(gnx_path, xml_text, sat_text, binary_acis)
    return gnx_path


def genie_xml_from_gnx(gnx_file: str | pathlib.Path, xml_file: str | pathlib.Path | None = None) -> pathlib.Path:
    """Unpack a workspace into a self-contained concept XML.

    The inverse of :func:`gnx_from_genie_xml`: ``modelData.xml`` with the body
    from ``acisGeometry.sat`` embedded back in as a ``sat_embedded_sequence``,
    which is the form the concept-XML reader (``ada.from_genie_xml``) expects.
    An empty body (no sheet geometry) is not embedded at all — the XML then
    reads exactly like a beams-only export.
    """

    from .write_sat_embedded import (
        embed_sat_geometry,
        sat_to_base64_segments,
        splice_cdata_segments,
    )

    gnx_path = pathlib.Path(gnx_file)
    xml_path = pathlib.Path(xml_file) if xml_file is not None else gnx_path.with_suffix(".xml")
    with zipfile.ZipFile(gnx_path) as z:
        names = set(z.namelist())
        if "modelData.xml" not in names:
            raise ValueError(f"{gnx_path.name}: not a Genie workspace (no modelData.xml member)")
        xml_bytes = z.read("modelData.xml")
        sat_text = _read_text_body(z, names, gnx_path.name)

    root = genie_xml_root_from_bytes(xml_bytes, f"{gnx_path.name}::modelData.xml")
    # Whatever body the XML itself carries wins over the member (a workspace
    # Genie wrote never has both; a repacked one of ours never has the former).
    if _strip_embedded_sat(root) is None and _sat_has_faces(sat_text):
        structure_domain = root.find("./model/structure_domain")
        segments = sat_to_base64_segments(sat_text.replace("\r\n", "\n"))
        embed_sat_geometry(structure_domain, len(segments))
        xml_text = ET.tostring(root, encoding="unicode")
        xml_text = splice_cdata_segments(xml_text, segments)
    else:
        xml_text = ET.tostring(root, encoding="unicode")
    xml_path.parent.mkdir(parents=True, exist_ok=True)
    xml_path.write_text('<?xml version="1.0" encoding="ASCII"?>\n' + _as_declared_ascii(xml_text), encoding="utf-8")
    return xml_path


#: How much of a member is held at a time while it is copied out of the zip.
_COPY_CHARS = 1 << 20

#: What an XML with an ACIS body in it has in it, whichever of the two elements holds it.
_EMBEDDED_SAT_TAG = b"<sat_embedded"


def unpack_gnx_for_reader(gnx_file: str | pathlib.Path, directory: str | pathlib.Path) -> pathlib.Path:
    """Unpack a workspace into ``directory`` as the two files ``GxmlStore`` reads: ``<stem>.xml``, whose path is
    returned, and the text of its ACIS bodies beside it as ``<stem>.sat``.

    The same model as :func:`genie_xml_from_gnx` followed by the reader, without embedding the body in the XML only
    to take it out again: both members are copied through in pieces, where the round trip held the parsed XML, its
    text and the encoded body at once and had the XML parsed three times.

    The bodies come in the order the reader takes them from an XML: first those the XML embeds itself (GeniE keeps
    the surface of a surface load that way), then the workspace's own, unless that has no faces. An XML with a model
    body under ``<geometry>`` goes the long way, which decides between that and the member.
    """
    gnx_path = pathlib.Path(gnx_file)
    xml_path = pathlib.Path(directory) / f"{gnx_path.stem}.xml"
    with zipfile.ZipFile(gnx_path) as z:
        names = set(z.namelist())
        if "modelData.xml" not in names:
            raise ValueError(f"{gnx_path.name}: not a Genie workspace (no modelData.xml member)")
        embedded = _embedded_surfaces(xml_path) if _copy_xml(z, xml_path) else []
        if embedded is not None:
            # After the XML: the reader takes a .sat older than its XML for a stale one and replaces it.
            _write_reader_sat(z, names, gnx_path.name, embedded, xml_path.with_suffix(".sat"))
            return xml_path
    return genie_xml_from_gnx(gnx_path, xml_path)


def _copy_xml(z: zipfile.ZipFile, xml_path: pathlib.Path) -> bool:
    """Copy ``modelData.xml`` to ``xml_path``. Returns whether it may embed an ACIS body: it has the tag's bytes in
    it, or it is in an encoding they cannot be looked for in."""
    keep = len(_EMBEDDED_SAT_TAG) - 1
    tail = b""
    found = False
    with z.open("modelData.xml") as src, open(xml_path, "wb") as dst:
        while chunk := src.read(_COPY_CHARS):
            dst.write(chunk)
            if not found:
                seen = tail + chunk
                found = _EMBEDDED_SAT_TAG in seen or b"\x00" in chunk
                tail = seen[-keep:]
    return found


def _embedded_surfaces(xml_path: pathlib.Path) -> list[ET.Element] | None:
    """The ``<sat_embedded>`` elements of an XML in its own order, read without building its tree. None when it holds
    a model body (one directly under ``<geometry>``) or a ``<sat_embedded_sequence>``, or does not parse as it is."""
    found: list[ET.Element] = []
    path: list[str] = []
    text: list[str] = []
    simple = True

    def start(tag, attrib):
        nonlocal simple
        parent = path[-1] if path else None
        path.append(tag)
        if tag == "sat_embedded_sequence" or parent == "sat_embedded" or (tag, parent) == ("sat_embedded", "geometry"):
            simple = False
        elif tag == "sat_embedded":
            found.append(ET.Element(tag, attrib))
            parser.CharacterDataHandler = text.append

    def end(tag):
        path.pop()
        if tag == "sat_embedded" and simple:
            parser.CharacterDataHandler = None
            found[-1].text = "".join(text)
            text.clear()

    parser = expat.ParserCreate(namespace_separator="}")  # names as ElementTree sees them
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        with open(xml_path, "rb") as f:
            while simple and (chunk := f.read(_COPY_CHARS)):
                parser.Parse(chunk)
            if simple:
                parser.Parse(b"", True)
    except expat.ExpatError:
        return None
    return found if simple else None


def _write_reader_sat(
    z: zipfile.ZipFile, names: set[str], origin: str, embedded: list[ET.Element], sat_path: pathlib.Path
) -> None:
    """Write the SAT text of the ``embedded`` bodies and then of the workspace's own to ``sat_path``, as
    ``write_xml_sat_text_to_file`` does from one XML holding them all: no carriage returns, and a body starts on a
    line of its own. A workspace body without faces is left out."""
    # the default encoding, as the reader opens it (and as write_xml_sat_text_to_file writes it)
    with open(sat_path, "w") as out:
        last = "\n"
        for text in join_sat_bodies(xml_elem_to_sat_text(el) for el in embedded):
            out.write(text)
            last = text or last
        before = out.tell()
        if not last.endswith("\n"):
            out.write("\n")
        has_faces = False
        with _open_body_text(z, names, origin) as body:
            for line in body:
                out.write(line.replace("\r", ""))
                if _is_face_record(line):
                    has_faces = True
                    break
            while chunk := body.read(_COPY_CHARS):
                out.write(chunk.replace("\r", ""))
        if not has_faces:
            out.seek(before)
            out.truncate()


def _open_body_text(z: zipfile.ZipFile, names: set[str], origin: str) -> io.TextIOBase:
    """:func:`_read_text_body` as a stream, its line ends as they are. Text is decoded as it is read; a binary body
    is rendered as a whole."""
    if _body_member_name(names, origin) == GNX_TEXT_BODY:
        with z.open(GNX_TEXT_BODY) as f:
            is_text = not is_sab(f.read(len(SAB_SIGNATURE)))
        if is_text:
            return io.TextIOWrapper(z.open(GNX_TEXT_BODY), encoding="utf-8", errors="replace", newline="")
    return io.StringIO(_read_text_body(z, names, origin), newline="")


def _body_member_name(names: set[str], origin: str) -> str | None:
    """The member holding the workspace's ACIS body, or None when it carries none."""
    members = [m for m in (GNX_TEXT_BODY, GNX_BINARY_BODY) if m in names]
    if len(members) > 1:
        # GeniE writes one or the other; which one it would read from both is not measured.
        raise ACISBinaryBodyError(f"{origin}: carries both {GNX_TEXT_BODY} and {GNX_BINARY_BODY}; GeniE writes one")
    return members[0] if members else None


def _read_text_body(z: zipfile.ZipFile, names: set[str], origin: str) -> str:
    """The workspace's ACIS body as SAT text, or ``""`` when it carries none.

    GeniE V9.3 can write the body in binary instead (member ``acisGeometry.sab``,
    option "Write ACIS files in binary format"). That body is rendered to the text
    GeniE would have saved with the option off, so every reader downstream sees
    one format; a binary body holding anything the renderer was not verified on
    is refused by name (``ACISBinaryBodyError``). Before binary bodies were read,
    measured on V9.3 workspaces, one fed to the SAT reader gave no error but a
    model with every beam and no plates.
    """
    member = _body_member_name(names, origin)
    if member is None:
        return ""
    return sat_text_of_body(z.read(member), origin, member)


def _sat_has_faces(sat_text: str) -> bool:
    return any(_is_face_record(line) for line in sat_text.splitlines())


def _is_face_record(line: str) -> bool:
    return line[:1] == "-" and line.split(" ", 2)[1:2] == ["face"]


__all__ = ["write_gnx", "gnx_from_genie_xml", "genie_xml_from_gnx", "unpack_gnx_for_reader"]
