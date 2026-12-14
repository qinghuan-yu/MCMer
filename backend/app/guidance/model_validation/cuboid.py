"""独立复核六面切割。遍历切序，用剩余面与成品尺寸重建面积，不读取求解器的中间状态。"""
from __future__ import annotations

from fractions import Fraction
from itertools import combinations, permutations
from math import lcm, prod
import re
import unicodedata

from app.guidance.recovery import canonical_digest
from app.guidance.provenance import question_for_validation
from app.guidance.operator_parameters import CuboidCutParameters


_AXES = ("LR", "FB", "DU")
_FACES = "".join(_AXES)


_NUMBER = r"\d+(?:\.\d+)?"
_THREE = rf"({_NUMBER})[,、]({_NUMBER})[,、]({_NUMBER})"
_DIMS = re.compile(
    rf"(?:长[、,]?宽[、,]?高(?:分别)?为|毛坯尺寸[:=]){_THREE}(?:和|与|[,;]成品尺寸[:=]){_THREE}(?![\d.])"
)
_OFFSET = re.compile(rf"(?:左侧面[、,]正面[、,]底面之间的距离(?:分别)?为|左正底偏移[:=]){_THREE}(?![\d.])")
_COST = re.compile(rf"垂直切割(?:的)?(?:费用为每平方厘米|单价[:=])({_NUMBER})元")
_SCENARIO = re.compile(
    rf"r=({_NUMBER})[,;、](?:e=({_NUMBER})|({_NUMBER})<=e<=({_NUMBER})|e=\[({_NUMBER}),({_NUMBER})\])"
    r"(?![.\d+\-*/])"
)


def _unique(pattern, text):
    found = pattern.findall(text)
    if len(found) != 1:
        raise ValueError("切割模型需唯一可核对的毛坯尺寸、成品尺寸、左正底偏移和垂直单位面积费用。")
    return found[0]


def check_statement(text, parameters):
    """核对明确的中文尺寸和计费约定。无法确定方向、价格或额外工艺限制时不作完整交付。"""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).replace("≤", "<=")
    if (not re.search(r"底面(?:是事先指定的|固定)|固定底面", text)
            or not re.search(r"(?<!\d)[6六]次截断切割|六面各切一次", text)
            or not re.search(r"加工费用最少|最小化(?:总)?加工费用", text)
            or not re.search(r"单位(?:均)?为厘米|尺寸(?:及偏移)?单位[:=]厘米", text)
            or re.search(r"毫米|分米|千米|英寸|公分|[0-9]米|mm\b", text, re.I)
            or not re.search(r"(?:水平切割单位面积的?费用是垂直切割单位面积的?费用的r倍|水平单价为垂直单价的r倍)(?=[,;。])", text)
            or not re.search(r"先后两次垂直切割的平面\(不管它们之间是否穿插水平切割\)不平行时,因调整刀具需额外费用e(?=[;。])"
                             r"|垂直切割换向费为e[,;]水平切割不重置方向(?=[;。])", text)
            or re.search(r"必须|不得|禁止|附加约束|强制|只能|首刀|最后一刀|旋转|额外限制|锯缝|损耗|先切|后切|排在"
                         r"|之前|之后|优先|最先|最后切|第一刀|额外收|另收|加收|另计|固定费|附加费|每刀|整数|离散"
                         r"|不超过|不少于|至少|至多|最多|上限|下限|不能|仅限|切缝|顺序限制|有且仅有", text)):
        raise ValueError("需核对原题的六次切割、厘米单位、固定底面、费用最小目标、换向规则及额外限制。")
    dims = _unique(_DIMS, text)
    offset = _unique(_OFFSET, text)
    price = _unique(_COST, text)
    actual = [*parameters["stock"], *parameters["target"], *parameters["offsets"], parameters["vertical_unit_cost"]]
    if list(map(Fraction, (*dims, *offset, price))) != [Fraction(str(v)) for v in actual]:
        raise ValueError("source dimensions, offsets or vertical cost differ from executed cut model")
    groups = _SCENARIO.findall(text)
    sizes = re.findall(r"以下(\d+)组", text)
    if (not groups or len(groups) != len(parameters["scenarios"]) or text.count("r=") != len(groups)
            or (sizes and sizes != [str(len(groups))])):
        raise ValueError("every source charge scenario must be included exactly once")
    for (ratio, fixed, lo, hi, left, right), case in zip(groups, parameters["scenarios"], strict=True):
        expected = [fixed] if fixed else [lo or left, hi or right]
        charges = case["e"] if isinstance(case["e"], list) else [case["e"]]
        if (Fraction(ratio) != Fraction(str(case["r"]))
                or list(map(Fraction, expected)) != [Fraction(str(v)) for v in charges]):
            raise ValueError("cutting fee or interval differs from the source")


def _geometry(parameters):
    stock, target, offsets = ([Fraction(str(v)) for v in parameters[key]]
                              for key in ("stock", "target", "offsets"))
    removals = {side: d for sides, length, size, near in zip(_AXES, stock, target, offsets, strict=True)
                for side, d in zip(sides, [near, length - size - near])}
    if min(removals.values()) <= 0:
        raise ValueError("cutting faces must be strictly inside the stock")
    scale = lcm(*(v.denominator for v in stock + target + offsets))
    areas = {}
    # 以成品为中心，把还未移除的各层加回。每个剩余面集合只需计算一次。
    for n in range(1, 7):
        for group in combinations(_FACES, n):
            remaining = frozenset(group)
            dims = [int(scale * (size + sum(removals[s] for s in sides if s in remaining)))
                    for size, sides in zip(target, _AXES)]
            areas[remaining] = {face: prod(d for d, sides in zip(dims, _AXES) if face not in sides)
                                for face in group}
    return scale, areas, removals


def _enumerate(areas, scale, vertical, r, fee):
    # 单次切割费用按公共分母化为整数，换向次数由删除水平面的垂直法向序列独立统计。
    prices = (vertical / scale**2, vertical * r / scale**2, fee)
    denom = lcm(*(p.denominator for p in prices))
    vert, horiz, charge = [int(p * denom) for p in prices]
    totals = {}
    greedy = []
    for pattern in permutations(_FACES):
        order = "".join(pattern)
        directions = [face in "LR" for face in order if face not in "DU"]
        k = sum(a != b for a, b in zip(directions, directions[1:]))
        cost, last, follows = 0, "", True
        for i, face in enumerate(pattern):
            options = areas[frozenset(pattern[i:])]
            cost += options[face] * (horiz if face in "DU" else vert)
            if follows:
                def immediate(f):
                    if f in "DU":
                        return options[f] * horiz
                    return options[f] * vert + (charge if last and (f in "LR") != (last in "LR") else 0)
                follows = immediate(face) == min(map(immediate, options))
            if face not in "DU":
                last = face
        totals[order] = (cost, k)
        if follows:
            greedy.append((cost + charge*k, order))
    low, high = min(greedy), max(greedy)
    baseline = {"best": str(Fraction(low[0], denom)), "worst": str(Fraction(high[0], denom)),
                "best_order": low[1], "worst_order": high[1], "at": str(fee), "order_count": len(greedy)}
    lines = {}
    for switches in sorted({k for base, k in totals.values()}):
        base = min(b for b, k in totals.values() if k == switches)
        orders = sorted(label for label, pair in totals.items() if pair == (base, switches))
        lines[switches] = Fraction(base, denom), orders
    return lines, baseline


def _intersections(lines, lower, upper):
    # 每个换向次数只保留面积费最小的切序。直线相交处及相邻交点之间各取样一次。
    cuts = {lower, upper}
    for i, j in combinations(lines, 2):
        point = (lines[j][0] - lines[i][0]) / (i - j)
        if lower <= point <= upper:
            cuts.add(point)
    ordered = sorted(cuts)
    samples = cuts | {(x+y)/2 for x, y in zip(ordered, ordered[1:])}
    wins = {}
    ties = []
    for sample in sorted(samples):
        costs = {k: base + k*sample for k, (base, _) in lines.items()}
        best = min(costs.values())
        active = [k for k, v in costs.items() if v == best]
        for k in active:
            wins.setdefault(k, []).append(sample)
        if len(active) > 1:
            ties.append({"e": str(sample), "cost": str(best),
                         "orders": sorted(order for k in active for order in lines[k][1])})
    segments = [{"range": [str(points[0]), str(points[-1])], "base": str(lines[k][0]),
                 "switches": k, "orders": lines[k][1]} for k, points in wins.items()]
    return sorted(segments, key=lambda item: (Fraction(item["range"][0]), -item["switches"])), ties


def check_all_sequences(parameters, value):
    scale, areas, thickness = _geometry(parameters)
    expected = {"kind": "cuboid_cut_sequence", "order_count": 720,
                "thickness": [str(thickness[f]) for f in _FACES], "scenarios": []}
    vertical = Fraction(str(parameters["vertical_unit_cost"]))
    for case in parameters["scenarios"]:
        r = Fraction(str(case["r"]))
        bounds = case["e"] if isinstance(case["e"], list) else [case["e"]] * 2
        low, high = [Fraction(str(b)) for b in bounds]
        lines, greedy = _enumerate(areas, scale, vertical, r, low)
        segments, ties = _intersections(lines, low, high)
        order = "".join(sorted(_FACES, key=lambda f: thickness[f] / (r if f in "DU" else 1), reverse=True))
        best_zero = min(b for b, _ in lines.values())
        if not any(order in orders and base == best_zero for base, orders in lines.values()):
            raise ValueError("zero change cost criterion failed")
        expected["scenarios"].append({
            "r": str(r), "range": [str(low), str(high)], "zero_cost_order": order,
            "by_switches": [{"switches": k, "base": str(v[0])} for k, v in lines.items()],
            "minimum_at_start": str(min(base + k*low for k, (base, _) in lines.items())),
            "greedy": greedy, "optimal": segments, "ties": ties,
        })
    if canonical_digest(expected) != canonical_digest(value):
        raise ValueError("cuboid result differs from independent permutation, greedy or interval verification")


def verify_solution(*, root, model, node, value):
    owners = [(part, op) for part in model.subproblems if part.subproblem_id == node.subproblem_id
              for comp in getattr(part, "execution_components", [])
              for op in getattr(comp, "operators", []) if op.node_id == node.node_id]
    if len(owners) != 1 or owners[0][1].operator_id != node.operator_id:
        raise ValueError("cutting node must have exactly one approved owner")
    part, op = owners[0]
    parameters = CuboidCutParameters.model_validate(op.parameters).model_dump(mode="json")
    if (not op.source_fact_ids or canonical_digest(node.parameters) != canonical_digest(parameters)
            or node.outputs != op.outputs or len(node.outputs) != 1
            or not any(a.value_ref == op.outputs[0] and op.node_id in a.evidence_ids for a in part.final_answers)):
        raise ValueError("cutting needs source-bound inputs and a complete answer citing its own solver")
    check_statement(question_for_validation(root), parameters)
    check_all_sequences(parameters, value)
