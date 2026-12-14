"""Fixed modeling actions for two explicitly selected, network-free tutorials.

Only the model replies are scripted. The workbench, compiler, solver, verification
and export are shared with regular tasks. The provider never falls back to an API.
"""
import json
from pathlib import Path

from litellm import ModelResponse

WORKBOOK = Path(__file__).with_name("examples") / "observations.xlsx"
INTEGER = """整数规划

变量 x 和 y 均为非负整数。目标是最大化 x + 10y。
可行解须同时满足 x + 7y ≤ 17.5 和 x ≤ 3.5。
求一个最优解，报告 x、y 及对应的目标值。"""
LINE = """附件 observations.xlsx 的工作表 observations 记录了 Anscombe 第一组的 11 对观测。第一行是列名，x1 是自变量，y1 是响应变量。

请使用全部观测，按普通最小二乘拟合带截距的直线 y1 = intercept + slope × x1。以一份结果给出截距 intercept 和斜率 slope 的数值，保留至少四位小数。结果用于描述这组观测。"""
QUESTIONS = {"integer": INTEGER, "regression": LINE, "missing": LINE}


def _integer(facts):
    def term(name, factor):
        return {"variable": {"variable_id": name}, "coefficient": {"kind": "constant", "value": factor}}

    def constraint(key, terms):
        return {"id": key, "terms": terms, "relation": "less_equal",
                "rhs": {"kind": "parameter", "parameter_id": key}}

    return {
        "index_sets": [],
        "parameters": [{"id": f["fact_id"], "source_kind": "static",
                        "binding": {"kind": "fact", "fact_id": f["fact_id"]}} for f in facts],
        "variables": [{"id": v, "domain": "integer", "lower_bound": 0} for v in ("x", "y")],
        "objective": {"sense": "maximize", "terms": [term("x", 1), term("y", 10)]},
        "constraints": [constraint("resource", [term("x", 1), term("y", 7)]),
                        constraint("limit", [term("x", 1)])],
    }


def _proposal(line, facts):
    boundary = "仅描述工作表中的观测。" if line else "决策变量取非负整数。"
    sub = {
        "subproblem_id": "example", "execution_status": "solvable",
        "objective": "估计截距与斜率" if line else "最大化目标函数",
        "execution_components": ["operator_graph" if line else "indexed_linear_model"],
        "assumptions": [],
        "candidate_models": [
            {"id": role, "role": role, "selection_metric": "rmse" if line else "objective_value",
             "applicability_boundary": boundary, "operator_node_ids": ["read", "estimate"] if line else []}
            for role in ("baseline", "recommended")
        ],
        "validation": {
            "model_families": ["regression" if line else "mixed_integer_linear_optimization"],
            "identifiability_checks": ["design_rank" if line else "bounded_domain"],
            "evidence_checks": ["source_rows"],
            "robustness_checks": ["residuals" if line else "integer_feasibility"],
        },
        "final_answers": [{
            "id": "fit" if line else "optimum", "item": "截距和斜率" if line else "最优整数解及目标值",
            "value_ref": "line_fit" if line else "solution", "status": "candidate_design",
            "evidence_ids": ["estimate" if line else "solve_indexed_model"],
        }],
    }
    if line:
        source = "data/observations.xlsx"
        sub.update(
            variables=[{"id": "table", "role": "observed", "symbol": "D", "unit": "unspecified",
                        "shape": ["row", "column", "table"]}],
            data=[{"id": "observations", "source_ref": source, "fields": {"x": "x1", "y": "y1"}}],
            operators=[
                {"node_id": "read", "operator_id": "data.read_excel_table", "inputs": {"source": source},
                 "outputs": ["table"], "parameters": {"sheet": "observations"}, "source_fact_ids": ["sample"]},
                {"node_id": "estimate", "operator_id": "regression.basis_least_squares",
                 "inputs": {"x": "table.x1", "y": "table.y1"}, "outputs": ["line_fit"],
                 "parameters": {"basis": [{"kind": "constant"}, {"kind": "identity"}]}},
            ],
        )
    else:
        sub["data"] = [{"id": "constraints", "source_ref": facts[0]["source_refs"][0], "fields": {"row": "约束"}}]
    return {"architecture": {"model_id": "example", "subproblems": [sub]},
            **({} if line else _integer(facts))}


def _review(line):
    base = "/execution_components/0/"
    refs = (
        {"sample": ["operators/0"], "$objective": ["operators/1"], "$formulation": ["operators"]}
        if line else {
            "resource": ["model/parameters/0", "model/constraints/0"],
            "limit": ["model/parameters/1", "model/constraints/1"],
            "$objective": ["model/objective"], "$formulation": ["model/variables", "model/constraints"],
        }
    )
    return {"subproblem_id": "example", "status": "approved", "mathematical_checks": [
        {"requirement_id": key, "status": "passed", "model_paths": [base + p for p in paths],
         "rationale": "离线示例按原件指定工作表与列拟合带截距直线。" if line else "离线示例按原题核对整数域、目标和不等式。"}
        for key, paths in refs.items()
    ]}


class ExampleReplies:
    def __init__(self, task, **settings):
        self.__dict__.update(settings)
        name = task["offline_example"]
        if task["source_question"].strip() != QUESTIONS[name]:
            raise ValueError("离线示例仅支持原始示例题面。")
        self.line = name != "integer"
        self.missing = self.line and not (Path(task["work_dir"]) / "data/observations.xlsx").is_file()
        self.model = "offline/" + name

    async def chat(self, *, agent_name, history, **kwargs):
        ctx = json.loads(history[1]["content"])
        if ctx.get("validation_error"):
            raise ValueError(str(ctx["validation_error"]))
        if agent_name == "GuidanceDecomposerStructure":
            reply = {"subproblems": [{"id": "example", "depends_on_subproblem_ids": [],
                                      "objective": "拟合带截距直线" if self.line else "求最优整数解"}]}
        elif agent_name == "GuidanceDecomposerFacts":
            blocks = ctx["input_catalog"]["blocks"]
            block = next(b for b in blocks if ("observations.xlsx" if self.line else "17.5") in b["text"])
            fields = [("sample", 11, "对")] if self.line else [("resource", 17.5, ""), ("limit", 3.5, "")]
            facts = [{"fact_id": key, "semantic_key": key, "value": value, "unit": unit,
                      "statement": block["text"], "source_refs": [block["source_ref"]],
                      "subproblem_ids": ["example"]} for key, value, unit in fields]
            reply = {"locked_facts": facts, "uncertainties": []}
        elif agent_name == "GuidanceModeler":
            if any(msg["role"] == "tool" for msg in history):
                raise ValueError("示例模型提交未通过工作台校验。")
            if self.missing:
                edit = {"architecture": {"model_id": "example", "subproblems": [{
                    "subproblem_id": "example", "execution_status": "blocked", "objective": "估计截距与斜率",
                    "blocking_reason": "缺少 observations.xlsx，无法读取观测。",
                    "missing_inputs": ["observations.xlsx"], "recovery_action": "请补传工作簿后重新建模。",
                    "expected_outputs": ["截距与斜率"],
                }]}}
            else:
                edit = _proposal(self.line, ctx["locked_facts"])
            calls = [{"id": "call_" + name, "type": "function",
                      "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
                     for name, args in [("edit_model", edit), ("submit_model", {})]]
            return ModelResponse(choices=[{"finish_reason": "tool_calls",
                                           "message": {"role": "assistant", "tool_calls": calls}}])
        elif agent_name == "GuidanceModelReviewer_example" and not self.missing:
            reply = _review(self.line)
        else:
            raise ValueError(f"离线示例不支持该阶段 {agent_name}，未调用外部模型。")
        return ModelResponse(choices=[{"finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(reply, ensure_ascii=False),
        }}])
