"""从已核准的切序证书生成费用、切序和优化依据。"""
from __future__ import annotations

from fractions import Fraction

from app.guidance.guidance_rendering.data import _cell


def exact(value) -> str:
    """只把有限且简短的小数转为十进制，其余保留分数。"""
    fraction = Fraction(value)
    for n in range(13):
        scaled = fraction * 10**n
        if scaled.denominator == 1:
            if n == 0:
                return str(scaled)
            digits = str(abs(scaled.numerator)).zfill(n+1)
            return ("-" if scaled < 0 else "") + digits[:-n] + "." + digits[-n:]
    return str(fraction)


def cutting_fields(value, *, compact=False):
    yield "切割方式", f"六个面均需加工，共 {value['order_count']} 种有标签的切序"
    yield "面代码", "L 左、R 右、F 正、B 后、D 底、U 顶，按每个切序从左到右读"
    if not compact:
        yield "六面移除厚度", "、".join(f"{face} = {exact(d)}" for face, d in zip("LRFBDU", value["thickness"])) + " 厘米"
    for case in value["scenarios"]:
        ratio = exact(case["r"])
        for part in case["optimal"]:
            low, high = map(exact, part["range"])
            if low == high:
                condition = f"e = {low}"
                cost = exact(Fraction(part["base"]) + part["switches"] * Fraction(low))
            else:
                condition = f"{low} ≤ e ≤ {high}"
                term = "e" if part["switches"] == 1 else f"{part['switches']}e"
                cost = f"{exact(part['base'])} + {term}"
            orders = part["orders"]
            description = f"{len(orders)} 种最优切序，详见报告" if compact and len(orders) > 6 else "、".join(orders)
            yield f"r = {ratio}，{condition}", f"最低费用 {cost} 元，{description}"
        for tie in case["ties"]:
            orders = tie["orders"]
            choices = f"{len(orders)} 种" if compact and len(orders) > 6 else "、".join(orders)
            yield f"r = {ratio}，e = {exact(tie['e'])} 交点", f"并列最优 {exact(tie['cost'])} 元，{choices}"
        if not compact:
            greedy = case["greedy"]
            best = exact(greedy["best"])
            worst = exact(greedy["worst"])
            cheapest = exact(case["minimum_at_start"])
            verdict = ("即使最有利地处理并列也未达最优" if Fraction(best) > Fraction(cheapest)
                       else "部分并列选择会失去最优性" if Fraction(worst) > Fraction(cheapest) else "本情景达到最优")
            yield (f"贪心比较 r = {ratio}，e = {exact(greedy['at'])}",
                   f"最少 {best} 元（{greedy['best_order']}），最多 {worst} 元（{greedy['worst_order']}），"
                   f"全局最低 {cheapest} 元，{verdict}")


def cutting_rows(result):
    for label, description in cutting_fields(result["value"]):
        yield (f"| {_cell(result['subproblem_id'])} | {_cell(label)} | {_cell(description)} | "
               f"{_cell(result['status'])} | `result_registry.json#{_cell(result['id'])}` |")


def cutting_explanation(result):
    reference = f"`result_registry.json#{_cell(result['id'])}`"
    return [
        "", "**六面截断的模型与求解**", "",
        f"已复核 {result['value']['order_count']} 种切序，结果见 {reference}。固定底面，依次移除六个外层，每次保留含成品的一侧。"
        "每个面都能先切，每一排列都可行，所以总数为六的阶乘。每刀费用等于当前截面积乘以该方向单价，"
        "截面积取另外两轴当前长度的乘积。切完后只缩短法向轴。水平单价是垂直单价的 r 倍。",
        "",
        "用动态规划最小化面积费与换向费之和。状态记录已切面集合、最近的垂直切割方向和累计换向次数。"
        "初态为空集、无方向、未换向，面积费为零。对每个未切面，加入本刀面积费。垂直刀改变方向时换向次数加一，"
        "水平刀保留上次垂直方向。相同状态的剩余尺寸和可选操作完全相同，因此只保留最低面积费及全部并列前缀。",
        "",
        "记换向 k 次的最低面积费为 Aₖ。全部切完后比较 Aₖ + k e，取下包络。两条费用线交点两侧各以较低者为准，"
        "交点处取全部最低费用切序的并集。表中区间含两端，交点行汇总不同换向次数的并列解。另用全排列逐项复核。",
        "",
        "贪心每步选当前面积费加当次换向费最低的面，遇并列保留全部分支。上表对各组单值或区间左端给出最好与最坏结果。"
        "当前支出相同的两刀可能移除不同厚度，对后续截面积的影响也不同。",
        "",
        "零换向费准则可由相邻交换证明。记面 i 的移除厚度为 dᵢ、单位面积费为 cᵢ。"
        "平行两刀交换不影响总费。若两刀垂直，另一轴长为 H，先 i 后 j 比先 j 后 i 多花 H(cᵢdⱼ − cⱼdᵢ)，"
        "两刀后的尺寸相同。故按 dᵢ/cᵢ 从大到小排列即可最优，反复交换逆序对不会增加费用。"
        "有换向费时还要考虑垂直方向的先后关系。",
    ]
