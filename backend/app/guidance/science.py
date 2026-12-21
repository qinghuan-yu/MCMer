"""A bounded subset of Python arithmetic shared by plan review and two evaluators."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from decimal import Decimal
import keyword
import math
import re

OPERATOR = "science.numpy_steps"
MAX_COLUMNS = 12
MAX_STEPS = 20
MAX_ROWS = 1000
LIMIT = 1e100
REDUCTIONS = frozenset(("np.min", "np.max", "np.sum", "np.mean", "np.std", "np.var", "np.median", "np.linalg.norm"))
ELEMENTWISE = frozenset(("np.sqrt", "np.exp", "np.log", "np.log10", "np.sin", "np.cos", "np.abs"))
PAIRWISE = frozenset(("np.minimum", "np.maximum"))
COORDINATE = frozenset(("np.gradient", "np.trapezoid", "scipy.integrate.cumulative_trapezoid"))
UNARY = REDUCTIONS | ELEMENTWISE | {"np.cumsum", "np.diff"}
BINARY = PAIRWISE | COORDINATE | {"np.dot", "np.percentile"}
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")
DECIMAL = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?")


@dataclass(frozen=True)
class Step:
    name: str
    expression: str
    inputs: tuple[str, ...]
    tree: ast.expr
    length: int  # 0 means a scalar, never an empty array.


def _name(name):
    if (not isinstance(name, str) or not IDENTIFIER.fullmatch(name) or keyword.iskeyword(name)
            or name in {"np", "scipy"} or "__" in name):
        raise ValueError("变量名请用字母开头，最多 40 个字母、数字或下划线，不能用关键字、np 或 scipy。")


def _lengths(a, b):
    if a and b and a != b:
        raise ValueError("两个向量长度不同，不能逐项运算。")
    return max(a, b)


def _check(node, text, symbols, inputs, depth=0):
    """Admit only literal numbers, known names and exact, positional numeric calls."""
    if depth > 12:
        raise ValueError("嵌套层数过多，请拆成几步。")
    def visit(child):
        return _check(child, text, symbols, inputs, depth+1)

    if isinstance(node, ast.Constant) and type(node.value) in (float, int):
        token = ast.get_source_segment(text, node)
        if (not DECIMAL.fullmatch(token) or not math.isfinite(node.value) or abs(node.value) > LIMIT
                or Decimal(token) != Decimal(str(float(node.value)))):
            raise ValueError("常数需要可精确往返的有限十进制数，请检查精度或调整单位。")
        return 0
    if isinstance(node, ast.Name):
        if node.id not in symbols:
            raise ValueError(f"变量 {node.id} 尚未绑定原始列或前序步骤。")
        inputs.setdefault(node.id, None)
        return symbols[node.id]
    if isinstance(node, ast.Attribute) and ast.unparse(node) == "np.pi":
        return 0
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return visit(node.operand)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)):
        if isinstance(node.op, ast.Pow) and not (
                isinstance(node.right, ast.Constant) and type(node.right.value) is int and 1 <= node.right.value <= 8):
            raise ValueError("乘方仅允许 1 至 8 的整数常量指数。")
        return _lengths(visit(node.left), visit(node.right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and not node.keywords:
        name = ast.unparse(node.func)
        if (name in UNARY and len(node.args) == 1) or (name in BINARY and len(node.args) == 2):
            lengths = [visit(arg) for arg in node.args]
            n = lengths[0]
            if name in ELEMENTWISE:
                return n
            if name in PAIRWISE:
                return _lengths(*lengths)
            if not n:
                raise ValueError(f"{name} 需要向量。")
            if name in COORDINATE | {"np.dot"} and lengths[1] != n:
                raise ValueError(f"{name} 需要两个等长向量。")
            if name == "np.percentile" and lengths[1]:
                raise ValueError("百分位参数必须是标量。")
            if name in COORDINATE | {"np.diff"} and n < 2:
                raise ValueError(f"{name} 需要至少两项观测。")
            if name in {"np.diff", "scipy.integrate.cumulative_trapezoid"}:
                return n-1
            return n if name in {"np.cumsum", "np.gradient"} else 0
    raise ValueError("只允许四则、整数乘方和清单中的 NumPy 或 SciPy 数值函数，参数按位置填写。")


def parse_steps(columns, count, code, outputs):
    if not 1 <= len(columns) <= MAX_COLUMNS or len(set(columns)) != len(columns):
        raise ValueError("请绑定 1 至 12 个不重复的数值列。")
    if not 2 <= count <= MAX_ROWS:
        raise ValueError("原表须有 2 至 1000 行观测。")
    for name in columns:
        _name(name)
    symbols = dict.fromkeys(columns, count)
    lines = [line.strip() for line in code.splitlines() if line.strip()]
    if not 1 <= len(lines) <= MAX_STEPS or len(code) > 4000:
        raise ValueError("请填写 1 至 20 步计算，总长度不超过 4000 字符。")
    if re.search(r"[^\x20-\x7e\r\n\t]|[#;\\]", code):
        raise ValueError("请使用半角算式，每行一个赋值，不接受注释或续行。")
    steps = []
    for number, line in enumerate(lines, 1):
        try:
            name, _, expression = map(str.strip, line.partition("="))
            _name(name)
            if name in symbols:
                raise ValueError("不能覆盖原始列或前面已赋值的变量。")
            if not expression or len(line) > 300:
                raise ValueError("请按 名称 = 表达式 填写，每行不超过 300 字符。")
            tree = ast.parse(expression, mode="eval").body
            if sum(1 for _ in ast.walk(tree)) > 96:
                raise ValueError("算式过长，请拆成几步。")
            inputs = {}
            length = _check(tree, expression, symbols, inputs)
            if not inputs:
                raise ValueError("每步计算必须使用原始列或前序结果，不能直接填答案。")
            steps.append(Step(name, expression, tuple(inputs), tree, length))
            symbols[name] = length
        except (SyntaxError, RecursionError, OverflowError) as exc:
            raise ValueError(f"第 {number} 步的 Python 数值表达式有误。") from exc
        except ValueError as exc:
            raise ValueError(f"第 {number} 步，{exc}") from exc
    needed = set(outputs)
    if not outputs or len(needed) != len(outputs) or not needed <= {s.name for s in steps}:
        raise ValueError("请指定不重复的输出，必须使用步骤左侧的变量名。")
    for step in reversed(steps):
        if step.name not in needed:
            raise ValueError(f"步骤 {step.name} 未用于任何输出，请删除或加入输出。")
        needed.update(step.inputs)
    if set(columns) - needed:
        raise ValueError("存在未使用的数据列，请删除多余的列绑定。")
    return steps
