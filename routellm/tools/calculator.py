"""Safe AST-based arithmetic calculator implementing the Tool Protocol.

Strictly NO eval() or exec(). Enforces AST node allowlists, input length caps,
node count limits, and exponent bounds to prevent CPU/memory DoS.
"""

from __future__ import annotations

import ast
import math
import operator
import re
from collections.abc import Callable
from typing import Any

from routellm.analyzer.preprocessing import latest_user_text
from routellm.contracts.models import AnalysisResult, RouteRequest, ToolResult

_BIN_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_SAFE_FUNCS: dict[str, Callable[..., float]] = {
    "abs": abs,
    "round": round,
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "floor": lambda x: float(math.floor(x)),
    "ceil": lambda x: float(math.ceil(x)),
    "min": min,
    "max": max,
}

_SAFE_CONSTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
}

_EXTRACT_PREFIX_RE = re.compile(
    r"^\s*(?:what\s+is|calculate|compute|evaluate|solve)\s+(.+?)\s*\??\s*$",
    re.IGNORECASE,
)
_INLINE_EXPR_RE = re.compile(
    r"([\(\)\d\.\s]+(?:[\+\-\*/%\^]|\*\*)[\(\)\d\.\+\-\*/%\^\s]+)"
)


class CalculatorSafetyError(ValueError):
    """Raised when an expression violates AST or resource-safety rules."""


class CalculatorTool:
    """Safe AST calculator satisfying routellm.contracts.models.Tool Protocol."""

    name: str = "calculator"

    def __init__(
        self,
        max_expr_len: int = 512,
        max_nodes: int = 128,
        max_exponent: int = 1000,
        max_abs_value: float = 1e100,
    ) -> None:
        self._max_expr_len = max_expr_len
        self._max_nodes = max_nodes
        self._max_exponent = max_exponent
        self._max_abs_value = max_abs_value

    def extract_expression(self, text: str) -> str:
        """Extract arithmetic expression from a user prompt without executing anything."""
        cleaned = text.strip()
        m = _EXTRACT_PREFIX_RE.match(cleaned)
        if m:
            cleaned = m.group(1).strip()
        # Normalize caret ^ to ** only for pure/extracted math expressions
        if re.fullmatch(r"[\d\.\(\)\+\-\*/%\^\s]+", cleaned):
            return cleaned.replace("^", "**")
        inline = _INLINE_EXPR_RE.search(cleaned)
        if inline:
            return inline.group(1).strip().replace("^", "**")
        return cleaned

    def evaluate(self, expression: str) -> str:
        """Safely evaluate a mathematical expression via Python AST."""
        expr = expression.strip()
        if not expr:
            raise CalculatorSafetyError("Empty expression")
        if len(expr) > self._max_expr_len:
            raise CalculatorSafetyError(
                f"Expression exceeds max length ({self._max_expr_len} chars)"
            )

        try:
            tree = ast.parse(expr, mode="eval")
        except SyntaxError as exc:
            raise CalculatorSafetyError(f"Invalid arithmetic syntax: {exc.msg}") from exc

        node_count = sum(1 for _ in ast.walk(tree))
        if node_count > self._max_nodes:
            raise CalculatorSafetyError(
                f"Expression AST exceeds max node count ({self._max_nodes})"
            )

        value = self._eval_node(tree.body)
        if isinstance(value, float):
            if math.isnan(value) or math.isinf(value) or abs(value) > self._max_abs_value:
                raise CalculatorSafetyError("Result out of allowed numeric bounds")
            if value.is_integer():
                return str(int(value))
            return f"{value:.10g}"
        return str(value)

    def _eval_node(self, node: ast.AST) -> float:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise CalculatorSafetyError("Only numeric constants are allowed")
            return float(node.value)

        if isinstance(node, ast.Name):
            if node.id in _SAFE_CONSTS:
                return _SAFE_CONSTS[node.id]
            raise CalculatorSafetyError(f"Unknown or disallowed identifier: {node.id}")

        if isinstance(node, ast.UnaryOp):
            op_fn = _UNARY_OPS.get(type(node.op))
            if op_fn is None:
                raise CalculatorSafetyError(f"Disallowed unary operator: {type(node.op).__name__}")
            return float(op_fn(self._eval_node(node.operand)))

        if isinstance(node, ast.BinOp):
            op_type = type(node.op)
            op_fn2 = _BIN_OPS.get(op_type)
            if op_fn2 is None:
                raise CalculatorSafetyError(f"Disallowed operator: {op_type.__name__}")
            left = self._eval_node(node.left)
            right = self._eval_node(node.right)
            if op_type in (ast.Div, ast.FloorDiv, ast.Mod) and right == 0:
                raise CalculatorSafetyError("Division by zero")
            if op_type is ast.Pow:
                if abs(right) > self._max_exponent:
                    raise CalculatorSafetyError(
                        f"Exponent {right} exceeds limit ({self._max_exponent})"
                    )
                if abs(left) > 1e6 and abs(right) > 20:
                    raise CalculatorSafetyError("Power magnitude exceeds safe limit")
            try:
                res = float(op_fn2(left, right))
            except OverflowError as exc:
                raise CalculatorSafetyError("Numeric overflow") from exc
            if abs(res) > self._max_abs_value or math.isinf(res) or math.isnan(res):
                raise CalculatorSafetyError("Numeric result out of bounds")
            return res

        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise CalculatorSafetyError("Attribute or dynamic calls are disallowed")
            if node.keywords:
                raise CalculatorSafetyError("Keyword arguments are disallowed")
            fn: Any = _SAFE_FUNCS.get(node.func.id)
            if fn is None:
                raise CalculatorSafetyError(f"Disallowed function: {node.func.id}")
            if not (1 <= len(node.args) <= 4):
                raise CalculatorSafetyError("Invalid argument count")
            args = [self._eval_node(arg) for arg in node.args]
            try:
                res = float(fn(*args))
            except (ValueError, OverflowError, TypeError) as exc:
                raise CalculatorSafetyError(f"Math domain error: {exc}") from exc
            return res

        raise CalculatorSafetyError(f"Disallowed AST construct: {type(node).__name__}")

    async def run(self, req: RouteRequest, analysis: AnalysisResult) -> ToolResult:
        """Execute safe arithmetic calculation on the request prompt."""
        user_text = latest_user_text(req.messages)
        expr = self.extract_expression(user_text)
        try:
            answer = self.evaluate(expr)
            return ToolResult(
                tool=self.name,
                ok=True,
                output=answer,
                untrusted=True,
                cost_usd=0.0,
            )
        except CalculatorSafetyError as exc:
            return ToolResult(
                tool=self.name,
                ok=False,
                output=f"Calculator rejected input: {exc}",
                untrusted=True,
                cost_usd=0.0,
            )
