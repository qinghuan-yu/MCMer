"""Human-readable, registry-backed fields shared by the answer and review views."""
from __future__ import annotations


def formula_fields(value):
    if value["selected"] is not None:
        yield "网格参数 k", value["selected"]
    for name, number in value["parameters"].items():
        yield f"系数 {name}", number
    for point in value["points"]:
        for name, number in point["values"].items():
            yield f"t = {point['x']} 时的 {name}", number
    yield "设计矩阵秩", value["rank"]
    yield "均方根误差", value["metrics"]["rmse"]
    yield "平均绝对误差", value["metrics"]["mae"]
    yield "最大绝对残差", value["metrics"]["max_abs_residual"]
    yield "均值对照的均方根误差", value["baseline_metrics"]["rmse"]


def answer_lines(value):
    def number(n):
        return format(n, ".12g")

    coeff = [f"{name} = {number(v)}" for name, v in value["parameters"].items()]
    if value["selected"] is not None:
        coeff.insert(0, f"k = {number(value['selected'])}")
    yield "，".join(coeff) if coeff else "固定公式已逐行代入。"
    for point in value["points"]:
        yield f"t = {number(point['x'])}　" + "，".join(
            f"{name} = {number(v)}" for name, v in point["values"].items())
    yield f"均方根误差 {number(value['metrics']['rmse'])}，平均绝对误差 {number(value['metrics']['mae'])}"


def formula_facts(delivery, sheet, value):
    draft = sheet.draft
    method = f"从 {' / '.join(filter(None, (draft.filename, draft.sheet)))} 读取全部 {sheet.count} 行。"
    method += f"将 {draft.x} 作为 t，按各分量延迟回推后相加，对照 {draft.y}。"
    steps = [draft.equations]
    if value["parameters"]:
        method += "在系数界内联合最小二乘拟合。" if draft.bounds else "在全表上做联合最小二乘拟合。"
        steps.append(f"设计矩阵秩为 {value['rank']}，与待估系数个数相等。")
    if value["scores"]:
        steps.append(f"比较 {len(value['scores'])} 个 k 候选，选取均方根误差最小的一项。")
    steps.append(f"残差按原表减去重构值计算。以响应均值作对照，均方根误差为 {value['baseline_metrics']['rmse']:.12g}。")
    if value["points"]:
        steps.append("指定点按各分量自身时刻求值，不含传输延迟。")
    limits = "只核验给定公式、边界和表内数值，无法证明分量是真值或模型在其他条件下仍成立。"
    if value["metrics"]["rmse"] >= value["baseline_metrics"]["rmse"]:
        limits += "本次样本内误差没有优于均值对照。"
    return dict(answer="\n".join(delivery["answers"]), method=method, calculation="\n".join(steps),
                verification="重新读取原表，独立代入公式并核对参数、全部候选、分量取值、逐行残差和误差指标。",
                limits=limits)
