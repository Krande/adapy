"""``ada.deprecated`` on a class keeps the class: same identity, name, module, docstring, and its
instances still pickle. It only makes ``__init__`` warn."""

from __future__ import annotations

import pickle
import warnings

import pytest

from ada import deprecated


@deprecated("use NewThing")
class OldThing:
    """An old thing."""

    def __init__(self, value: int, *, label: str = "x") -> None:
        self.value = value
        self.label = label


@deprecated("use NewBare")
class OldBare:
    """No __init__ of its own."""


class OldChild(OldThing):
    pass


@deprecated("use new_func")
def old_func(x: int) -> int:
    """Doubles."""
    return 2 * x


def test_the_class_keeps_its_identity():
    assert OldThing.__name__ == "OldThing"
    assert OldThing.__qualname__ == "OldThing"
    assert OldThing.__module__ == __name__
    assert OldThing.__doc__ == "An old thing."
    with pytest.warns(DeprecationWarning):
        obj = OldThing(3)
    assert type(obj) is OldThing
    assert isinstance(obj, OldThing)


def test_instantiating_warns_once_at_the_callers_line():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        obj = OldThing(3, label="y")
    (w,) = [c for c in caught if issubclass(c.category, DeprecationWarning)]
    assert f"{__name__}.OldThing" in str(w.message)
    assert "use NewThing" in str(w.message)
    assert w.filename == __file__
    assert (obj.value, obj.label) == (3, "y"), "the arguments reach the original __init__"


def test_a_class_without_its_own_init():
    with pytest.warns(DeprecationWarning, match="use NewBare"):
        obj = OldBare()
    assert type(obj) is OldBare
    # The inherited object.__init__ is untouched.
    assert object.__init__ is not OldBare.__init__


def test_instances_pickle_without_warning_on_load():
    with pytest.warns(DeprecationWarning):
        obj = OldThing(5)
    data = pickle.dumps(obj)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        back = pickle.loads(data)
    assert type(back) is OldThing
    assert back.value == 5


def test_a_subclass_still_warns():
    with pytest.warns(DeprecationWarning, match="use NewThing"):
        OldChild(1)


def test_a_deprecated_function_keeps_its_name_and_warns():
    assert old_func.__name__ == "old_func"
    assert old_func.__doc__ == "Doubles."
    with pytest.warns(DeprecationWarning, match="use new_func"):
        assert old_func(2) == 4
