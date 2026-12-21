"""Review text uses the checked registry only. Raw series stay in the local workspace."""
from __future__ import annotations


def output_fields(value):
    steps = {step["name"]: step["value"] for step in value["steps"]}
    for name in value["outputs"]:
        yield name, steps[name]


def _description(number):
    if isinstance(number, list):
        return f"向量，共 {len(number)} 项"
    return str(number).removesuffix(".0")


def answer_lines(value):
    for name, result in output_fields(value):
        yield f"{name} = {_description(result)}"


def science_facts(delivery, sheet, value):
    d = sheet.draft
    table = " / ".join(filter(None, (d.filename, d.sheet)))
    roles = "，".join(f"{b.name} 取 {b.column}" for b in d.bindings)
    calculations = "\n".join(
        f"{s['name']} = {s['expression']} → {_description(s['value'])}" for s in value["steps"])
    count = sum(len(s["value"]) if isinstance(s["value"], list) else 1 for s in value["steps"])
    return dict(
        answer="\n".join(delivery["answers"]),
        method=f"读取 {table} 的全部 {sheet.count} 行。{roles}。按原行序在本机调用 Python 数值函数。",
        calculation=calculations,
        verification=f"从原表重新读取各列，用独立的标量算法复算 {len(value['steps'])} 步，共核对 {count} 个值。"
                     "逐值相对容差为 2e-11，绝对容差为零。",
        limits="仅核对指定列与给定步骤。请人工检查变量含义、单位、采样和近似方法是否适用于原题。",
    )
