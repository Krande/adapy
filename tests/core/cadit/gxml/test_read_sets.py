"""A Genie model's sets are the ones its structure domain defines. An analysis that meshes a
mirrored model refers to sets by ``<set set_ref="..."/>`` (``create_mesh/mirror_model/sets``); the
reader took those references for sets of their own and failed on their missing ``name``."""

from __future__ import annotations

import pathlib

import ada

ROOT = pathlib.Path(__file__).resolve().parents[4]
XML = ROOT / "files" / "fem_files" / "sesam" / "curved_plates.xml"

MIRROR_REFS = """
  <analysis_domain>
    <analyses>
      <analysis name="Analysis1">
        <activities>
          <create_mesh>
            <mirror_model>
              <sets>
                {refs}
              </sets>
            </mirror_model>
          </create_mesh>
        </activities>
      </analysis>
    </analyses>
  </analysis_domain>
</model>"""


def _group_members(asm) -> dict[str, list[str]]:
    groups = {}
    for name, gs in asm.get_all_groups_as_merged().items():
        groups[name] = sorted(m.name for g in gs for m in g.members)
    return groups


def test_set_references_of_an_analysis_are_not_sets(tmp_path):
    original = XML.read_text(encoding="utf-8")
    expected = _group_members(ada.from_genie_xml(XML))
    assert expected, "the fixture defines sets"

    refs = "\n".join(f'<set set_ref="{name}" id="{i}" modified="false" />' for i, name in enumerate(expected, 1))
    assert original.count("</model>") == 1
    patched = tmp_path / "with_mirror_refs.xml"
    patched.write_text(original.replace("</model>", MIRROR_REFS.format(refs=refs)), encoding="utf-8")

    assert _group_members(ada.from_genie_xml(patched)) == expected
