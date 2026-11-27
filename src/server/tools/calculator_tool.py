"""Safe, deterministic arithmetic evaluation using an AST visitor.

``eval``/``exec`` are never used. The expression is parsed with
``ast.parse(..., mode="eval")`` and walked by :class:`SafeEvaluator`, which
only understands numeric literals, a fixed set of operators, whitelisted
constants, and whitelisted ``math`` functions. Anything else is rejected.

Resource safety: CPython big-integer arithmetic runs in C *while holding the
GIL*, so a single expensive operation (``(10**4000)**10000``) freezes the whole
MCP server process; no thread-based timeout can interrupt it. Every operation
that can grow a result is therefore size-checked *before* it is computed.
"""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Callable
from typing import Any

from .errors import format_error

TOOL_NAME = "calculate_expression"

Number = int | float

MAX_EXPRESSION_LENGTH = 500
MAX_EXPONENT = 10_000
MAX_FACTORIAL = 1_000
MAX_RESULT_BITS = 10_000   # ~3,000 decimal digits; also below CPython's int->str limit
MAX_ROUND_DIGITS = 100

BINARY_OPERATORS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

UNARY_OPERATORS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _safe_factorial(n: Number) -> int:
    if isinstance(n, float):
        if not n.is_integer():
            raise ValueError("factorial() is only defined for non-negative integers.")
        n = int(n)
    if n > MAX_FACTORIAL:
        raise ValueError(f"factorial() argument too large (max {MAX_FACTORIAL}).")
    return math.factorial(n)


def _safe_round(x: Number, ndigits: Number | None = None) -> Number:
    """``round`` with a bounded ``ndigits`` (``round(1, -10**9)`` computes 10**1e9)."""
    if ndigits is None:
        return round(x)
    if isinstance(ndigits, float):
        if not ndigits.is_integer():
            raise ValueError("round() ndigits must be an integer.")
        ndigits = int(ndigits)
    if abs(ndigits) > MAX_ROUND_DIGITS:
        raise ValueError(f"round() ndigits must be between -{MAX_ROUND_DIGITS} and {MAX_ROUND_DIGITS}.")
    return round(x, ndigits)


def _bounded(fn: Callable[..., int], limit: int = MAX_FACTORIAL) -> Callable[..., int]:
    """Wrap a combinatorial function so huge arguments cannot stall the server."""

    def wrapper(*args: Number) -> int:
        if any(abs(a) > limit for a in args):
            raise ValueError(f"{fn.__name__}() arguments must not exceed {limit}.")
        return fn(*args)

    return wrapper


FUNCTIONS: dict[str, Callable[..., Number]] = {
    "sqrt": math.sqrt, "cbrt": math.cbrt, "exp": math.exp,
    "log": math.log, "ln": math.log, "log10": math.log10, "log2": math.log2,
    "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan, "atan2": math.atan2,
    "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
    "degrees": math.degrees, "radians": math.radians, "hypot": math.hypot,
    "floor": math.floor, "ceil": math.ceil, "trunc": math.trunc,
    "factorial": _safe_factorial, "gcd": math.gcd, "lcm": math.lcm, "comb": _bounded(math.comb), "perm": _bounded(math.perm),
    "abs": abs, "round": _safe_round, "min": min, "max": max,
}

CONSTANTS: dict[str, float] = {"pi": math.pi, "e": math.e, "tau": math.tau}


class CalculationError(ValueError):
    """Raised when an expression is invalid, unsafe, or mathematically undefined."""


class SafeEvaluator(ast.NodeVisitor):
    """AST visitor that evaluates a restricted arithmetic grammar.

    Every node type has an explicit ``visit_*`` method; any node without one
    falls through to :meth:`generic_visit`, which rejects it.
    """

    def evaluate(self, expression: str) -> Number:
        """Parse and evaluate ``expression``."""
        if len(expression) > MAX_EXPRESSION_LENGTH:
            raise CalculationError(f"Expression too long (max {MAX_EXPRESSION_LENGTH} characters).")
        # Accept caret as exponentiation, which is the common algebraic notation.
        normalized = expression.replace("^", "**").replace("×", "*").replace("÷", "/").strip()
        if not normalized:
            raise CalculationError("Expression is empty.")
        try:
            tree = ast.parse(normalized, mode="eval")
            return self.visit(tree)
        except SyntaxError as exc:
            raise CalculationError(f"Invalid syntax: {exc.msg}.") from None
        except RecursionError:
            raise CalculationError("Expression is too deeply nested.") from None

    @staticmethod
    def _check_size(value: Number) -> Number:
        if isinstance(value, int) and value.bit_length() > MAX_RESULT_BITS:
            raise CalculationError(f"Result is too large (limit {MAX_RESULT_BITS:,} bits).")
        return value

    @staticmethod
    def _precheck(op: ast.operator, left: Number, right: Number) -> None:
        """Reject operations whose *result* would be too large, before computing it."""
        if isinstance(op, ast.Pow):
            if abs(right) > MAX_EXPONENT:
                raise CalculationError(f"Exponent too large (max {MAX_EXPONENT}).")
            if isinstance(left, int) and isinstance(right, int) and right > 0 and abs(left) > 1:
                if right * math.log2(abs(left)) > MAX_RESULT_BITS:
                    raise CalculationError(f"Result is too large (limit {MAX_RESULT_BITS:,} bits).")
        elif isinstance(op, ast.Mult) and isinstance(left, int) and isinstance(right, int):
            if left.bit_length() + right.bit_length() > MAX_RESULT_BITS + 1:
                raise CalculationError(f"Result is too large (limit {MAX_RESULT_BITS:,} bits).")

    def generic_visit(self, node: ast.AST) -> Any:
        raise CalculationError(f"Unsupported syntax: {type(node).__name__}.")

    def visit_Expression(self, node: ast.Expression) -> Number:
        return self.visit(node.body)

    def visit_Constant(self, node: ast.Constant) -> Number:
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise CalculationError(f"Unsupported literal: {node.value!r}.")
        return node.value

    def visit_Name(self, node: ast.Name) -> Number:
        if node.id in CONSTANTS:
            return CONSTANTS[node.id]
        raise CalculationError(
            f"Unknown name '{node.id}'. Allowed constants: {', '.join(sorted(CONSTANTS))}."
        )

    def visit_UnaryOp(self, node: ast.UnaryOp) -> Number:
        op = UNARY_OPERATORS.get(type(node.op))
        if op is None:
            raise CalculationError(f"Unsupported unary operator: {type(node.op).__name__}.")
        return self._check_size(op(self.visit(node.operand)))

    def visit_BinOp(self, node: ast.BinOp) -> Number:
        op = BINARY_OPERATORS.get(type(node.op))
        if op is None:
            raise CalculationError(f"Unsupported operator: {type(node.op).__name__}.")
        left, right = self.visit(node.left), self.visit(node.right)
        self._precheck(node.op, left, right)
        return self._check_size(op(left, right))

    def visit_Call(self, node: ast.Call) -> Number:
        # The callee is checked *before* any argument is visited, so nothing in
        # a rejected call (e.g. __import__('os')) is ever evaluated.
        if not isinstance(node.func, ast.Name):
            raise CalculationError(
                f"Unsupported syntax: method/attribute call ({ast.unparse(node.func)}). "
                "Only direct calls to whitelisted math functions are allowed."
            )
        if node.func.id not in FUNCTIONS:
            raise CalculationError(
                f"Function '{node.func.id}' is not allowed. Allowed: {', '.join(sorted(FUNCTIONS))}."
            )
        if node.keywords:
            raise CalculationError("Keyword arguments are not supported.")
        args = [self.visit(arg) for arg in node.args]
        return self._check_size(FUNCTIONS[node.func.id](*args))


def format_number(value: Number) -> str:
    """Format a result deterministically, trimming float noise (0.1+0.2 -> 0.3)."""
    if isinstance(value, complex):
        raise CalculationError("Result is a complex number, which is not supported.")
    if isinstance(value, int):
        return str(value)
    if math.isnan(value):
        raise CalculationError("Result is not a number (NaN).")
    if math.isinf(value):
        raise CalculationError("Numeric overflow: result is infinite.")
    if value.is_integer() and abs(value) < 1e16:
        return str(int(value))
    return format(value, ".15g")


def evaluate_expression(expression: str) -> str:
    """Evaluate ``expression`` and return its formatted numeric value.

    Raises:
        CalculationError: For invalid, unsafe, or undefined expressions.
    """
    try:
        return format_number(SafeEvaluator().evaluate(expression))
    except CalculationError:
        raise
    except ZeroDivisionError:
        raise CalculationError("Division by zero.") from None
    except OverflowError:
        raise CalculationError("Numeric overflow: result is too large.") from None
    except (ValueError, TypeError) as exc:
        raise CalculationError(f"Math error: {exc}") from None


def calculate_expression(expression: str) -> str:
    """Tool entry point. Never raises; errors are returned as formatted strings."""
    try:
        return f"{expression.strip()} = {evaluate_expression(expression)}"
    except CalculationError as exc:
        return format_error(TOOL_NAME, "CalculationError", str(exc),
                            "Use numbers, + - * / // % ** (or ^), parentheses, and math functions like sqrt().")
    except Exception as exc:  # noqa: BLE001 - tool must never crash the server
        return format_error(TOOL_NAME, type(exc).__name__, str(exc))
