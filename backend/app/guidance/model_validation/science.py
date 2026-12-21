"""Reconstruct vector operations with scalar Python math, without trusting the operator's table or intermediates."""
from __future__ import annotations

import ast
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import accumulate
import math
import operator
import statistics

from app.guidance.science import LIMIT, parse_steps


def _map(function, *args):
    rows = next((x for x in args if isinstance(x, list)), None)
    if rows is None:
        return function(*args)
    return [function(*(v[i] if isinstance(v, list) else v for v in args)) for i in range(len(rows))]


def _decimal(x):
    if isinstance(x, Fraction):
        return Decimal(x.numerator) / Decimal(x.denominator)
    return Decimal(str(x))


def _unary(name, x):
    # Keep sums and differences at wide precision. Transcendentals only need
    # guard digits for the comparison against the external float64 result.
    with localcontext(prec=64):
        if name in {"np.sin", "np.cos"}:
            return _decimal((math.sin if name == "np.sin" else math.cos)(float(x)))
        return {"np.sqrt": Decimal.sqrt, "np.log": Decimal.ln, "np.log10": Decimal.log10,
                "np.exp": Decimal.exp, "np.abs": abs}[name](x)


def _apply(name, x, y=None):
    if name in {"np.sqrt", "np.sin", "np.cos", "np.exp", "np.log", "np.log10", "np.abs"}:
        return _map(lambda value: _unary(name, value), x)
    if name in {"np.minimum", "np.maximum"}:
        return _map(min if name == "np.minimum" else max, x, y)
    reductions = {"np.sum": sum, "np.mean": lambda row: sum(row)/len(row), "np.median": statistics.median,
                  "np.max": max, "np.min": min, "np.linalg.norm": lambda row: _unary("np.sqrt", sum(a*a for a in row))}
    if name in reductions:
        return reductions[name](x)
    if name in {"np.std", "np.var"}:
        mean = sum(x)/len(x)
        variance = sum((v-mean)**2 for v in x)/len(x)
        return variance if name == "np.var" else _unary("np.sqrt", variance)
    if name == "np.dot":
        return sum(a*b for a, b in zip(x, y, strict=True))
    if name == "np.diff":
        return [b-a for a, b in zip(x, x[1:])]
    if name == "np.cumsum":
        return list(accumulate(x))
    if name == "np.percentile":
        if not 0 <= y <= 100:
            raise ValueError("百分位超出范围。")
        values = sorted(x)
        index = y/100 * (len(x)-1)
        weight = index-math.floor(index)
        return (1-weight)*values[math.floor(index)] + weight*values[math.ceil(index)]
    widths = [b-a for a, b in zip(y, y[1:])]
    if min(widths) <= 0:
        raise ValueError("积分或求导坐标未严格递增。")
    if name == "np.gradient":
        # Derivative of the local quadratic through the neighboring three samples.
        slopes = [(x[i+1]-x[i])/h for i, h in enumerate(widths)]
        interior = [(slopes[i]*widths[i+1]+slopes[i+1]*widths[i])/(widths[i]+widths[i+1])
                    for i in range(len(slopes)-1)]
        return [slopes[0], *interior, slopes[-1]]
    areas = [h*(x[i]/2 + x[i+1]/2) for i, h in enumerate(widths)]
    if name == "np.trapezoid":
        return sum(areas)
    if name == "scipy.integrate.cumulative_trapezoid":
        return list(accumulate(areas))
    raise ValueError("没有可用的独立复核方法。")


def _reference(expr, source):
    if isinstance(expr, ast.Name):
        return source[expr.id]
    if isinstance(expr, ast.Constant):
        return _decimal(expr.value)
    if isinstance(expr, ast.Attribute):
        return _decimal(math.pi)
    if isinstance(expr, ast.UnaryOp):
        return _map(operator.neg if isinstance(expr.op, ast.USub) else operator.pos, _reference(expr.operand, source))
    if isinstance(expr, ast.BinOp):
        operations = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
                      ast.Div: operator.truediv, ast.Pow: operator.pow}
        return _map(operations[type(expr.op)], _reference(expr.left, source), _reference(expr.right, source))
    return _apply(ast.unparse(expr.func), *(_reference(arg, source) for arg in expr.args))


def _numeric(x):
    return type(x) in (float, int) and abs(x) <= LIMIT and math.isfinite(x)


def _compare(expected, actual, name, *, original=False):
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            raise ValueError(f"{name} 复核时长度不同。")
        for i, (a, b) in enumerate(zip(expected, actual, strict=True), 1):
            _compare(a, b, f"{name} 第 {i} 项", original=original)
    elif not _numeric(actual):
        raise ValueError(f"{name} 缺少有限数值。")
    elif original:
        if Fraction(str(actual)) != Fraction(str(expected)):
            raise ValueError(f"{name} 与原表数值不一致。")
    elif not expected.is_finite() or abs(expected-_decimal(actual)) > Decimal("2e-11")*abs(expected):
        raise ValueError(f"{name} 与原表复算结果不一致，请检查精度和量级。")


def verify_steps(columns, code, outputs, value):
    # The admitted decimal inputs may span subnormal float64 up to 1e100.
    # Binary64 replay would wrongly certify (u + 1e16) - 1e16 for small u.
    with localcontext(prec=460):
        return _verify(columns, code, outputs, value)


def _verify(columns, code, outputs, value):
    count = len(next(iter(columns.values())))
    program = parse_steps(list(columns), count, code, outputs)
    if (not isinstance(value, dict) or set(value) != {"kind", "columns", "steps", "outputs"}
            or value["kind"] != "numpy_steps" or value["outputs"] != outputs
            or not isinstance(value["steps"], list) or len(value["steps"]) != len(program)
            or not isinstance(value["columns"], dict) or value["columns"].keys() != columns.keys()):
        raise ValueError("工作区的输入、计算步骤或输出范围已改变。")
    source = {}
    for name, column in columns.items():
        _compare(column, value["columns"][name], name, original=True)
        source[name] = [_decimal(x) for x in column]
    checked = 0
    for expected, actual in zip(program, value["steps"], strict=True):
        if (not isinstance(actual, dict) or set(actual) != {"name", "expression", "inputs", "value"}
                or actual["name"] != expected.name or actual["expression"] != expected.expression
                or actual["inputs"] != list(expected.inputs)):
            raise ValueError("步骤或其依赖与批准的方案不符。")
        try:
            reference = _reference(expected.tree, source)
        except (ArithmeticError, ValueError) as exc:
            raise ValueError(f"不能独立复算 {expected.name}，请核对定义域和精度。") from exc
        _compare(reference, actual["value"], expected.name)
        source[expected.name] = reference
        checked += expected.length or 1
    return {"observations": count, "step_count": len(program), "values_checked": checked,
            "outputs": {name: _map(float, source[name]) for name in outputs}}


def check_science(*, root, model, nodes, node, value):
    from app.guidance.confirmation import load_confirmation
    from app.guidance.confirmed_model import check_equivalence
    from app.guidance.science_sheet import ScienceSheet

    record, sheet = load_confirmation(root)
    if not isinstance(sheet, ScienceSheet):
        raise ValueError("缺少科学计算的原始确认条件。")
    check_equivalence(record, sheet, model)
    sheet.check_execution(nodes, node)
    return verify_steps(sheet.originals(root), sheet.draft.code, sheet.draft.outputs, value)
