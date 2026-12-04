from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Dict

from ada import Group, Part
from ada.base.changes import ChangeAction
from ada.config import logger

if TYPE_CHECKING:
    from ada import Beam, Plate

#: Where a model defines its sets. An analysis refers to sets elsewhere (``<set set_ref="..."/>``
#: under ``analysis_domain/.../create_mesh/mirror_model/sets``); those are references, not sets.
SET_DEFINITIONS = ".//structure_domain/sets/set"


def get_sets(xml_root: ET.Element, parent: Part) -> Dict[str, Group]:
    el_sets = dict()
    for el_set in xml_root.findall(SET_DEFINITIONS):
        name = el_set.attrib.get("name")
        if not name:
            logger.debug(f"genie xml reader: a set without a name is skipped ({el_set.attrib})")
            continue
        members = list(filter(lambda x: x is not None, [get_concept(m, parent) for m in el_set.findall(".//concept")]))
        el_sets[name] = Group(name, members, parent=parent, change_type=ChangeAction.ADDED)

    return el_sets


def get_concept(xml_el: ET.Element, part: Part) -> Beam | Plate:
    ref = xml_el.attrib["concept_ref"]
    result = part.beams.from_name(ref)
    if result is None:
        result = part.plates.from_name(ref)

    if result is None:
        from ada.fem.formats import conversion_report

        logger.debug(f'Currently only Beams are supported. Unable to find group member "{ref}"')
        conversion_report.current().omitted(
            "genie xml reader",
            "set",
            ref,
            "a set member that is not a beam or plate this reader read; not in the group",
        )

    return result
