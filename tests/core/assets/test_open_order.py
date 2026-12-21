"""``ada.assets.open_order`` -- the stored provider order for opening a scope's models."""

import json

import pytest

from ada.assets.open_order import (
    MAX_OPEN_ORDER_PROVIDERS,
    OpenOrderError,
    normalise_open_order,
)


def test_order_is_kept_trimmed_and_deduplicated():
    assert json.loads(normalise_open_order('[" beta ", "alpha", "beta"]')) == ["beta", "alpha"]


@pytest.mark.parametrize("value", ["", "   ", "[]"])
def test_empty_is_unset(value):
    assert normalise_open_order(value) == ""


@pytest.mark.parametrize(
    "value",
    ["{", '{"a": 1}', '"alpha"', "[1]", '["has/slash"]', '["_reserved"]', '[""]'],
)
def test_anything_else_is_refused(value):
    with pytest.raises(OpenOrderError):
        normalise_open_order(value)


def test_length_is_bounded():
    too_many = json.dumps([f"p{i}" for i in range(MAX_OPEN_ORDER_PROVIDERS + 1)])
    with pytest.raises(OpenOrderError):
        normalise_open_order(too_many)
