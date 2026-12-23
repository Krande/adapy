"""The table a SAT record's ``{ ref n }`` is looked up in."""

import pytest

from ada.cadit.sat.store import SatStore


def test_subtypes_are_numbered_as_they_open():
    """Nested ones count, references to earlier ones do not, and a record whose braces do not close ends there."""
    st = SatStore()
    st.add("-0 a-curve $-1 -1 -1 $-1 { one 1 { two { ref 0 } 2 } 3 } { three } #")
    st.add("-1 b-curve $-1 -1 -1 $-1 { four { five } 4 #")
    st.add("-2 c-curve $-1 -1 -1 $-1 {six} #")
    texts = [st.get_ref(i).get_as_string() for i in range(4)]
    assert texts == ["one 1 { two { ref 0 } 2 } 3 }", "two { ref 0 } 2 }", "three }", "six }"]
    assert [st.get_ref(i).parent_record.index for i in range(4)] == [0, 0, 0, 2]
    with pytest.raises(KeyError):
        st.get_ref(4)
