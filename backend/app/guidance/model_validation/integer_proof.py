"""Exact, bounded verification of finite integer programs. No solver calls."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import product
from math import ceil, floor, lcm, prod

MAX_POINTS = 100_000
MAX_TERMS = 20_000_000


@dataclass(frozen=True)
class IntegerProof:
    objective: Fraction
    example: tuple[int, ...]
    feasible_count: int
    optimal_count: int
    candidate_count: int
    optimal_points: tuple[tuple[int, ...], ...]


class EnumerationLimit(ValueError):
    """The entire domain is not enumerable within the verification limits."""


class EmptyBox(ValueError):
    """The integer bounds contradict each other."""


def _decimal_text(value: Fraction | None) -> str | None:
    if value is None:
        return None
    # Inputs are finite base-10 numbers. Even a denominator of 2**n or
    # 5**n needs at most n decimal places, independently of ambient precision.
    with localcontext() as context:
        context.prec = len(str(abs(value.numerator))) + value.denominator.bit_length()
        return format(Decimal(value.numerator) / Decimal(value.denominator), "f")


def integer_constraint_rows(model: Mapping, candidate: Sequence) -> list[dict]:
    """Substitute an integer point into every compiled row using exact decimal arithmetic."""
    if not candidate or list(model["integrality"]) != [1] * len(candidate):
        raise ValueError("a pure integer point is required")
    if any(type(v) not in (int, float) or abs(v - round(v)) > 1e-7 for v in candidate):
        raise ValueError("non-integral candidate")
    point = tuple(round(v) for v in candidate)
    lower, upper = _limits(model, len(point))
    if any((lo is not None and x < lo) or (hi is not None and x > hi)
           for x, lo, hi in zip(point, lower, upper)):
        raise ValueError("candidate violates integer variable bounds")
    rows = []
    for label, row, low, high in zip(model["constraint_labels"], model["matrix"],
                                     model["constraint_lower"], model["constraint_upper"], strict=True):
        activity = sum(Fraction(str(a)) * x for a, x in zip(row, point, strict=True))
        lo = Fraction(str(low)) if low is not None else None
        hi = Fraction(str(high)) if high is not None else None
        if (lo is not None and activity < lo) or (hi is not None and activity > hi):
            raise ValueError(f"integer point violates constraint {label}")
        rows.append({
            "label": label, "activity": _decimal_text(activity),
            "lower": _decimal_text(lo), "upper": _decimal_text(hi),
            "lower_slack": _decimal_text(activity - lo) if lo is not None else None,
            "upper_slack": _decimal_text(hi - activity) if hi is not None else None,
        })
    return rows


def _scaled(values):
    decimals = [Fraction(str(value)) for value in values]
    scale = lcm(*(value.denominator for value in decimals))
    return tuple(int(value * scale) for value in decimals), scale


def _inequalities(model, n):
    for row, low, high in zip(model["matrix"], model["constraint_lower"], model["constraint_upper"], strict=True):
        if len(row) != n:
            raise ValueError("integer constraint dimension mismatch")
        for sign, bound in ((1, high), (-1, low)):
            if bound is not None:
                scaled, _ = _scaled([*row, bound])
                yield [(i, sign*a) for i, a in enumerate(scaled[:-1]) if a], sign*scaled[-1]


def _tighten(lower, upper, rows):
    n = len(lower)
    # For a*x + others <= b, the minimum contribution of others yields a safe
    # bound on x. Never use the solver's incumbent to truncate this box.
    for _ in range(min(n+1, 64)):
        changed = False
        for terms, rhs in rows:
            minima = [lower[i] if a > 0 else upper[i] for i, a in terms]
            missing = minima.count(None)
            if missing > 1:
                continue
            total = sum(a*v for (_, a), v in zip(terms, minima) if v is not None)
            if not missing and total > rhs:
                raise EmptyBox("infeasible integer bounds")
            for (i, a), v in zip(terms, minima):
                if missing and v is not None:
                    continue
                residual = rhs - total + (a*v if v is not None else 0)
                if a > 0:
                    bound = residual // a
                    if upper[i] is None or upper[i] > bound:
                        upper[i] = bound
                        changed = True
                else:
                    bound = -((-residual) // a)
                    if lower[i] is None or lower[i] < bound:
                        lower[i] = bound
                        changed = True
        if not changed:
            break
    if any(lo is not None and hi is not None and lo > hi for lo, hi in zip(lower, upper)):
        raise EmptyBox("infeasible integer bounds")


def _limits(model, n):
    lower = [ceil(Fraction(str(x))) if x is not None else None for x in model["lower_bounds"]]
    upper = [floor(Fraction(str(x))) if x is not None else None for x in model["upper_bounds"]]
    if len(lower) != n or len(upper) != n:
        raise ValueError("integer bound dimension mismatch")
    return lower, upper


def _box(model, n, rows):
    lower, upper = _limits(model, n)
    _tighten(lower, upper, rows)
    if None in lower or None in upper:
        raise EnumerationLimit("finite integer variable bounds could not be established")
    widths = [hi-lo+1 for lo, hi in zip(lower, upper)]
    points = prod(widths)
    if points > MAX_POINTS or points * (n + sum(len(row)+1 for row, _ in rows)) > MAX_TERMS:
        raise EnumerationLimit("integer enumeration exceeds the verification budget")
    return [range(lo, hi+1) for lo, hi in zip(lower, upper)]


def integer_domain_size(model: Mapping) -> int:
    """Bound the verification cost without searching the box or solving the model."""
    size = len(model["integrality"])
    return prod(map(len, _box(model, size, list(_inequalities(model, size)))))


def enumerate_optimum(model: Mapping, *, candidate: Sequence | None = None) -> IntegerProof:
    """Enumerate with exact decimal coefficients and optionally prove this particular point."""
    objective, scale = _scaled(model["objective"])
    n = len(objective)
    sense = model["objective_sense"]
    if not n or list(model["integrality"]) != [1]*n or sense not in ("maximize", "minimize"):
        raise ValueError("a pure integer linear objective is required")
    rows = list(_inequalities(model, n))
    domains = _box(model, n, rows)
    expected = None
    if candidate is not None:
        expected = tuple(round(x) for x in candidate)
        if len(expected) != n or any(abs(v-i) > 1e-7 for v, i in zip(candidate, expected)):
            raise ValueError("non-integral candidate")
    feasible = optimum_count = 0
    # 并列太多时只返回总数，避免将截断的列表误作所有最优解。
    list_limit = min(32, 256 // n)
    points = []
    best = witness = candidate_value = None
    for point in product(*domains):
        if any(sum(a*point[i] for i, a in terms) > rhs for terms, rhs in rows):
            continue
        feasible += 1
        value = sum(a*x for a, x in zip(objective, point))
        if point == expected:
            candidate_value = value
        if best is None or (value > best if sense == "maximize" else value < best):
            best, witness, optimum_count = value, point, 1
            points = [point]
        elif value == best:
            optimum_count += 1
            if optimum_count <= list_limit:
                points.append(point)
    if best is None:
        raise ValueError("no feasible integer point")
    if expected is not None and candidate_value != best:
        raise ValueError("candidate is not an exactly feasible integer optimum")
    return IntegerProof(Fraction(best, scale), witness, feasible, optimum_count,
                        prod(map(len, domains)), tuple(points) if optimum_count <= list_limit else ())


def prove_integer_candidate(model: Mapping, candidate: Sequence) -> Fraction:
    """For a large domain prove there is no strictly better point by exact interval splits."""
    try:
        return enumerate_optimum(model, candidate=candidate).objective
    except EnumerationLimit:
        pass
    objective, scale = _scaled(model["objective"])
    n = len(objective)
    lower, upper = _limits(model, n)
    rows = list(_inequalities(model, n))
    point = tuple(round(x) for x in candidate)
    if len(point) != n or any(abs(v-i) > 1e-7 for v, i in zip(candidate, point)):
        raise ValueError("non-integral candidate")
    if any((lo is not None and x < lo) or (hi is not None and x > hi)
           for x, lo, hi in zip(point, lower, upper)) or any(
            sum(a*point[i] for i, a in terms) > rhs for terms, rhs in rows):
        raise ValueError("candidate violates exact bounds or constraints")
    value = sum(c*x for c, x in zip(objective, point))
    sign = 1 if model["objective_sense"] == "minimize" else -1
    # The scaled objective is an integer. A strictly better point must
    # improve it by at least one unit, even on an unbounded feasible domain.
    rows.append(([(i, sign*c) for i, c in enumerate(objective) if c], sign*value - 1))
    pending = [(lower, upper)]
    budget = min(4096, MAX_TERMS // (1 + sum(len(terms)+1 for terms, _ in rows)))
    while pending:
        if not budget:
            raise EnumerationLimit("proof search limit reached")
        budget -= 1
        lo, hi = pending.pop()
        try:
            _tighten(lo, hi, rows)
        except EmptyBox:
            continue
        splits = [(b-a, i) for i, (a, b) in enumerate(zip(lo, hi))
                  if a is not None and b is not None and a < b]
        if not splits:
            if None in lo or None in hi:
                raise EnumerationLimit("could not exclude a better point")
            raise ValueError("a better feasible integer point exists")
        width, i = min(splits)
        middle = lo[i] + width // 2
        left, right = hi.copy(), lo.copy()
        left[i], right[i] = middle, middle + 1
        pending.extend([(lo, left), (right, hi)])
    return Fraction(value, scale)
