"""A team's equation set is a reviewed data binding, not an executable attachment."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from app.guidance.formula import OPERATOR, parse_formula
from app.guidance.operator_parameters import ExcelParameters, FormulaParameters


class FormulaDraft(FormulaParameters):
    kind: Literal["formula"]
    filename: str = Field(max_length=255)
    sheet: str = Field(max_length=64)
    x: str = Field(max_length=100)
    y: str = Field(max_length=100)
    equations: str = Field(max_length=3200)

    @property
    def arguments(self):
        return self.model_dump(include=set(FormulaParameters.model_fields))


def formula_scope(draft):
    table = " / ".join(filter(None, (draft["filename"], draft["sheet"])))
    lines = [f"{table}，全部观测。t 取 {draft['x']}，各分量按延迟相加对应 {draft['y']}。",
             draft["equations"]]
    for name, label in [("grid", "k 候选"), ("bounds", "系数界"), ("points", "分量原时刻取值")]:
        if draft.get(name, "").strip():
            lines.append(f"{label}　{draft[name]}")
    return "\n".join(lines)


@dataclass(frozen=True)
class FormulaSheet:
    draft: FormulaDraft
    count: int

    @classmethod
    def review(cls, draft, pairs):
        spec = parse_formula(**draft.arguments)
        spec.check_range([float(x) for x, _ in pairs])
        if any(abs(y) > 10**100 for _, y in pairs):
            raise ValueError("响应变量量级过大，请先调整单位。")
        if any(len(draft.model_dump()[key].splitlines()) > 1 for key in ("grid", "bounds", "points")):
            raise ValueError("候选、系数界和取值点请各填一行。")
        return cls(draft, len(pairs))

    @property
    def source(self):
        return "data/" + self.draft.filename

    @property
    def lines(self):
        d = self.draft
        table = " / ".join(filter(None, (d.filename, d.sheet)))
        rows = [f"附件 {table}，第一行是表头，使用全部 {self.count} 对观测。",
                f"自变量 t 取 “{d.x}”，响应变量取 “{d.y}”。",
                "分量按所列延迟相加，固定式直接代入，未知系数按最小二乘估计，只在给定候选中选择。"]
        rows.extend(line.strip() for line in d.equations.splitlines() if line.strip())
        for name, value in (("k 候选", d.grid), ("系数界", d.bounds), ("分量原时刻取值", d.points)):
            value = value.strip()
            rows.extend(f"{name} {value[i:i+600].strip()}" for i in range(0, len(value), 600))
        return rows

    @property
    def facts(self):
        return [("sample", self.count), ("roles", "原始列"),
                *((f"term{i}", line) for i, line in enumerate(self.lines[2:]))]

    @property
    def conditions(self):
        return "\n".join(self.lines) + "\n"

    def operators(self):
        d = self.draft
        return [
            {"node_id": "read", "operator_id": "data.read_excel_table", "inputs": {"source": self.source},
             "outputs": ["table"], "source_fact_ids": ["sample", "roles"],
             "parameters": {"sheet": d.sheet or 0, "columns": [d.x, d.y],
                            "rename": {d.x: "predictor", d.y: "response"}}},
            {"node_id": "estimate", "operator_id": OPERATOR,
             "inputs": {"x": "table.predictor", "y": "table.response"}, "outputs": ["formula_fit"],
             "source_fact_ids": [key for key, _ in self.facts[2:]], "parameters": d.arguments},
        ]

    def check_model(self, component, answer):
        if (component.kind != "operator_graph" or len(component.operators) != 2
                or answer.value_ref != "formula_fit" or answer.evidence_ids != ["estimate"]
                or answer.status != "chosen_under_prior"):
            raise ValueError("须从已确认的公式节点完整交付条件性结果。")
        for actual, expected in zip(component.operators, self.operators(), strict=True):
            if any(getattr(actual, key) != value for key, value in expected.items()) or actual.random_seed is not None:
                raise ValueError("原始列、公式、系数界或求值范围与确认记录不符。")
        return {**{name: "operators/0" if i < 2 else "operators/1"
                   for i, (name, _) in enumerate(self.facts)},
                "$objective": "operators/1", "$formulation": "operators"}

    def check_execution(self, nodes, node):
        expected = self.operators()
        expected[0]["parameters"] = ExcelParameters.model_validate(expected[0]["parameters"]).model_dump()
        if len(nodes) != 2 or node != nodes[1]:
            raise ValueError("公式求解节点不符。")
        for actual, original in zip(nodes, expected, strict=True):
            if any(getattr(actual, k) != original[k] for k in ("node_id","operator_id","inputs","outputs","parameters")):
                raise ValueError("实际读取列或公式参数与确认方案不一致。")
