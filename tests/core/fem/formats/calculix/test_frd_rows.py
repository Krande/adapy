"""The rows of a nodal block, parsed in one go, against the parser of a single row."""

import numpy as np
import pytest

from ada.fem.formats.calculix.results.read_frd_file import (
    _parse_result_row,
    _parse_result_rows,
)


def _rows(ids, values):
    return [" -1%10d" % i + "".join("%12.5E" % v for v in row) + "\n" for i, row in zip(ids, values)]


@pytest.mark.parametrize("n_values", [1, 3, 6])
def test_same_numbers_as_row_by_row(n_values):
    g = np.random.default_rng(n_values)
    values = g.normal(size=(50, n_values)) * 10.0 ** g.integers(-30, 30, (50, 1))
    rows = _rows([*range(1, 49), 123456, 9999999], values)
    got = _parse_result_rows(rows)
    assert got.shape == (50, 1 + n_values)
    assert np.array_equal(got, np.array([_parse_result_row(r.strip()) for r in rows]))


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: rows[:-1] + [rows[-1][:-13] + "\n"],  # a value short
        lambda rows: rows[:-1] + [rows[-1].rstrip("\n")],  # the file ends without a newline
        lambda rows: [r.replace("E+", "?+") for r in rows],
    ],
)
def test_anything_else_is_left_to_the_row_parser(change):
    assert _parse_result_rows(change(_rows([1, 2], [[1.0, 2.0], [30.0, 40.0]]))) is None
