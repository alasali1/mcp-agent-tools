import ast
import inspect

import pytest

from src.server.tools import calculator_tool
from src.server.tools.calculator_tool import CalculationError, calculate_expression, evaluate_expression


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("1 + 2 * 3", "7"),
        ("(1 + 2) * 3", "9"),
        ("2 ** 10", "1024"),
        ("2 ^ 10", "1024"),
        ("7 / 2", "3.5"),
        ("7 // 2", "3"),
        ("-7 % 3", "2"),
        ("0.1 + 0.2", "0.3"),
        ("sqrt(16) + abs(-2)", "6"),
        ("round(pi, 4)", "3.1416"),
        ("log(8, 2)", "3"),
        ("factorial(5)", "120"),
        ("40 * 89.50", "3580"),
        ("max(1, 5, 3) - min(4, 2)", "3"),
    ],
)
def test_evaluates(expr: str, expected: str) -> None:
    assert evaluate_expression(expr) == expected


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('echo hi')",
        "open('x')",
        "(1).__class__",
        "x + 1",
        "[1, 2]",
        "lambda: 1",
        "1 if 1 else 2",
        "1 / 0",
        "9 ** 9 ** 9",
        "factorial(100000)",
        "comb(10000000, 5000000)",
        "sqrt(-1)",
        "(-8) ** 0.5",
        "'a' * 3",
        "True + 1",
        "",
    ],
)
def test_rejects(expr: str) -> None:
    with pytest.raises(CalculationError):
        evaluate_expression(expr)


def test_tool_wrapper_never_raises() -> None:
    assert calculate_expression("2+2") == "2+2 = 4"
    assert calculate_expression("1/0").startswith("ERROR [calculate_expression] CalculationError: Division by zero")


def test_no_eval_or_exec_in_source() -> None:
    tree = ast.parse(inspect.getsource(calculator_tool))
    called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not called & {"eval", "exec", "compile"}
