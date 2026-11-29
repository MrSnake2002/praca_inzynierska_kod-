import pytest

from iot_edge.expr import Expr, ExprError, MissingVariable


@pytest.mark.parametrize("text, variables, expected", [
    ("x / 1000", {"x": 24312}, 24.312),
    ("(1023 - x) * 100 / 1023", {"x": 1023}, 0.0),
    ("x < 900", {"x": 570}, True),
    ("not active", {"active": False}, True),
    ("true", {}, True),
    ("round(log10(x), 2)", {"x": 1000}, 3.0),
    ("10 ** 2", {}, 100),
    ("'mokro' if x < 900 else 'sucho'", {"x": 950}, "sucho"),
    ("0 <= x <= 100", {"x": 101}, False),
    ("x == 85000 and y > 0", {"x": 85000, "y": 1}, True),
    ("max(a, b)", {"a": 1, "b": 5}, 5),
])
def test_eval(text, variables, expected):
    assert Expr(text)(variables) == pytest.approx(expected)


@pytest.mark.parametrize("text", [
    "__import__('os')", "x.__class__", "open('/etc/passwd')", "[i for i in x]",
    "lambda: 1", "x[0]", "eval('1')", "x +",
])
def test_rejects_unsafe_or_broken(text):
    with pytest.raises(ExprError):
        Expr(text)


def test_missing_variable():
    with pytest.raises(MissingVariable):
        Expr("y * 2")({"x": 1})


def test_names():
    assert Expr("x / 1000 + offset if true else 0").names == {"x", "offset"}
