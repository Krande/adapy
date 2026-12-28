import base64
import pathlib
import shutil
import tempfile
import weakref
import xml.etree.ElementTree as ET
import zipfile
from io import BytesIO

from ada.cadit.gxml.xml_parse import read_genie_xml_root
from ada.cadit.sat.bodies import open_sat_text
from ada.cadit.sat.sab import is_sab, sat_text_of_body


class TemporarySatFile:
    """A path for a SAT text in a temporary folder of its own. The folder is removed by :meth:`close`, else when nothing
    refers to this object any more, and at the latest when Python ends."""

    def __init__(self, name: str):
        folder = tempfile.mkdtemp(prefix="ada-gxml-")
        self.path = pathlib.Path(folder) / name
        self._remove = weakref.finalize(self, shutil.rmtree, folder, ignore_errors=True)

    def close(self) -> None:
        self._remove()


def xml_elem_to_sat_text(sat_el: ET.Element) -> str:
    """The SAT text of a geometry element, without carriage returns."""
    if sat_el.tag == "sat_embedded":
        text = sat_el.text
        data = base64.b64decode(text)
    elif sat_el.tag == "sat_embedded_sequence":
        data = b""
        for res in sat_el.findall(".//cdata_segment"):
            res = base64.b64decode(res.text)
            data += res
    else:
        raise NotImplementedError(f'SAT el Tag type "{sat_el.tag}" is not yet added')

    if is_sab(data):
        return sat_text_of_body(data, f"<{sat_el.tag}>", "embedded geometry").replace("\r", "")

    byio = BytesIO(data)
    try:
        zipdata = zipfile.ZipFile(byio)
    except zipfile.BadZipFile:
        return str(data, encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")

    res = {name: zipdata.read(name) for name in zipdata.namelist()}
    if len(res.keys()) != 1:
        raise NotImplementedError("No support for binary zip data containing multipart SAT file yet")

    # GeniE V9.3 embeds text here even from a workspace whose body member is
    # binary (measured on a concept XML exported with the option on), so a binary
    # member is a seam rather than an observed file; it goes through the same door
    # as a workspace's binary body: rendered to text, or refused by name.
    ((member, body),) = res.items()
    return sat_text_of_body(body, f"<{sat_el.tag}>", member).replace("\r", "")


def _iter_sat_bodies_text(xml_root):
    """The SAT text of each geometry element, one after the other (:func:`join_sat_bodies`)."""
    elements = [*xml_root.iterfind(".//sat_embedded"), *xml_root.iterfind(".//sat_embedded_sequence")]
    yield from join_sat_bodies(xml_elem_to_sat_text(el) for el in elements)


def join_sat_bodies(texts):
    """The pieces of one SAT text holding each of ``texts``. A body's text ends with its End-of-ACIS-data marker and
    often no line break, which put the next body's header on the marker's line: a line break goes between two bodies
    (the text of one body is left as it is)."""
    previous = None
    for text in texts:
        if previous is not None and not previous.endswith("\n"):
            yield "\n"
        yield text
        previous = text


def write_xml_sat_text_to_file(xml_file, out_file):
    """Write the SAT text of every geometry element of a GeniE XML to ``out_file``, one body after the other (the
    SAT reader reads each body into a store of its own, ``ada.cadit.sat.store.SatReaderFactory``)."""
    write_sat_text_of_root(read_genie_xml_root(xml_file), out_file)


def write_sat_text_of_root(xml_root, out_file):
    """:func:`write_xml_sat_text_to_file` for an XML that is parsed already."""
    with open_sat_text(out_file, "w") as f:
        for text in _iter_sat_bodies_text(xml_root):
            f.write(text)


def get_sat_text_from_xml(xml_file):
    """The SAT text of every geometry element of a GeniE XML, one body after the other. Each body numbers its records
    from 0: split it with ``ada.cadit.sat.bodies.split_sat_bodies`` before reading the records."""
    xml_root = read_genie_xml_root(xml_file)
    return "".join(_iter_sat_bodies_text(xml_root)).replace("\r", "")
