"""Safe rule language for knowledge entries.

Rules are small expressions over feature columns, e.g.

    rsi_14 < 30 and close > ema_200
    cross_above(ema_20, ema_50) and vol_ratio_20 > 1.5
    prev(close, 1) < prev(open, 1) and bullish_engulfing

Safety: the expression is parsed with `ast` and only a whitelist of node types,
names (feature columns) and functions is allowed; nothing is passed to eval().
No look-ahead: functions can only reference the current or PAST bars of the same
symbol (`prev(x, n)` requires n >= 1; there is no way to shift forward).

Aliases: open/high/low/close/volume refer to the corporate-action-adjusted columns.
"""

from __future__ import annotations

import ast
from collections.abc import Callable

import numpy as np
import pandas as pd

ALIASES = {"open": "adj_open", "high": "adj_high", "low": "adj_low", "close": "adj_close", "volume": "adj_volume"}
MAX_LOOKBACK = 260


class RuleError(ValueError):
    pass


_CMP = {
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
}
_BIN = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
}


class _Ctx:
    def __init__(self, df: pd.DataFrame):
        self.df = df
        self.groups = df["symbol"]

    def shift(self, s: pd.Series, n: int) -> pd.Series:
        return s.groupby(self.groups).shift(n)

    def rolling(self, s: pd.Series, n: int, how: str) -> pd.Series:
        r = s.groupby(self.groups).rolling(n, min_periods=n)
        out = getattr(r, how)()
        return out.reset_index(level=0, drop=True).reindex(s.index)


def _as_bool(x) -> pd.Series:
    if isinstance(x, pd.Series):
        if x.dtype == bool:
            return x
        return x.fillna(0).astype(float) != 0
    return x


def _int_arg(node: ast.AST, fn: str) -> int:
    if not (isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool)):
        raise RuleError(f"{fn}(): window/shift must be an integer literal")
    n = node.value
    if n < 1 or n > MAX_LOOKBACK:
        raise RuleError(f"{fn}(): n must be between 1 and {MAX_LOOKBACK} (no look-ahead)")
    return n


class RuleCompiler:
    """Compiles a rule string once; `evaluate(df)` returns a boolean Series."""

    FUNCS = ("prev", "cross_above", "cross_below", "highest", "lowest", "mean", "rising", "falling", "abs")

    def __init__(self, expr: str, columns: set[str] | None = None):
        self.expr = expr.strip()
        if not self.expr:
            raise RuleError("empty rule")
        try:
            self.tree = ast.parse(self.expr, mode="eval")
        except SyntaxError as exc:
            raise RuleError(f"syntax error in rule '{expr}': {exc.msg}") from None
        self.names: set[str] = set()
        self._check(self.tree.body)
        if columns is not None:
            missing = {ALIASES.get(n, n) for n in self.names} - columns
            if missing:
                raise RuleError(f"rule references unknown features: {sorted(missing)}")

    # -- static validation ---------------------------------------------------
    def _check(self, node: ast.AST) -> None:
        if isinstance(node, ast.BoolOp):
            for v in node.values:
                self._check(v)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub)):
            self._check(node.operand)
        elif isinstance(node, ast.Compare):
            if not all(type(op) in _CMP for op in node.ops):
                raise RuleError("unsupported comparison operator")
            self._check(node.left)
            for c in node.comparators:
                self._check(c)
        elif isinstance(node, ast.BinOp):
            if type(node.op) not in _BIN:
                raise RuleError("unsupported arithmetic operator")
            self._check(node.left)
            self._check(node.right)
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in self.FUNCS:
                raise RuleError(f"function not allowed: {ast.unparse(node.func)}")
            if node.keywords:
                raise RuleError("keyword arguments not allowed")
            fn = node.func.id
            arity = {"prev": 2, "cross_above": 2, "cross_below": 2, "highest": 2, "lowest": 2, "mean": 2,
                     "rising": 2, "falling": 2, "abs": 1}[fn]
            if len(node.args) != arity:
                raise RuleError(f"{fn}() takes {arity} arguments")
            if fn in ("prev", "highest", "lowest", "mean", "rising", "falling"):
                self._check(node.args[0])
                _int_arg(node.args[1], fn)
            else:
                for a in node.args:
                    self._check(a)
        elif isinstance(node, ast.Name):
            if node.id in self.FUNCS:
                raise RuleError(f"'{node.id}' is a function")
            self.names.add(node.id)
        elif isinstance(node, ast.Constant):
            if not isinstance(node.value, (int, float, bool)):
                raise RuleError("only numeric constants allowed")
        else:
            raise RuleError(f"syntax not allowed in rules: {type(node).__name__}")

    # -- evaluation ----------------------------------------------------------
    def evaluate(self, df: pd.DataFrame) -> pd.Series:
        df = df.sort_values(["symbol", "trading_date"]) if not df.index.is_monotonic_increasing else df
        ctx = _Ctx(df)
        out = self._eval(self.tree.body, ctx)
        if not isinstance(out, pd.Series):
            out = pd.Series(bool(out), index=df.index)
        return _as_bool(out).fillna(False).astype(bool)

    def _eval(self, node: ast.AST, ctx: _Ctx):
        if isinstance(node, ast.BoolOp):
            vals = [_as_bool(self._eval(v, ctx)) for v in node.values]
            res = vals[0]
            for v in vals[1:]:
                res = (res & v) if isinstance(node.op, ast.And) else (res | v)
            return res
        if isinstance(node, ast.UnaryOp):
            v = self._eval(node.operand, ctx)
            return ~_as_bool(v) if isinstance(node.op, ast.Not) else -v
        if isinstance(node, ast.Compare):
            left = self._eval(node.left, ctx)
            res = None
            for op, comp in zip(node.ops, node.comparators):
                right = self._eval(comp, ctx)
                part = _CMP[type(op)](left, right)
                if isinstance(left, pd.Series) or isinstance(right, pd.Series):
                    # NaN comparisons are False (unknown -> no signal)
                    pass
                res = part if res is None else (res & part)
                left = right
            return res
        if isinstance(node, ast.BinOp):
            return _BIN[type(node.op)](self._eval(node.left, ctx), self._eval(node.right, ctx))
        if isinstance(node, ast.Name):
            col = ALIASES.get(node.id, node.id)
            if col not in ctx.df.columns:
                raise RuleError(f"unknown feature '{node.id}'")
            s = ctx.df[col]
            return s.astype("float64") if s.dtype == bool else s
        if isinstance(node, ast.Constant):
            return float(node.value) if isinstance(node.value, bool) else node.value
        if isinstance(node, ast.Call):
            return self._call(node, ctx)
        raise RuleError(f"cannot evaluate {type(node).__name__}")

    def _series(self, node, ctx) -> pd.Series:
        v = self._eval(node, ctx)
        if not isinstance(v, pd.Series):
            v = pd.Series(float(v), index=ctx.df.index)
        return v.astype("float64")

    def _call(self, node: ast.Call, ctx: _Ctx):
        fn = node.func.id
        if fn == "abs":
            return self._eval(node.args[0], ctx).abs()
        if fn in ("cross_above", "cross_below"):
            a, b = self._series(node.args[0], ctx), self._series(node.args[1], ctx)
            diff = a - b
            prev = ctx.shift(diff, 1)
            if fn == "cross_above":
                return (diff > 0) & (prev <= 0)
            return (diff < 0) & (prev >= 0)
        x = self._series(node.args[0], ctx)
        n = node.args[1].value
        if fn == "prev":
            return ctx.shift(x, n)
        if fn == "highest":
            return ctx.rolling(x, n, "max")
        if fn == "lowest":
            return ctx.rolling(x, n, "min")
        if fn == "mean":
            return ctx.rolling(x, n, "mean")
        if fn == "rising":
            return x > ctx.shift(x, n)
        if fn == "falling":
            return x < ctx.shift(x, n)
        raise RuleError(fn)


def compile_rule(expr: str, columns: set[str] | None = None) -> RuleCompiler:
    return RuleCompiler(expr, columns)


def evaluate_rule(expr: str, df: pd.DataFrame) -> pd.Series:
    return RuleCompiler(expr, set(df.columns)).evaluate(df)


RuleFn = Callable[[pd.DataFrame], pd.Series]
_ = np  # numpy kept for downstream users of this module
