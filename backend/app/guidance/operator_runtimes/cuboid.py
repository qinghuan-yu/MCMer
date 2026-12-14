"""固定底面长方体，按已切面集合、最近垂直方向及换向次数进行精确动态规划。"""
from __future__ import annotations

from fractions import Fraction
from functools import cache
from math import factorial


FACES = "LRFBDU"  # 左、右、正、后、底、顶。相邻两面共用法向轴。
ALL = (1 << len(FACES)) - 1


def _q(value):
    return Fraction(str(value))


def _keep_best(table, key, cost, orders):
    if key not in table or cost < table[key][0]:
        table[key] = (cost, list(orders))
    elif cost == table[key][0]:
        table[key][1].extend(orders)


def _frontier(stock, thickness, rates, charge):
    @cache
    def moves(mask, last):
        dims = list(stock)
        for i in range(6):
            if mask & (1 << i):
                dims[i // 2] -= thickness[i]
        options = []
        for i, face in enumerate(FACES):
            if mask & (1 << i):
                continue
            axis = i // 2
            cost = rates[axis] * dims[(axis+1) % 3] * dims[(axis+2) % 3]
            after = last if axis == 2 else axis
            turn = int(last != -1 and after != last)
            options.append((face, mask | (1 << i), after, turn, cost))
        return options

    # 固定换向次数时只需比较面积费。相同状态拥有相同的剩余几何形状与全部后续可选动作。
    layer = {(0, -1, 0): (Fraction(0), [""])}
    for _ in FACES:
        new = {}
        for (mask, last, switches), (base, prefixes) in layer.items():
            for face, after, direction, turn, cost in moves(mask, last):
                _keep_best(new, (after, direction, switches + turn), base + cost,
                           (prefix + face for prefix in prefixes))
        layer = new
    lines = {}
    for (_, _, switches), (base, orders) in layer.items():
        _keep_best(lines, switches, base, orders)

    @cache
    def greedy(mask, last):
        if mask == ALL:
            return (Fraction(0), ""), (Fraction(0), ""), 1
        options = [(cost + turn * charge, face, after, direction)
                   for face, after, direction, turn, cost in moves(mask, last)]
        cheapest = min(options)[0]
        best, worst, count = [], [], 0
        for cost, face, after, direction in options:
            if cost != cheapest:
                continue
            low, high, paths = greedy(after, direction)
            best.append((cost + low[0], face + low[1]))
            worst.append((cost + high[0], face + high[1]))
            count += paths
        return min(best), max(worst), count

    low, high, count = greedy(0, -1)
    return lines, {"at": str(charge), "best": str(low[0]), "best_order": low[1],
                   "worst": str(high[0]), "worst_order": high[1], "order_count": count}


def _envelope(lines, start, end):
    """对每条直线分别求它不高于其他直线的闭区间，保留单点并列。"""
    optimal, by_switches = [], []
    for k, (base, orders) in sorted(lines.items()):
        by_switches.append({"switches": k, "base": str(base)})
        left, right = start, end
        for j, (other, _) in lines.items():
            if k < j:
                left = max(left, (other - base) / (k - j))
            elif k > j:
                right = min(right, (other - base) / (k - j))
        if left <= right:
            optimal.append({"range": [str(left), str(right)], "switches": k,
                            "base": str(base), "orders": sorted(orders)})
    optimal.sort(key=lambda item: (Fraction(item["range"][0]), -item["switches"]))
    ties = []
    for fee in sorted({Fraction(endpoint) for item in optimal for endpoint in item["range"]}):
        active = [item for item in optimal if Fraction(item["range"][0]) <= fee <= Fraction(item["range"][1])]
        if len(active) > 1:
            cost = Fraction(active[0]["base"]) + active[0]["switches"] * fee
            ties.append({"e": str(fee), "cost": str(cost), "orders": sorted(o for a in active for o in a["orders"])})
    return {"by_switches": by_switches, "optimal": optimal, "ties": ties,
            "minimum_at_start": str(min(base + k*start for k, (base, _) in lines.items()))}


def solve(*, inputs, parameters, random_seed, work_dir):
    stock, target, offsets = (list(map(_q, parameters[k])) for k in ("stock", "target", "offsets"))
    vertical = _q(parameters["vertical_unit_cost"])
    thickness = [t for n, m, d in zip(stock, target, offsets) for t in (d, n - m - d)]
    results = []
    for case in parameters["scenarios"]:
        r = _q(case["r"])
        fee = case["e"]
        start, end = map(_q, fee if isinstance(fee, list) else [fee, fee])
        rates = (vertical, vertical, vertical * r)
        lines, greedy = _frontier(stock, thickness, rates, start)
        priority = sorted(range(6), key=lambda i: thickness[i] / rates[i // 2], reverse=True)
        results.append({"r": str(r), "range": [str(start), str(end)], "greedy": greedy,
                        "zero_cost_order": "".join(FACES[i] for i in priority),
                        **_envelope(lines, start, end)})
    return {"solution": {"kind": "cuboid_cut_sequence", "order_count": factorial(len(FACES)),
                         "thickness": list(map(str, thickness)), "scenarios": results}}
