"""The STEP statement pattern of the hexpipe report: one way to split every input, so a long run of
quotes cannot make it backtrack exponentially, and STEP strings with escaped quotes still match."""

import time

from ada.fem.hexpipe.report.step import _STMT, product_names


def test_statement_pattern_is_linear_on_a_run_of_quotes():
    # The shape that backtracked exponentially: a statement full of quote pairs with no ``;``.
    hostile = "#0=" + "''" * 20_000 + "'"
    t0 = time.perf_counter()
    assert list(_STMT.finditer(hostile)) == []
    assert time.perf_counter() - t0 < 1.0


def test_statement_pattern_keeps_escaped_quotes_and_semicolons_in_strings():
    text = "#1=PRODUCT('it''s;a','b;''c','',$);\n#2=CARTESIAN_POINT('',(0.,1.,2.));\n"
    stmts = {int(m.group(1)): m.group(2) for m in _STMT.finditer(text)}
    assert stmts == {1: "PRODUCT('it''s;a','b;''c','',$)", 2: "CARTESIAN_POINT('',(0.,1.,2.))"}
    assert product_names(text) == ["it's;a"]
