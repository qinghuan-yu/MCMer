"""NumPy/SciPy execution on the selected table only. No evaluation of source text."""
from __future__ import annotations

import ast
from decimal import Decimal, InvalidOperation

import numpy as np
from scipy.integrate import cumulative_trapezoid, trapezoid

from app.guidance.science import COORDINATE, LIMIT, MAX_COLUMNS, MAX_ROWS, parse_steps

BINARY = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide, ast.Pow: np.power}
FUNCTIONS = {
    "np.abs": np.abs, "np.sqrt": np.sqrt, "np.log": np.log, "np.log10": np.log10, "np.exp": np.exp,
    "np.sin": np.sin, "np.cos": np.cos, "np.minimum": np.minimum, "np.maximum": np.maximum,
    "np.min": np.min, "np.max": np.max, "np.mean": np.mean, "np.median": np.median,
    "np.std": np.std, "np.var": np.var, "np.sum": np.sum, "np.cumsum": np.cumsum,
    "np.diff": np.diff, "np.dot": np.dot, "np.gradient": np.gradient, "np.percentile": np.percentile,
    "np.linalg.norm": np.linalg.norm, "np.trapezoid": getattr(np, "trapezoid", trapezoid),
    "scipy.integrate.cumulative_trapezoid": cumulative_trapezoid,
}


def _finite(value):
    if not np.all(np.isfinite(value)) or np.any(np.abs(value) > LIMIT):
        raise ValueError("数值超出可复核范围，请检查定义域和单位。")
    return value


def _column(raw):
    numbers = []
    for index, cell in enumerate(raw, 2):
        try:
            if type(cell) not in (int, float, str) or len(str(cell)) > 64:
                raise ValueError()
            number = float(cell)
            if not np.isfinite(number) or abs(number) > LIMIT or Decimal(str(cell)) != Decimal(str(number)):
                raise ValueError()
        except (ArithmeticError, InvalidOperation, ValueError):
            raise ValueError(f"原表第 {index} 行需要精度可保留的有限数值。") from None
        numbers.append(number)
    return np.asarray(numbers, dtype=np.float64)


def _compute(node, env):
    if isinstance(node, ast.Name):
        return env[node.id]
    if isinstance(node, ast.Constant):
        return np.float64(node.value)
    if isinstance(node, ast.Attribute):
        return np.float64(np.pi)
    if isinstance(node, ast.UnaryOp):
        value = _compute(node.operand, env)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp):
        return _finite(BINARY[type(node.op)](_compute(node.left, env), _compute(node.right, env)))
    name = ast.unparse(node.func)
    args = [_compute(arg, env) for arg in node.args]
    if name in COORDINATE and not np.all(np.diff(args[1]) > 0):
        raise ValueError("积分和梯度的坐标必须严格递增，请检查重复、乱序或精度。")
    if name == "np.percentile" and not 0 <= args[1] <= 100:
        raise ValueError("百分位参数须在 0 至 100 之间。")
    return _finite(FUNCTIONS[name](*args))


def numpy_steps(*, inputs, parameters, random_seed, work_dir):
    table = inputs["table"]
    if (not isinstance(table, dict) or not 1 <= len(table) <= MAX_COLUMNS
            or any(not isinstance(row, list) or not 2 <= len(row) <= MAX_ROWS for row in table.values())
            or len({len(v) for v in table.values()}) != 1):
        raise ValueError("需要长度相同的原始列。")
    steps = parse_steps(list(table), len(next(iter(table.values()))), **parameters)
    env = {alias: _column(values) for alias, values in table.items()}
    result = dict(kind="numpy_steps", columns={key: v.tolist() for key, v in env.items()},
                  steps=[], outputs=parameters["outputs"])
    with np.errstate(all="raise"):
        for index, step in enumerate(steps, 1):
            try:
                value = _compute(step.tree, env)
                if np.shape(value) != ((step.length,) if step.length else ()):
                    raise ValueError("计算结果与核准的维度不同。")
            except ArithmeticError as exc:
                raise ValueError(f"第 {index} 步 {step.name} 的定义域、除数或数值量级有误。") from exc
            except ValueError as exc:
                raise ValueError(f"第 {index} 步 {step.name}，{exc}") from exc
            env[step.name] = value
            result["steps"].append(dict(name=step.name, expression=step.expression,
                                        inputs=list(step.inputs), value=value.tolist()))
    return {"calculation": result}
