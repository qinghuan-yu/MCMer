"""Bind the reviewed numerical recipe to named columns and the existing operator graph."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.guidance.model_validation.regression import original_numeric_rows
from app.guidance.operator_parameters import ExcelParameters, ScienceParameters
from app.guidance.science import LIMIT, MAX_COLUMNS, MAX_STEPS, OPERATOR, parse_steps

PROGRAM = "code/numpy_steps.py.txt"


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(max_length=40)
    column: str = Field(max_length=100)


class ScienceDraft(ScienceParameters):
    kind: Literal["numpy"]
    filename: str = Field(max_length=255)
    sheet: str = Field(max_length=64)
    bindings: list[Binding] = Field(max_length=MAX_COLUMNS)
    code: str = Field(max_length=4000)
    outputs: list[Annotated[str, Field(max_length=40)]] = Field(max_length=MAX_STEPS)

    @property
    def arguments(self):
        return self.model_dump(include=set(ScienceParameters.model_fields))


def science_scope(draft):
    table = " / ".join(filter(None, (draft["filename"], draft["sheet"])))
    roles = "，".join(f"{b['name']} ← {b['column']}" for b in draft["bindings"])
    return f"{table}，按原顺序使用全部观测。\n{roles}\n{draft['code']}\n输出　" + "，".join(draft["outputs"])


@dataclass(frozen=True)
class ScienceSheet:
    draft: ScienceDraft
    count: int

    @classmethod
    def review(cls, root, draft, table):
        columns = [b.column for b in draft.bindings]
        names = [b.name for b in draft.bindings]
        if (not columns or not set(columns) <= set(table["columns"]) or len(set(columns)) != len(columns)
                or len(set(names)) != len(names)):
            raise ValueError("请绑定不重复的原始数值列和变量名。")
        if any(not name.isprintable() or re.search(r'["“”|\x60]', name)
               for name in filter(None, (draft.filename, draft.sheet, *columns))):
            raise ValueError("文件、工作表和列名不能含换行、引号、反引号或竖线。")
        parse_steps(names, table["count"], **draft.arguments)
        sheet = cls(draft, table["count"])
        originals = sheet.originals(root)
        for column in originals.values():
            if any(abs(x) > LIMIT or Fraction(str(float(x))) != x for x in column):
                raise ValueError("原表数值超出可保留的精度，请核对单位和有效位。")
        return sheet

    @property
    def source(self):
        return "data/" + self.draft.filename

    def originals(self, root):
        try:
            rows, _, _ = original_numeric_rows(root, self.source, {"sheet": self.draft.sheet or 0},
                                               [b.column for b in self.draft.bindings])
        except (ValueError, ArithmeticError) as exc:
            raise ValueError("请逐行核对原始数值列，不能包含空值、公式、缺列或非数值。") from exc
        if len(rows) != self.count:
            raise ValueError("原始观测行数与审核方案不一致。")
        return {binding.name: list(col) for binding, col in zip(self.draft.bindings, zip(*rows), strict=True)}

    @property
    def lines(self):
        d = self.draft
        table = " / ".join(filter(None, (d.filename, d.sheet)))
        return [f"附件 {table}，首行为表头，使用全部 {self.count} 行，保持原始行序。",
                *(f"变量 {b.name} 对应原列 “{b.column}”。" for b in d.bindings),
                *(line.strip() for line in d.code.splitlines() if line.strip()),
                "输出 " + "，".join(d.outputs)]

    @property
    def facts(self):
        return [("sample", self.count),
                *((f"column{i}", b.name) for i, b in enumerate(self.draft.bindings)),
                *((f"step{i}", line) for i, line in enumerate(self.lines[1+len(self.draft.bindings):]))]

    @property
    def conditions(self):
        return "\n".join(self.lines) + "\n"

    def preserve_program(self, root: Path):
        path = root/PROGRAM
        path.parent.mkdir(exist_ok=True)
        if path.parent.is_symlink() or path.parent.resolve().parent != root.resolve():
            raise ValueError("计算清单必须位于本任务的工作区。")
        with path.open("xb") as output:
            output.write((self.draft.code.rstrip()+"\n").encode("utf-8"))

    def check_program(self, root: Path):
        path = root/PROGRAM
        if (path.is_symlink() or path.parent.is_symlink() or path.resolve().parent.parent != root.resolve()
                or not path.is_file() or path.read_bytes() != (self.draft.code.rstrip()+"\n").encode("utf-8")):
            raise ValueError("计算步骤清单与确认版本不一致。")

    def operators(self):
        d = self.draft
        data = 1 + len(d.bindings)
        return [
            {"node_id": "read", "operator_id": "data.read_excel_table", "inputs": {"source": self.source},
             "outputs": ["table"], "source_fact_ids": [key for key, _ in self.facts[:data]],
             "parameters": {"sheet": d.sheet or 0, "columns": [b.column for b in d.bindings],
                            "rename": {b.column: b.name for b in d.bindings}}},
            {"node_id": "calculate", "operator_id": OPERATOR, "inputs": {"table": "table"}, "outputs": ["science_result"],
             "source_fact_ids": [key for key, _ in self.facts[data:]], "parameters": d.arguments},
        ]

    def check_model(self, component, answer):
        if (component.kind != "operator_graph" or len(component.operators) != 2
                or answer.value_ref != "science_result" or answer.evidence_ids != ["calculate"]
                or answer.status != "chosen_under_prior"):
            raise ValueError("科学计算结果须完整引用已核准的计算节点。")
        for actual, expected in zip(component.operators, self.operators(), strict=True):
            if any(getattr(actual, key) != value for key, value in expected.items()) or actual.random_seed is not None:
                raise ValueError("科学计算所用原列、步骤或输出与审核方案不符。")
        return {**{name: "operators/0" if i <= len(self.draft.bindings) else "operators/1"
                   for i, (name, _) in enumerate(self.facts)},
                "$objective": "operators/1", "$formulation": "operators"}

    def check_execution(self, nodes, node):
        expected = self.operators()
        expected[0]["parameters"] = ExcelParameters.model_validate(expected[0]["parameters"]).model_dump()
        if len(nodes) != 2 or node != nodes[1]:
            raise ValueError("科学计算节点不符。")
        for actual, original in zip(nodes, expected, strict=True):
            if any(getattr(actual, k) != original[k] for k in ("node_id", "operator_id", "inputs", "outputs", "parameters")):
                raise ValueError("实际读取列、计算步骤或输出与确认方案不一致。")
