"""Joint least squares of delayed additive components. Never evaluate input as Python."""
from __future__ import annotations

import ast

import numpy as np
from scipy.optimize import lsq_linear

from app.guidance.formula import parse_formula
from app.guidance.operator_runtimes.regression import fit_design
from app.guidance.operator_runtimes.residual_metrics import residual_metrics


def _window(t, start, stop):
    if np.any(stop <= start):
        raise ValueError("window 的结束位置应大于开始位置。")
    return ((start <= t) & (t < stop)).astype(float)


def _pulse(t, start, width, period):
    if np.any((width <= 0) | (width > period)):
        raise ValueError("pulse 宽度必须大于零且不超过周期。")
    return (((t-start) % period) < width).astype(float)


_VECTOR = {"abs": np.abs, "min": np.minimum, "max": np.maximum, "sin": np.sin, "cos": np.cos,
           "exp": np.exp, "log": np.log, "sqrt": np.sqrt, "window": _window, "pulse": _pulse}


def _columns(node, env):
    """Sparse affine representation. The empty key denotes a known, fixed offset."""
    if isinstance(node, ast.Constant):
        return {"": np.float64(node.value)}
    if isinstance(node, ast.Name):
        return {"": env[node.id]} if node.id in env else {node.id: np.float64(1)}
    if isinstance(node, ast.UnaryOp):
        columns = _columns(node.operand, env)
        return {k: -v for k, v in columns.items()} if isinstance(node.op, ast.USub) else columns
    if isinstance(node, ast.Call):
        return {"": _VECTOR[node.func.id](*(_columns(arg, env)[""] for arg in node.args))}
    left, right = _columns(node.left, env), _columns(node.right, env)
    if isinstance(node.op, (ast.Add, ast.Sub)):
        sign = 1 if isinstance(node.op, ast.Add) else -1
        for key, v in right.items():
            left[key] = left.get(key, 0) + sign*v
        return left
    if isinstance(node.op, ast.Mult):
        if left.keys() == {""}:
            left, right = right, left
        return {k: v*right[""] for k, v in left.items()}
    if isinstance(node.op, ast.Div):
        return {k: v/right[""] for k, v in left.items()}
    if isinstance(node.op, ast.Pow):
        return {"": np.power(left[""], right[""])}
    raise ValueError("无法构造已确认的线性设计矩阵。")


def _parts(spec, t, candidate, *, source=False):
    parts = {}
    for term in spec.terms:
        env = {"t": t if source else t-term.lag, "k": candidate, "pi": np.float64(np.pi)}
        values = _columns(term.expression, env)
        if any(not np.all(np.isfinite(v)) or np.any(np.abs(v) > 1e100) for v in values.values()):
            raise ValueError("公式值不是有限数或量级过大。")
        parts[term.name] = values
    return parts


def _values(parts, coeff, t):
    return {name: (np.zeros_like(t) + sum(v * (coeff[key] if key else 1) for key, v in terms.items()))
            for name, terms in parts.items()}


def _estimate(spec, x, y, k):
    parts = _parts(spec, x, k)
    total = {key: np.zeros_like(x) for key in ("", *spec.names)}
    for columns in parts.values():
        for key, values in columns.items():
            total[key] += values
    coeff = {}
    if spec.names:
        matrix = np.column_stack([total[name] for name in spec.names])
        scale = np.linalg.norm(matrix, axis=0)
        if np.any(scale == 0):
            raise ValueError("有系数在观测中不起作用，无法唯一辨识，请检查公式、候选与数据范围。")
        scaled = matrix/scale
        if np.linalg.cond(scaled) > 1e8:
            raise ValueError("参数不能稳定地唯一辨识，请固定部分参数或更换独立观测。")
        target = y-total[""]
        limits = np.array([spec.bounds[key] for key in spec.names]).T
        if np.isfinite(limits).any():
            # BVLS uses an absolute optimality tolerance. Keep its target and
            # constraints in the same dimensionless units even for tiny signals.
            unit = float(max(abs(target))) or 1.
            fit = lsq_linear(scaled, target/unit, bounds=limits*scale/unit, method="bvls", tol=1e-12)
            if not fit.success:
                raise ValueError("含边界的最小二乘未收敛。")
            estimate = np.clip(fit.x*unit/scale, *limits)
            for side, mask in zip(limits, (-1, 1), strict=True):
                active = fit.active_mask == mask
                estimate[active] = side[active]
        else:
            fit = fit_design(scaled, target)
            if fit["rank"] != len(spec.names):
                raise ValueError("设计矩阵不满秩，无法唯一确定系数。")
            estimate = np.asarray(fit["coefficients"])/scale
        coeff = dict(zip(spec.names, estimate.tolist(), strict=True))
    values = _values(parts, coeff, x)
    pred = sum(values.values())
    residuals = y-pred
    metrics = residual_metrics(residuals)
    metrics["mae"] = float(np.mean(abs(residuals)))
    return dict(selected=k, parameters=coeff, rank=len(coeff), metrics=metrics,
                components={name: v.tolist() for name, v in values.items()},
                predicted=pred.tolist(), residuals=residuals.tolist())


def additive_formula(*, inputs, parameters, random_seed, work_dir):
    spec = parse_formula(**parameters)
    x, y = (np.asarray(inputs[key], dtype=float) for key in ("x", "y"))
    if x.shape != y.shape or x.ndim != 1 or not np.all(np.isfinite(y)) or np.any(abs(y) > 1e100):
        raise ValueError("两列观测必须等长、有限且量级可计算。")
    spec.check_range(x)
    with np.errstate(all="raise"):
        try:
            best = None
            scores = []
            for k in spec.grid or (None,):
                candidate = _estimate(spec, x, y, k)
                score = candidate["metrics"]["rmse"]
                if k is not None:
                    scores.append({"k": k, "rmse": score})
                if best is None or score < best["metrics"]["rmse"]:
                    best = candidate
            if len(scores) > 1:
                first, second = sorted(item["rmse"] for item in scores)[:2]
                if second-first <= 1e-10*max(np.max(abs(y)), second):
                    raise ValueError("候选误差并列或过于接近，不能唯一选择 k。请核对假设或补充观测。")
            points = np.array(spec.points)
            parts = _parts(spec, points, best["selected"], source=True)
            targets = _values(parts, best["parameters"], points)
            best.update(kind="additive_formula", x=x.tolist(), observed=y.tolist(), scores=scores,
                        baseline_metrics=residual_metrics(y-y.mean()),
                        points=[{"x": t, "values": {key: float(v[i]) for key, v in targets.items()}}
                                for i, t in enumerate(spec.points)])
        except (FloatingPointError, np.linalg.LinAlgError, OverflowError) as exc:
            raise ValueError("公式在观测、候选或取值点处无定义，或数值不稳定。") from exc
    return {"fit": best}
