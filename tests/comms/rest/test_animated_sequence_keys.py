"""The viewer's animated sequences are stored through the generic blob route.

``animated-sequences/<name>.sequence.json`` is a ``.json`` no converter reads, so the upload route
exempts it from the source-extension whitelist (as it does viewer-written scope state); anything else
in the folder still goes through the whitelist (the copied compiled results are ``.glb``, an accepted
source already).
"""

from ada.comms.rest.converters.keys import is_animated_sequence_key


def test_a_sequence_document_is_exempt():
    assert is_animated_sequence_key("animated-sequences/Two-storey-module.sequence.json")
    assert is_animated_sequence_key("/animated-sequences/demo.SEQUENCE.JSON")


def test_nothing_else_is():
    assert not is_animated_sequence_key("animated-sequences/notes.json")
    assert not is_animated_sequence_key("animated-sequences/demo.files/result.glb")
    assert not is_animated_sequence_key("models/demo.sequence.json")
    assert not is_animated_sequence_key("animated-sequences-old/demo.sequence.json")
