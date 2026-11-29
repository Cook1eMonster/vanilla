"""Safe AST-based deterministic calculator tool for AI models.

Replaces mental arithmetic with exact computation — no `eval()`, no attribute access,
no arbitrary code execution.
"""

from __future__ import annotations

import ast
import math
import operator
import statistics
from typing import Any

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
}


def _pct(part: float, total: float) -> float:
    if total == 0:
        raise ZeroDivisionError("Cannot compute percentage with total=0.")
    return (part / total) * 100.0


def _flatten_numbers(args: tuple[Any, ...]) -> list[float]:
    nums: list[float] = []
    for a in args:
        if isinstance(a, (list, tuple)):
            nums.extend(float(x) for x in a)
        else:
            nums.append(float(a))
    return nums


def _safe_mean(*args: Any) -> float:
    nums = _flatten_numbers(args)
    if not nums:
        raise ValueError("mean() requires at least one number.")
    return statistics.mean(nums)


def _safe_median(*args: Any) -> float:
    nums = _flatten_numbers(args)
    if not nums:
        raise ValueError("median() requires at least one number.")
    return statistics.median(nums)


def _safe_sum(*args: Any) -> float:
    return sum(_flatten_numbers(args))


def _safe_min(*args: Any) -> float:
    nums = _flatten_numbers(args)
    if not nums:
        raise ValueError("min() requires at least one number.")
    return min(nums)


def _safe_max(*args: Any) -> float:
    nums = _flatten_numbers(args)
    if not nums:
        raise ValueError("max() requires at least one number.")
    return max(nums)


_FUNCTIONS: dict[str, Any] = {
    "abs": abs,
    "round": round,
    "min": _safe_min,
    "max": _safe_max,
    "sum": _safe_sum,
    "len": len,
    "sqrt": math.sqrt,
    "ceil": math.ceil,
    "floor": math.floor,
    "log": math.log,
    "log2": math.log2,
    "log10": math.log10,
    "mean": _safe_mean,
    "median": _safe_median,
    "pct": _pct,
}

MAX_EXPONENT = 1000
MAX_EXPR_LENGTH = 500


def _eval_node(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        raise ValueError(f"Unsupported literal: {node.value!r}")
    if isinstance(node, ast.Name):
        if node.id in _CONSTANTS:
            return _CONSTANTS[node.id]
        raise ValueError(f"Unknown symbol '{node.id}'. Allowed constants: {', '.join(sorted(_CONSTANTS))}.")
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval_node(elt) for elt in node.elts]
    if isinstance(node, ast.UnaryOp):
        op_type = type(node.op)
        if op_type not in _UNARY_OPS:
            raise ValueError(f"Unsupported unary operator: {op_type.__name__}")
        return _UNARY_OPS[op_type](_eval_node(node.operand))
    if isinstance(node, ast.BinOp):
        op_type = type(node.op)
        if op_type not in _BIN_OPS:
            raise ValueError(f"Unsupported binary operator: {op_type.__name__}")
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if op_type is ast.Pow and abs(right) > MAX_EXPONENT:
            raise ValueError(f"Exponent {right} exceeds safe limit ({MAX_EXPONENT}).")
        return _BIN_OPS[op_type](left, right)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("Only direct function calls are allowed.")
        fname = node.func.id
        if fname not in _FUNCTIONS:
            raise ValueError(f"Unknown function '{fname}'. Allowed: {', '.join(sorted(_FUNCTIONS))}.")
        if node.keywords:
            raise ValueError("Keyword arguments are not supported.")
        args = tuple(_eval_node(a) for a in node.args)
        return _FUNCTIONS[fname](*args)
    raise ValueError(f"Unsupported syntax element: {type(node).__name__}")


def calculate(expression: str) -> dict[str, object]:
    """Safely evaluate a mathematical expression and return exact results."""
    expr = expression.strip()
    if not expr:
        raise ValueError("Expression cannot be empty.")
    if len(expr) > MAX_EXPR_LENGTH:
        raise ValueError(f"Expression exceeds maximum length ({MAX_EXPR_LENGTH} chars).")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid math expression: {exc.msg}") from exc

    result = _eval_node(tree)
    if isinstance(result, float):
        if math.isnan(result) or math.isinf(result):
            raise ValueError("Result is not a finite number.")
        formatted = f"{result:,.10g}" if abs(result) >= 1000 else f"{result:.10g}"
    elif isinstance(result, int):
        formatted = f"{result:,}"
    else:
        formatted = str(result)

    return {
        "expression": expr,
        "result": result,
        "formatted": formatted,
    }
