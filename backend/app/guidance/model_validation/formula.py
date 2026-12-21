"""Independent calculation from original cells, separate from the solver's affine expansion."""
from __future__ import annotations

import ast
from fractions import Fraction
import math
import operator

import numpy as np
from scipy.linalg import lstsq
from scipy.optimize import lsq_linear

from app.guidance.formula import parse_formula
from app.guidance.formula_sheet import FormulaSheet
from app.guidance.model_validation.contracts import finite_number
from app.guidance.model_validation.regression import original_line_pairs


def _direct(expr, env):
    """Substitute numbers into the admitted arithmetic tree, without using the solver's columns."""
    if isinstance(expr, ast.Constant):
        return np.float64(expr.value)
    if isinstance(expr, ast.Name):
        return env[expr.id]
    if isinstance(expr, ast.UnaryOp):
        v = _direct(expr.operand, env)
        return -v if isinstance(expr.op, ast.USub) else v
    if isinstance(expr, ast.BinOp):
        op = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
              ast.Div: operator.truediv, ast.Pow: operator.pow}[type(expr.op)]
        return op(_direct(expr.left, env), _direct(expr.right, env))
    if isinstance(expr, ast.Call):
        args = [_direct(a, env) for a in expr.args]
        name = expr.func.id
        if name == "window":
            x, start, stop = args
            if np.any(stop <= start):
                raise ValueError("窗口区间不完整。")
            return np.where((x >= start) & (x < stop), 1., 0.)
        if name == "pulse":
            x, start, width, period = args
            if np.any(width <= 0) or np.any(width > period):
                raise ValueError("周期与宽度不符。")
            return np.where(np.remainder(x-start, period) < width, 1., 0.)
        return {"exp": np.exp, "log": np.log, "sqrt": np.sqrt, "sin": np.sin, "cos": np.cos,
                "min": np.minimum, "max": np.maximum, "abs": np.abs}[name](*args)
    raise ValueError("公式未能复算。")


def _components(spec, xs, k, params, *, source=False):
    constants = {"pi": math.pi, "k": k, **params}
    return {term.name: np.zeros_like(xs) + _direct(
        term.expression, {**constants, "t": xs if source else xs-term.lag},
    ) for term in spec.terms}


def _reference(spec, xs, ys, k):
    """Probe zero and all unit vectors. Solve independently by pivoted QR or trust-region bounds."""
    if not spec.names:
        return {}, {}
    n = len(spec.names)
    probes = np.vstack([np.zeros(n), np.eye(n)])
    values = _components(spec, xs[None, :], k, {key: probes[:, i:i+1] for i, key in enumerate(spec.names)})
    total = sum(values.values())
    matrix = (total[1:]-total[0]).T
    b = ys-total[0]
    scale = np.linalg.norm(matrix, axis=0)
    if np.any(scale == 0):
        raise ValueError("原表公式存在不可辨识的参数。")
    a = matrix/scale
    sol, _, rank, _ = lstsq(a, b, lapack_driver="gelsy")
    if rank != n or np.linalg.cond(a) > 1e8:
        raise ValueError("无法从原表稳定地唯一确定系数。")
    limits = np.array([spec.bounds[key] for key in spec.names]).T
    lo, hi = limits * scale
    unit = float(np.linalg.norm(b))
    if np.any(sol < lo) or np.any(sol > hi):
        size = unit or 1.
        ref = lsq_linear(a, b/size, bounds=(lo/size, hi/size), method="trf", tol=1e-14, max_iter=500)
        if not ref.success:
            raise ValueError("原表边界复算未收敛。")
        # The trust-region iterate is strictly interior. Identify the limiting
        # face by a projected step and refit the free variables on that face.
        sol = ref.x*size
        projected = np.clip(sol - a.T@(a@sol-b), lo, hi)
        fixed = (projected == lo) | (projected == hi)
        sol[fixed] = projected[fixed]
        if not fixed.all():
            rhs = b - a[:, fixed]@sol[fixed]
            sol[~fixed] = lstsq(a[:, ~fixed], rhs, lapack_driver="gelsy")[0]
    # Projected gradient is zero at the constrained minimum of a convex quadratic.
    grad = a.T@(a@sol-b)
    unit = max(unit, float(np.linalg.norm(a@sol)))
    if np.max(abs(sol-np.clip(sol-grad, lo, hi))) > 1e-10*unit:
        raise ValueError("最小二乘一阶最优性未通过。")
    result = np.clip(sol/scale, *limits)
    result[sol == lo] = limits[0, sol == lo]
    result[sol == hi] = limits[1, sol == hi]
    # Convert the uncertainty of the response back to each coefficient's units.
    tolerances = 1e-10*unit/scale
    return (dict(zip(spec.names, result.tolist(), strict=True)),
            dict(zip(spec.names, tolerances.tolist(), strict=True)))


def _metrics(errors):
    return {"rmse": math.sqrt(math.fsum(float(r)**2 for r in errors) / len(errors)),
            "max_abs_residual": float(max(abs(errors)))}


def _compare(actual, expected, path="fit", *, atol=0., rtol=1e-9):
    if isinstance(expected, dict):
        if isinstance(actual, dict) and actual.keys() == expected.keys():
            for key, value in expected.items():
                _compare(actual[key], value, f"{path}.{key}", atol=atol, rtol=rtol)
            return
    elif isinstance(expected, list):
        if isinstance(actual, list) and len(actual) == len(expected):
            for i, value in enumerate(expected):
                _compare(actual[i], value, f"{path}[{i}]", atol=atol, rtol=rtol)
            return
    elif type(expected) is float:
        exact = path.endswith((".k", ".x", ".selected"))
        if finite_number(actual) and (actual == expected or (
                not exact and math.isclose(actual, expected, rel_tol=rtol, abs_tol=atol))):
            return
    elif type(actual) is type(expected) and actual == expected:
        return
    raise ValueError(f"原表和公式复算不符：{path}")


def _check_recorded(spec, xs, ys, value):
    """Check internal arithmetic separately from solver-to-solver uncertainty."""
    params = value["parameters"]
    reread = _components(spec, xs, value["selected"], params)
    source = _components(spec, np.array(spec.points), value["selected"], params, source=True)
    for name, arr in reread.items():
        # Compare each component on its own scale, including small signals on a
        # large background. Affine expansion may change the operation order.
        tol = 1e-12 * float(max(abs(arr)))
        _compare(value["components"][name], arr.tolist(), f"components.{name}", atol=tol, rtol=1e-12)
        for i, point in enumerate(value["points"]):
            _compare(point["values"][name], float(source[name][i]), f"points[{i}].{name}", atol=tol, rtol=1e-12)
    summed = sum(np.asarray(value["components"][term.name]) for term in spec.terms)
    _compare(value["predicted"], summed.tolist(), "predicted", rtol=0.)
    errors = ys - summed
    _compare(value["residuals"], errors.tolist(), "residuals", rtol=0.)
    metrics = _metrics(errors)
    metrics["mae"] = math.fsum(abs(errors))/len(errors)
    _compare(value["metrics"], metrics, "metrics", rtol=32*np.finfo(float).eps)
    if value["scores"]:
        chosen = min(value["scores"], key=lambda row: row["rmse"])
        if chosen["k"] != value["selected"] or chosen["rmse"] != value["metrics"]["rmse"]:
            raise ValueError("选定的候选与登记误差不一致。")


def _verify_numbers(spec, xs, ys, value):
    scores, best = [], None
    for k in spec.grid or (None,):
        params, tolerances = _reference(spec, xs, ys, k)
        components = _components(spec, xs, k, params)
        pred = sum(components.values())
        errors = ys-pred
        metrics = _metrics(errors)
        metrics["mae"] = math.fsum(abs(errors))/len(errors)
        if k is not None:
            scores.append({"k": k, "rmse": metrics["rmse"]})
        if best is None or metrics["rmse"] < best["metrics"]["rmse"]:
            best_tolerances = tolerances
            best = dict(kind="additive_formula", selected=k, parameters=params, rank=len(params),
                        components={key: v.tolist() for key, v in components.items()},
                        predicted=pred.tolist(), residuals=errors.tolist(), metrics=metrics)
    if len(scores) > 1:
        first, second = sorted(v["rmse"] for v in scores)[:2]
        if second-first <= 1e-10*max(max(abs(ys)), second):
            raise ValueError("复核不能唯一确定候选。")
    source = _components(spec, np.array(spec.points), best["selected"], best["parameters"], source=True)
    points = [{"x": x, "values": {key: float(v[i]) for key, v in source.items()}} for i,x in enumerate(spec.points)]
    best.update(x=xs.tolist(), observed=ys.tolist(), points=points, scores=scores,
                baseline_metrics=_metrics(ys-math.fsum(ys)/len(ys)))
    # A unit-independent absolute tolerance would accept wholesale changes to
    # small observations. Only the comparison between two solves needs slack.
    amplitude = max(max(abs(ys)), max(map(abs, best["predicted"])))
    if not isinstance(value, dict) or value.keys() != best.keys():
        raise ValueError("公式结果字段不完整。")
    for key, expected in best.items():
        if key != "parameters":
            _compare(value[key], expected, f"fit.{key}", atol=1e-11*amplitude)
    params = value["parameters"]
    if not isinstance(params, dict) or params.keys() != best["parameters"].keys():
        raise ValueError("登记系数与公式不一致。")
    for name, param in best["parameters"].items():
        actual = params[name]
        _compare(actual, param, f"parameters.{name}", atol=best_tolerances[name])
        lo, hi = spec.bounds[name]
        if not lo <= actual <= hi:
            raise ValueError(f"登记系数 {name} 超出确认的边界。")
    _check_recorded(spec, xs, ys, value)
    return {"observations": len(xs), "parameters": best["parameters"], "selected": best["selected"],
            "candidate_count": len(scores), "metrics": best["metrics"], "points": points}


def check_formula(*, root, model, nodes, node, value):
    from app.guidance.confirmation import load_confirmation
    from app.guidance.confirmed_model import check_equivalence

    record, sheet = load_confirmation(root)
    if not isinstance(sheet, FormulaSheet):
        raise ValueError("公式结果必须来自已确认的公式方案。")
    check_equivalence(record, sheet, model)
    sheet.check_execution(nodes, node)
    draft = sheet.draft
    pairs = original_line_pairs(root, sheet.source, nodes[0].parameters, draft.x, draft.y, "")
    spec = parse_formula(**draft.arguments)
    for key, raw in zip(("x", "observed"), zip(*pairs), strict=True):
        column = value.get(key) if isinstance(value, dict) else None
        if (not isinstance(column, list) or len(column) != len(raw)
                or any(not finite_number(v) or Fraction(str(v)) != original
                       for v, original in zip(column, raw, strict=True))):
            raise ValueError(f"{key} 列与原始观测或其精度不符。")
    xs, ys = np.array(pairs, dtype=float).T
    with np.errstate(all="raise"):
        try:
            return _verify_numbers(spec, xs, ys, value)
        except (ArithmeticError, np.linalg.LinAlgError) as exc:
            raise ValueError("原表公式复算的精度不足。") from exc
