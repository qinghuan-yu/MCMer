"""The reviewed notation is arithmetic only. Parsing never compiles or executes a user's program."""
from __future__ import annotations

import ast
from dataclasses import dataclass
import math
import re

OPERATOR = "regression.additive_formula"
FUNCTIONS = {"exp": 1, "log": 1, "sqrt": 1, "sin": 1, "cos": 1, "abs": 1,
             "min": 2, "max": 2, "window": 3, "pulse": 4}
CONSTANTS = {"t", "k", "pi"}
_NUMBER = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_HEAD = re.compile(rf"([\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z_0-9]{{0,23}})\s*(?:@\s*({_NUMBER}))?")


def _number(text: str) -> float:
    if not re.fullmatch(rf"[+-]?{_NUMBER}", text):
        raise ValueError("请使用有限的十进制数。")
    value = float(text)
    if not math.isfinite(value) or abs(value) > 1e12 or (value == 0 and re.search("[1-9]", text.lower().split("e")[0])):
        raise ValueError("数值过大、过小或非有限，请先统一量级。")
    return value


def _numbers(text: str, limit: int, *, grid=False) -> tuple[float, ...]:
    if not text.strip():
        return ()
    text = text.strip().replace("，", ",")
    if grid and (m := re.fullmatch(r"([+-]?[0-9]{1,12})\s*:\s*([+-]?[0-9]{1,12})", text)):
        lo, hi = map(int, m.groups())
        if not 1 <= hi - lo + 1 <= limit:
            raise ValueError(f"k 请用递增整数范围，候选最多 {limit} 个。")
        return tuple(map(float, range(lo, hi+1)))
    values = tuple(_number(item.strip()) for item in text.split(","))
    if len(values) > limit or len(set(values)) != len(values):
        raise ValueError(f"请填写不超过 {limit} 个不同的数，用逗号分隔。")
    return values


def _linear(node, symbols, depth=0):
    """Return whether a subexpression depends on free coefficients. Reject all nonlinear use."""
    if depth > 24:
        raise ValueError("公式嵌套过深。")
    child = lambda n: _linear(n, symbols, depth+1)
    if isinstance(node, ast.Constant) and type(node.value) in (float, int):
        _number(str(node.value))
        return False
    if isinstance(node, ast.Name) and re.fullmatch("[a-zA-Z][a-zA-Z0-9_]{0,23}", node.id):
        if node.id in FUNCTIONS:
            raise ValueError(f"请按函数格式使用 {node.id}。")
        symbols.add(node.id)
        return node.id not in CONSTANTS
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return child(node.operand)
    if isinstance(node, ast.BinOp):
        a, b = child(node.left), child(node.right)
        if isinstance(node.op, (ast.Add, ast.Sub)):
            return a or b
        if isinstance(node.op, ast.Mult) and not (a and b):
            return a or b
        if isinstance(node.op, ast.Div) and not b:
            return a
        if isinstance(node.op, ast.Pow) and not a and isinstance(node.right, ast.Constant):
            if type(node.right.value) is int and 0 <= node.right.value <= 8:
                return False
        raise ValueError("待估参数只能线性出现，幂限 t 等已知量的 0 至 8 次整数幂。")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        if FUNCTIONS.get(node.func.id) != len(node.args):
            raise ValueError(f"请核对函数 {node.func.id} 的名称和参数个数。")
        if any(child(arg) for arg in node.args):
            raise ValueError("函数内只能用 t、网格参数 k、pi 和常数，待估系数请放在函数外。")
        return False
    raise ValueError("公式只能使用数值、变量、四则运算、幂和支持的数学函数。")


@dataclass(frozen=True)
class Term:
    name: str
    lag: float
    expression: ast.expr


@dataclass(frozen=True)
class Formula:
    terms: tuple[Term, ...]
    names: tuple[str, ...]
    grid: tuple[float, ...]
    points: tuple[float, ...]
    bounds: dict[str, tuple[float, float]]

    def check_range(self, xs):
        if not 2 <= len(xs) <= 1000 or len(xs) < len(self.names):
            raise ValueError("观测数须为 2 至 1000 且不少于待估系数个数。")
        if any(not math.isfinite(v) or abs(v) > 1e12 for v in xs):
            raise ValueError("自变量无效，请核对原表及量级。")
        left, right = min(xs), max(xs)-max(term.lag for term in self.terms)
        if any(not left <= v <= right for v in self.points):
            raise ValueError(f"取值点须在各分量共同覆盖的原时刻范围 [{left:g}, {right:g}] 内，不能外推。")
        size = sum(1 for t in self.terms for _ in ast.walk(t.expression))
        if size*len(xs)*max(len(self.grid), 1) > 3_000_000:
            raise ValueError("候选与公式组合过大，请缩小搜索范围或简化公式。")


def _bounds(text, names):
    limits = {name: (-math.inf, math.inf) for name in names}
    if not text.strip():
        return limits
    number = rf"[+-]?{_NUMBER}"
    symbol = r"[a-zA-Z][a-zA-Z0-9_]{0,23}"
    for raw in re.split("[，,]", text):
        item = raw.strip().replace("≤", "<=").replace("≥", ">=")
        pair = re.fullmatch(rf"({number})\s*<=\s*({symbol})\s*<=\s*({number})", item)
        single = re.fullmatch(rf"({symbol})\s*(<=|>=)\s*({number})", item)
        if pair:
            name, lo, hi = pair[2], _number(pair[1]), _number(pair[3])
        elif single:
            name, op, value = single[1], single[2], _number(single[3])
            lo, hi = (value, math.inf) if op == ">=" else (-math.inf, value)
        else:
            raise ValueError("系数限制请写 a>=0、b<=3 或 0<=b<=3，多条用逗号分隔。")
        if name not in limits or lo >= hi:
            raise ValueError(f"请核对 {name} 的上下界及其是否为待估系数。")
        old_lo, old_hi = limits[name]
        if math.isfinite(old_lo) and math.isfinite(lo) or math.isfinite(old_hi) and math.isfinite(hi):
            raise ValueError(f"{name} 的同一侧边界不能重复设置。")
        limits[name] = max(old_lo, lo), min(old_hi, hi)
        if limits[name][0] >= limits[name][1]:
            raise ValueError(f"{name} 下界应小于上界，固定数值请直接代入公式。")
    return limits


def parse_formula(equations: str, grid: str = "", points: str = "", bounds: str = "") -> Formula:
    terms, labels, symbols = [], set(), set()
    for i, line in enumerate(equations.splitlines(), 1):
        if not line.strip():
            continue
        heading, _, rhs = line.partition("=")
        head = _HEAD.fullmatch(heading.strip())
        if not head or not rhs.strip() or len(line) > 600:
            raise ValueError(f"第 {i} 行请填写 分量名 = 公式 或 分量名@延迟 = 公式，每行最多 600 字。")
        name = head[1]
        if name in labels or name in CONSTANTS or name in FUNCTIONS:
            raise ValueError(f"分量名 {name} 重复或为保留字。")
        labels.add(name)
        expr = rhs.strip().replace("^", "**").replace("×", "*").replace("−", "-")
        if not re.fullmatch(r"[a-zA-Z0-9_ \t.+*/(),-]+", expr) or re.search(r"\b0[xXoObB]|[0-9]_[0-9]", expr):
            raise ValueError(f"第 {i} 行含不支持的字符或数字格式。")
        try:
            tree = ast.parse(expr, mode="eval").body
        except (SyntaxError, ValueError, RecursionError) as exc:
            raise ValueError(f"第 {i} 行数学式不完整，请检查括号和乘号。") from exc
        _linear(tree, symbols)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                _number(ast.get_source_segment(expr, node))
        terms.append(Term(name, _number(head[2] or "0"), tree))
    if not 1 <= len(terms) <= 16 or len(symbols - CONSTANTS) > 32:
        raise ValueError("请填写 1 至 16 个分量，总计最多 32 个待估系数。")
    if labels & symbols:
        raise ValueError("分量名不能当作参数或在其他公式内引用。")
    choices = _numbers(grid, 120, grid=True)
    if bool(choices) != ("k" in symbols):
        raise ValueError("使用 k 时须给出候选值，未用 k 时请清空候选。")
    names = tuple(sorted(symbols-CONSTANTS))
    return Formula(tuple(terms), names, choices, _numbers(points, 24), _bounds(bounds, names))
