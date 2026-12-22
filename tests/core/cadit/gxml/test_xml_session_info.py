"""The Genie XML and .gnx header states when the file was written, not a fixed date."""

from __future__ import annotations

import datetime
import re
import xml.etree.ElementTree as ET
import zipfile

import pytest

import ada
from ada.cadit.gxml.write.write_xml import SESSION_USER, session_stamp

DATE = re.compile(r"^\d{2}-(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)-\d{4}$")
TIME = re.compile(r"^\d{2}:\d{2}:\d{2}$")


def _model():
    return ada.Assembly("a") / (ada.Part("P") / ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "IPE300"))


def _today() -> set[str]:
    # the write may straddle midnight
    now = datetime.datetime.now()
    return {session_stamp(now)[0], session_stamp(now - datetime.timedelta(minutes=5))[0]}


def _check(root, program_before):
    info = root.find("./administrative/session_info")
    assert DATE.match(info.get("date")) and TIME.match(info.get("time"))
    assert info.get("date") in _today()
    assert info.get("user") == SESSION_USER
    assert root.find("./administrative/program").attrib == program_before


@pytest.fixture
def program():
    from ada.cadit.gxml.write.write_xml import _XML_TEMPLATE

    return ET.parse(_XML_TEMPLATE).getroot().find("./administrative/program").attrib


@pytest.mark.parametrize("streaming", [False, True])
def test_the_xml_header_carries_todays_date(tmp_path, monkeypatch, program, streaming):
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    out = tmp_path / "m.xml"
    _model().to_genie_xml(out, streaming=streaming)
    _check(ET.parse(out).getroot(), program)


def test_the_gnx_header_carries_todays_date(tmp_path, monkeypatch, program):
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    gnx = _model().to_gnx(tmp_path / "m.gnx")
    with zipfile.ZipFile(gnx) as z:
        _check(ET.fromstring(z.read("modelData.xml")), program)


def test_the_stamp_is_genies_format_whatever_the_locale():
    assert session_stamp(datetime.datetime(2031, 3, 4, 5, 6, 7)) == ("04-Mar-2031", "05:06:07")


def test_source_date_epoch_fixes_the_stamp(monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")  # 2023-11-14 22:13:20 UTC
    assert session_stamp() == ("14-Nov-2023", "22:13:20")
