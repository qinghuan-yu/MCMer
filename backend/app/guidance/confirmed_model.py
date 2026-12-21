"""Project a human-confirmed sheet into the existing modeling, review and validation stages."""
from __future__ import annotations

from app.guidance.confirmation import conditions, load_confirmation
from app.guidance.contracts import ProblemSpec
from app.guidance.indexed_linear import expand_indexed_linear_model
from app.guidance.math_workspace import MathWorkspace
from app.guidance.model_review_contracts import ModelIRReview
from app.guidance.model_sheet import IntegerSheet, LineSheet
from app.guidance.formula_sheet import FormulaSheet
from app.guidance.route_model import RouteSheet
from app.guidance.science_sheet import ScienceSheet

SID = "confirmed"
BASE = "/execution_components/0/"


def _facts(sheet):
    if isinstance(sheet, (RouteSheet, FormulaSheet, ScienceSheet)):
        return sheet.facts
    if isinstance(sheet, LineSheet):
        return [("sample", sheet.count), ("roles", "自变量与响应变量"), ("fit_method", "带截距直线")]
    return [("domain", "非负整数"), ("goal", sheet.sense),
            *((f"limit{i}", rhs) for i, (_, _, rhs) in enumerate(sheet.rows, 1))]


def _problem(sheet, input_catalog):
    blocks = input_catalog["blocks"]
    facts = [{"fact_id": name, "semantic_key": name, "value": value, "unit": "",
              "statement": block["text"], "source_refs": [block["source_ref"]], "subproblem_ids": [SID]}
             for (name, value), block in zip(_facts(sheet), blocks)]
    objective = {LineSheet: "求带截距直线的截距和斜率", IntegerSheet: "求最优整数决策与目标值",
                 FormulaSheet: "按给定公式求各分量、参数和重构误差",
                 ScienceSheet: "按给定步骤逐项计算所选原始列并报告指定输出",
                 RouteSheet: "求指定起终点的最小累计权重及一条对应有向路径"}[type(sheet)]
    return ProblemSpec.model_validate({
        "task_summary": "按用户确认条件" + objective,
        "subproblems": [{"id": SID, "objective": objective, "depends_on_subproblem_ids": [],
                         "required_fact_ids": [f["fact_id"] for f in facts], "required_uncertainty_ids": []}],
        "locked_facts": facts,
    })


def _integer_edit(sheet: IntegerSheet, facts, part):
    def terms(coefficients):
        return [{"variable": {"variable_id": name}, "coefficient": {"kind": "constant", "value": value}}
                for name, value in zip(sheet.variables, coefficients, strict=True) if value]

    relations = {"<=": "less_equal", ">=": "greater_equal", "=": "equal"}
    part["data"] = [{"id": "conditions", "source_ref": facts[0].source_refs[0], "fields": {"domain": "变量"}}]
    return {
        "index_sets": [],
        "variables": [{"id": name, "domain": "integer", "lower_bound": 0, "source_fact_ids": ["domain"]}
                      for name in sheet.variables],
        "parameters": [{"id": fact.fact_id, "source_kind": "static",
                        "binding": {"kind": "fact", "fact_id": fact.fact_id}} for fact in facts[2:]],
        "objective": {"sense": sheet.sense, "terms": terms(sheet.objective), "source_fact_ids": ["goal"]},
        "constraints": [
            {"id": f"c{i}", "terms": terms(row), "relation": relations[relation],
             "rhs": {"kind": "parameter", "parameter_id": f"limit{i}"}, "source_fact_ids": [f"limit{i}"]}
            for i, (row, relation, _) in enumerate(sheet.rows, 1)
        ],
    }


def _line_operators(sheet: LineSheet):
    return [
        {"node_id": "read", "operator_id": "data.read_excel_table", "inputs": {"source": sheet.source},
         "outputs": ["table"], "source_fact_ids": ["sample", "roles"],
         "parameters": {"sheet": sheet.sheet or 0, "columns": [sheet.x, sheet.y],
                        "rename": {sheet.x: "predictor", sheet.y: "response"}}},
        {"node_id": "estimate", "operator_id": "regression.basis_least_squares",
         "inputs": {"x": "table.predictor", "y": "table.response"}, "outputs": ["line_fit"],
         "source_fact_ids": ["fit_method"], "parameters": {"basis": [{"kind": "constant"}, {"kind": "identity"}]}},
    ]


def _edit(sheet, spec, model_id):
    line = isinstance(sheet, LineSheet)
    graph = not isinstance(sheet, IntegerSheet)
    part = {
        "subproblem_id": SID, "execution_status": "solvable", "objective": spec.subproblems[0].objective,
        "execution_components": ["operator_graph" if graph else "indexed_linear_model"],
        "assumptions": [],
        "candidate_models": [
            {"id": role, "role": role, "selection_metric": "rmse" if line else "objective_value",
             "applicability_boundary": "仅描述所选原始观测。" if line else "决策变量取非负整数。",
             "operator_node_ids": ["read", "estimate"] if line else []}
            for role in ("baseline", "recommended")
        ],
        "validation": {
            "model_families": ["regression" if line else "mixed_integer_linear_optimization"],
            "identifiability_checks": ["design_rank" if line else "bounded_domain"],
            "evidence_checks": ["source_rows"], "robustness_checks": ["residuals" if line else "integer_feasibility"],
        },
        "final_answers": [{
            "id": "fit" if line else "optimum", "item": "截距与斜率" if line else "非负整数解及目标值",
            "value_ref": "line_fit" if line else "solution", "status": "chosen_under_prior",
            "evidence_ids": ["estimate" if line else "solve_indexed_model"],
        }],
    }
    edit = {"architecture": {"model_id": model_id, "subproblems": [part]}}
    if graph:
        part.update(
            variables=[{"id": "table", "role": "observed", "symbol": "D", "unit": "unspecified",
                        "shape": ["row", "column", "table"]}],
            operators=sheet.operators() if isinstance(sheet, (RouteSheet, FormulaSheet, ScienceSheet)) else _line_operators(sheet),
        )
    if isinstance(sheet, RouteSheet):
        part.update(
            data=[{"id": "roads", "source_ref": sheet.source,
                   "fields": {k: getattr(sheet.draft, k) for k in ("tail", "head", "weight", "capacity")}}],
            candidate_models=[
                {"id": role, "role": role, "selection_metric": "distance",
                 "applicability_boundary": scope, "operator_node_ids": ["read", "route"]}
                for role, scope in [("baseline", "按最少边数选路，仅用于对照。"),
                                    ("recommended", "非负权重静态有向路网，不计流量对耗时的影响。")]],
            validation={"model_families": ["graph"], "identifiability_checks": ["connectivity_certificate"],
                        "evidence_checks": ["shortest_path_certificate", "flow_certificate"],
                        "robustness_checks": ["min_cut_certificate"]},
            final_answers=[{"id": "journey", "item": "最短路径及累计权重", "value_ref": "network_result",
                            "status": "chosen_under_prior", "evidence_ids": ["route"]}],
        )
    elif isinstance(sheet, ScienceSheet):
        part.update(
            data=[{"id": "observations", "source_ref": sheet.source,
                   "fields": {b.name: b.column for b in sheet.draft.bindings}}],
            candidate_models=[
                {"id": role, "role": role, "selection_metric": "step_agreement",
                 "applicability_boundary": scope, "operator_node_ids": ["read", "calculate"]}
                for role, scope in [("baseline", "用标量方法按原始列逐步复核。"),
                                    ("recommended", "按已确认的表达式和原表顺序执行数值运算。")]],
            validation={"model_families": ["science"], "identifiability_checks": ["column_identity"],
                        "evidence_checks": ["source_rows", "intermediate_values"],
                        "robustness_checks": ["finite_domain", "scalar_replay"]},
            final_answers=[{"id": "science", "item": "指定输出及逐步计算结果", "value_ref": "science_result",
                            "status": "chosen_under_prior", "evidence_ids": ["calculate"]}],
        )
    elif isinstance(sheet, FormulaSheet):
        part.update(
            data=[{"id": "observations", "source_ref": sheet.source,
                   "fields": {"x": sheet.draft.x, "y": sheet.draft.y}}],
            candidate_models=[
                {"id": role, "role": role, "selection_metric": "rmse", "applicability_boundary": scope,
                 "operator_node_ids": ["read", "estimate"]}
                for role, scope in [("baseline", "以原始响应均值作误差对照。"),
                                    ("recommended", "仅在确认的分量、延迟、系数界及候选内计算。")]],
            validation={"model_families": ["regression"], "identifiability_checks": ["design_rank", "grid_separation"],
                        "evidence_checks": ["source_rows", "formula_components"], "robustness_checks": ["residuals"]},
            final_answers=[{"id": "formula", "item": "给定方案下的分量、参数与误差", "value_ref": "formula_fit",
                            "status": "chosen_under_prior", "evidence_ids": ["estimate"]}],
        )
    elif line:
        part["data"] = [{"id": "observations", "source_ref": sheet.source, "fields": {"x": sheet.x, "y": sheet.y}}]
    else:
        edit.update(_integer_edit(sheet, spec.locked_facts, part))
    return edit


def check_equivalence(record, sheet, model_ir):
    """Compare the effective expanded matrix or exact read/fit graph, not just labels."""
    if record.model_id != model_ir.model_id or len(model_ir.subproblems) != 1:
        raise ValueError("确认记录与模型版本不一致。")
    sub, = model_ir.subproblems
    if sub.subproblem_id != SID or sub.execution_status != "solvable" or sub.assumptions:
        raise ValueError("确认模型不能附加其他子问或假设。")
    component, = sub.execution_components
    answer, = sub.final_answers
    if isinstance(sheet, (RouteSheet, FormulaSheet, ScienceSheet)):
        return sheet.check_model(component, answer)
    if isinstance(sheet, IntegerSheet):
        if component.kind != "indexed_linear" or answer.value_ref != "solution":
            raise ValueError("未提交确认的整数规划。")
        expanded, issues = expand_indexed_linear_model(component.model)
        if issues or any(expanded.get(key) != value for key, value in sheet.matrix().items()):
            raise ValueError("实际求解的变量、目标或约束与确认条件不符。")
        refs = {"domain": "model/variables", "goal": "model/objective",
                **{f"limit{i+1}": f"model/constraints/{i}" for i in range(len(sheet.rows))},
                "$objective": "model/objective", "$formulation": "model/constraints"}
    else:
        if component.kind != "operator_graph" or answer.value_ref != "line_fit":
            raise ValueError("未提交确认的直线拟合。")
        read, fit = component.operators
        if (read.operator_id != "data.read_excel_table" or read.inputs != {"source": sheet.source}
                or read.outputs != ["table"] or read.parameters.get("sheet") != (sheet.sheet or 0)
                or read.parameters.get("columns") != [sheet.x, sheet.y]
                or read.parameters.get("rename") != {sheet.x: "predictor", sheet.y: "response"}
                or set(read.parameters) != {"sheet", "columns", "rename"}
                or fit.operator_id != "regression.basis_least_squares" or fit.outputs != ["line_fit"]
                or fit.inputs != {"x": "table.predictor", "y": "table.response"}
                or fit.parameters != {"basis": [{"kind": "constant"}, {"kind": "identity"}]}):
            raise ValueError("拟合输入、列角色或方法与确认条件不符。")
        refs = {"sample": "operators/0", "roles": "operators/0", "fit_method": "operators/1",
                "$objective": "operators/1", "$formulation": "operators"}
    return refs


class ConfirmedModel:
    """Local input for the existing three stage interfaces. No LLM and no alternate executor."""

    def __init__(self, root, registry):
        self.record, self.sheet = load_confirmation(root)
        self.registry = registry

    async def decompose(self, *, input_catalog, question, **kwargs):
        if question.strip() != conditions(self.record, self.sheet).strip():
            raise ValueError("待计算的条件发生变化。")
        return _problem(self.sheet, input_catalog)

    async def model(self, *, problem_spec, evidence_profile, **kwargs):
        workspace = MathWorkspace(problem_spec=problem_spec, subproblem_id=SID,
                                  evidence_profile=evidence_profile, registry=self.registry)
        edit = _edit(self.sheet, problem_spec, self.record.model_id)
        for tool, payload in (("edit_model", edit), ("submit_model", {})):
            reply = workspace.execute(tool, payload)
            if not reply["ok"]:
                raise ValueError(f"确认模型未通过工作台校验。{reply['error']}")
        return workspace.result

    async def review(self, *, work_dir, input_catalog, problem_spec, model_ir, **kwargs):
        record, sheet = load_confirmation(work_dir)
        if record != self.record or problem_spec.locked_facts != _problem(sheet, input_catalog).locked_facts:
            raise ValueError("审核所用的确认记录或事实发生变化。")
        refs = check_equivalence(record, sheet, model_ir)
        rationale = {
            IntegerSheet: "已按确认条件核对展开后的各行系数、边界、整数域和目标。",
            LineSheet: "已按确认条件核对原始列、所选范围和带截距直线的计算图。",
            RouteSheet: "已核对原表全部有向边、起终点、权重列及计算图。",
            FormulaSheet: "已核对原表、全部公式、延迟、边界与取值点和计算图。",
            ScienceSheet: "已核对原表、所选列、计算表达式、输出变量和计算图。",
        }[type(sheet)]
        checks = [
            {"requirement_id": name, "status": "passed", "model_paths": [BASE + path],
             "rationale": rationale}
            for name, path in refs.items()
        ]
        return ModelIRReview.model_validate({
            "model_id": record.model_id, "subproblem_reviews": [
                {"subproblem_id": SID, "status": "approved", "mathematical_checks": checks},
            ],
        })
