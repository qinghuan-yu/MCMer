"""Guidance 职责边界：guidance_rendering.sections。"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from app.guidance.artifacts import current_report_format
from app.guidance.model_validation.contracts import finite_number
from app.guidance.model_validation.integer_proof import EnumerationLimit, enumerate_optimum, integer_constraint_rows
from app.guidance.output_references import supporting_output_ref
from app.guidance.provenance import ReportOrigin

from app.guidance.guidance_rendering.data import (
    _cell,
    _final_answer_tables,
    _guidance_text,
    _identifiability_analysis,
    _join_claim_items,
    _raw_reader_decision_guide,
    _reader_decision_item_text,
    _text_has_any,
)


def _append_fact_traceability(
    markdown: str,
    *,
    problem_spec: dict[str, Any] | None,
    model: dict[str, Any],
    origin: ReportOrigin | None = None,
) -> str:
    if markdown and origin and origin.example_note:
        first, _, rest = markdown.partition("\n")
        markdown = first + "\n\n> " + origin.example_note + "\n" + rest
    if not isinstance(problem_spec, dict):
        return markdown
    facts = problem_spec.get("locked_facts", [])
    uncertainties = problem_spec.get("uncertainties", [])
    if not isinstance(facts, list) or not isinstance(uncertainties, list):
        return markdown

    model_paths: dict[str, list[str]] = {}
    for subproblem in model.get("subproblems", []):
        if not isinstance(subproblem, dict):
            continue
        subproblem_id = str(subproblem.get("subproblem_id") or "")
        for binding in subproblem.get("fact_bindings", []):
            if not isinstance(binding, dict):
                continue
            fact_id = str(binding.get("fact_id") or "")
            paths = binding.get("model_paths", [])
            if not fact_id or not isinstance(paths, list):
                continue
            model_paths.setdefault(fact_id, []).extend(
                f"{subproblem_id}:{path}" for path in paths
            )

    lines = [markdown.rstrip(), "", "## 题面事实追踪", ""]
    interpreted = origin.interpreted if origin else {}
    if interpreted:
        lines.extend(["标为“原文解释与推导”的条目来自歧义裁决。请按所引段落审阅其口径，"
                      "勿视为原文直接给定的数值或独立计算证明。", ""])
    if facts:
        lines.extend([
            "| fact_id | 题面事实 | 值/单位 | 适用子问题 | InputCatalog 来源 | ModelIR 路径 |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for fact in facts:
            if not isinstance(fact, dict):
                continue
            value_unit = f"{fact.get('value')} {fact.get('unit') or ''}".strip()
            decision = interpreted.get(fact.get("fact_id"))
            label = f"【原文解释与推导 · {decision}】" if decision else ""
            lines.append(
                "| {fact_id} | {statement} | {value_unit} | {scope} | {sources} | {paths} |".format(
                    fact_id=_cell(fact.get("fact_id")),
                    statement=_cell(label + str(fact.get("statement") or "")),
                    value_unit=_cell(value_unit),
                    scope=_cell(_join_claim_items(fact.get("subproblem_ids"))),
                    sources=_cell(_join_claim_items(fact.get("source_refs"))),
                    paths=_cell(_join_claim_items(model_paths.get(str(fact.get("fact_id")), []))),
                )
            )
    else:
        lines.append("- ProblemSpec 未登记 locked facts。")

    lines.extend(["", "### 题意歧义", ""])
    if uncertainties:
        for uncertainty in uncertainties:
            if not isinstance(uncertainty, dict):
                continue
            lines.append(
                "- `{id}`：{statement}；作用域：{scope}；候选值：{values}；来源：{sources}。".format(
                    id=_cell(uncertainty.get("uncertainty_id")),
                    statement=_cell(uncertainty.get("statement")),
                    scope=_cell(_join_claim_items(uncertainty.get("subproblem_ids"))),
                    values=_cell(_join_claim_items(uncertainty.get("candidate_values"))),
                    sources=_cell(_join_claim_items(uncertainty.get("source_refs"))),
                )
            )
    else:
        lines.append("- 上述歧义已裁决，当前没有未决项。" if interpreted else "- ProblemSpec 未登记题意歧义。")
    return "\n".join(lines) + "\n"

def _verification_layers(verification_report: dict[str, Any]) -> list[tuple[str, dict]]:
    adequacy = verification_report.get("model_adequate")
    adequacy = adequacy if isinstance(adequacy, dict) else {}
    return [
        (label, layer if isinstance(layer, dict) else {})
        for label, layer in (
            ("执行正确性", verification_report.get("execution_verified")),
            ("证据可追溯性", verification_report.get("evidence_supported")),
            ("题面事实覆盖", adequacy.get("source_coverage")),
            ("数学对应审核", adequacy.get("mathematical_review")),
            ("数值复核", adequacy.get("numerical_validation")),
            ("模型充分性", adequacy),
        )
    ]


def _verification_layer_rows(verification_report: dict[str, Any]) -> list[str]:
    rows: list[str] = []
    for label, layer in _verification_layers(verification_report):
        layer_status = _cell(layer.get("status") or "not_assessed")
        reasons = layer.get("reasons")
        reason_text = _join_claim_items(reasons) or "未登记说明"
        rows.append(f"| {label} | `{layer_status}` | {_cell(reason_text)} |")
    return rows

def _verification_layer_summaries(verification_report: dict[str, Any]) -> list[str]:
    summaries: list[str] = []
    for label, layer in _verification_layers(verification_report):
        summaries.append(f"{label}：`{layer.get('status') or 'not_assessed'}`。")
    return summaries

def _calculation_context_lines(
    result_registry: dict[str, Any],
    parameter_registry: dict[str, Any],
) -> list[str]:
    lines: list[str] = []

    equations: list[str] = []
    solvers: list[str] = []
    for analysis in _identifiability_analysis(result_registry):
        equation = _guidance_text(analysis.get("equation")).strip()
        if equation and equation != "待确认" and equation not in equations:
            equations.append(equation)
        selection_rule = _guidance_text(analysis.get("selection_rule")).strip()
        if selection_rule and selection_rule != "待确认" and selection_rule not in solvers:
            solvers.append(selection_rule)

    if equations:
        lines.append("- 公式/模型方程：" + "；".join(f"`{equation}`" for equation in equations[:5]))
    else:
        lines.append("- 公式/模型方程：当前结果注册表未登记已执行模型，不能引用候选公式。")

    parameter_refs = _calculation_parameter_refs(parameter_registry)
    if parameter_refs:
        lines.append("- 参数证据：" + "；".join(parameter_refs[:8]))
    else:
        lines.append("- 参数证据：当前未登记可引用参数，不能发布未绑定来源的数值结论。")

    if solvers:
        lines.append("- 求解/拟合方法：" + "；".join(solvers[:6]))
    else:
        lines.append("- 求解/拟合方法：当前结果注册表未登记已执行求解规则。")
    return lines

def _calculation_parameter_refs(parameter_registry: dict[str, Any]) -> list[str]:
    parameters = parameter_registry.get("parameters", [])
    if not isinstance(parameters, list):
        return []
    refs: list[str] = []
    for parameter in parameters:
        if not isinstance(parameter, dict):
            continue
        parameter_id = _cell(parameter.get("id"))
        symbol = _cell(parameter.get("symbol"))
        status = _cell(parameter.get("trust_status"))
        refs.append(f"`{parameter_id}`/{symbol}（{status}）")
    return refs

def _data_source_lines(
    parameter_registry: dict[str, Any],
    result_registry: dict[str, Any],
) -> list[str]:
    sources = _registered_data_sources(parameter_registry, result_registry)
    source_text = "、".join(f"`{source}`" for source in sources[:8]) if sources else "参数表和结果表登记的 source_ref/source_data"
    return [
        f"- 来源文件/数据表：{source_text}。",
        "- 观测数据/输入字段：只把题设或附件中直接观测到的量写成 data evidence；未观测的目标、状态变量或支路量必须在可辨识性分析中标为 unknown。",
        "- 时间/样本口径：按题面、附件字段和参数表登记的 time/period/sample/unit 统一；若题面给的是采样序号，就禁止在正文混用分钟制延迟。",
        "- 预处理与可信状态：清洗、单位换算、缺失值处理和代表性假设必须追踪到参数与来源表或 result_registry，不得只写“系统已登记”。",
    ]

def _registered_data_sources(
    parameter_registry: dict[str, Any],
    result_registry: dict[str, Any],
) -> list[str]:
    sources: list[str] = []
    for parameter in parameter_registry.get("parameters", []):
        if not isinstance(parameter, dict):
            continue
        for key in ("source_ref", "source_location"):
            value = str(parameter.get(key) or "").strip()
            if value and value not in sources:
                sources.append(value)

    result_groups = (
        result_registry.get("verified_results", []),
        result_registry.get("blocked_results", []),
        result_registry.get("warning_results", []),
    )
    for group in result_groups:
        if not isinstance(group, list):
            continue
        for result in group:
            if not isinstance(result, dict):
                continue
            for key in ("source_data", "input_files", "source_ref"):
                value = result.get(key)
                if isinstance(value, list):
                    candidates = value
                else:
                    candidates = [value]
                for candidate in candidates:
                    text = str(candidate or "").strip()
                    if text and text not in sources:
                        sources.append(text)
    return sources

def _problem_understanding_lines(
    model: dict[str, Any],
    result_registry: dict[str, Any],
) -> list[str]:
    lines = [
        str(model.get("problem_summary") or "依据题目拆解契约完成当前子问题的建模与计算。").strip()
    ]

    for item in _raw_reader_decision_guide(result_registry):
        text = _guidance_text(_reader_decision_item_text(item)).strip()
        if text and text not in lines:
            lines.append(f"- {text}")

    combined = "\n".join(lines).lower()
    if not _text_has_any(combined, ("observ", "观测", "数据", "输入", "附件", "样本")):
        lines.append("- 观测数据/inputs：以数据与来源章节、参数注册表和 result_registry.source_data 登记为准。")
    if not _text_has_any(combined, ("unknown", "未知", "待求", "目标", "决策变量", "输出")):
        lines.append("- 未知目标/outputs：以已审核模型的目标、参数、状态变量和最终答案表为准。")
    if not _text_has_any(
        combined,
        ("time", "period", "sample", "coordinate", "时间", "时刻", "样本", "口径", "单位", "采样"),
    ):
        lines.append("- 时间/数据口径：以题设、附件字段、样本/period/time 单位和参数表登记为准。")
    return lines

def integer_proof_description(proof, labels) -> str:
    text = (f"独立枚举 {proof.candidate_count} 个候选点，"
            f"{proof.feasible_count} 个可行点，最优解共 {proof.optimal_count} 个。")
    if proof.optimal_points:
        names = ", ".join(_cell(name) for name in labels)
        points = "、".join("(" + ", ".join(map(str, point)) + ")" for point in proof.optimal_points)
        label = "唯一最优解" if proof.optimal_count == 1 else "全部最优解"
        text += f"{label} ({names}) 为 {points}。"
    else:
        text += "清单较长，仅给出数量及一组最优解。"
    return text


def _integer_proof_line(solution: dict, reference: str) -> str:
    compiled = solution["compiled_model"]
    try:
        proof = enumerate_optimum(compiled, candidate=solution["x"])
    except EnumerationLimit:
        return f"- 对已执行的整数模型，精确分支复核排除了更优点。未核定并列最优解数量。证据见 {reference}。"
    description = integer_proof_description(proof, compiled["variable_labels"])
    return f"- 对已执行的整数模型，从约束和变量边界推得有限范围。{description}证据见 {reference}。"


def _constraint_table(solution: dict, node: str) -> list[str]:
    rows = integer_constraint_rows(solution["compiled_model"], solution["x"])
    if not rows:
        return []
    lines = [
        "", f"节点 `{_cell(node)}` 的整数解逐条回代。下界余量为取值减下界，上界余量为上界减取值。横线表示该侧没有限制。", "",
        "| 约束 | 取值 | 下界 | 上界 | 下界余量 | 上界余量 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        fields = ("label", "activity", "lower", "upper", "lower_slack", "upper_slack")
        lines.append("| " + " | ".join(_cell(row[k]) if row[k] is not None else "—" for k in fields) + " |")
    return lines


def _milp_certificate_lines(model: dict, registry: dict, executed_nodes: set[str], report: dict) -> list[str]:
    numerical = report.get("model_adequate", {}).get("numerical_validation", {})
    layers = (report.get("execution_verified", {}), report.get("evidence_supported", {}), numerical)
    if any(layer.get("status") != "passed" for layer in layers):
        return []
    eligible = {
        (sub["subproblem_id"], component["solver_node_id"])
        for sub in model.get("subproblems", [])
        for component in sub.get("execution_components", [])
        if component["kind"] == "indexed_linear" and component["solver_node_id"] in executed_nodes
    }
    checks = numerical.get("checks", {})
    show_constraints = current_report_format(registry)
    lines = []
    published = {(item.get("subproblem_id"), item.get("source_node")) for item in registry.get("verified_results", [])}
    counts = Counter(sid for sid, _ in eligible & published)
    sources = {supporting_output_ref(sid, name): data
               for sid, group in registry.get("supporting_outputs", {}).items() for name, data in group.items()}
    for result in registry.get("verified_results", []):
        key = (result.get("subproblem_id"), result.get("source_node"))
        if key not in eligible:
            continue
        ref = result.get("support_ref")
        source = sources.get(ref) if ref else result
        if not source or source.get("source_node") != key[1] or not isinstance(source.get("value"), dict):
            continue
        eligible.remove(key)
        solution = source["value"]
        prefix = f"{key[0]}.mixed_integer_linear_optimization."
        if counts[key[0]] > 1 or prefix + key[1] + ".bound_and_gap" in checks:
            prefix += key[1] + "."
        reference = "`" + _cell(ref or f"result_registry.json#{result['id']}") + "`"
        certificate = solution.get("bound_certificate", {})
        primal, dual = certificate.get("primal_bound"), certificate.get("dual_bound")
        gap = solution.get("solver", {}).get("mip_gap")
        if checks.get(prefix + "bound_and_gap") == "passed" and all(finite_number(n) for n in (primal, dual, gap)):
            lines.append(f"- 节点 `{_cell(key[1])}` 的求解证书记录原始界 {primal}，对偶界 {dual}，相对间隙 {gap}。证据见 {reference}。")
            if solution.get("compiled_model", {}).get("integrality") and all(
                    value == 1 for value in solution["compiled_model"]["integrality"]):
                lines.append(_integer_proof_line(solution, reference))
                if show_constraints and all(checks.get(prefix + field) == "passed" for field in (
                    "feasibility_and_conservation", "integrality_recompute", "objective_recompute",
                )):
                    lines.extend(_constraint_table(solution, key[1]))
        baseline = solution.get("baseline", {})
        if (checks.get(prefix + "baseline_comparison") == "passed" and baseline.get("feasible") is True
                and finite_number(baseline.get("objective_value"))):
            method = "求解器以零目标求出可行点，" if baseline.get("method") == "zero_objective_feasible_point" else ""
            lines.append(f"- {method}可行基线点的原目标值为 {baseline['objective_value']}。证据见 {reference}。")
    return lines


def operator_description(operator: dict, executed: bool) -> tuple[str, str]:
    route = "已执行算子" if executed else "模型拟定的算子"
    header = (f"- {route} `{_cell(operator['operator_id'])}`，节点 `{_cell(operator['node_id'])}`，"
              f"输出 {_join_claim_items(operator['outputs'])}。")
    if not operator.get("parameters"):
        return header, ""
    params = json.dumps(operator["parameters"], ensure_ascii=False, separators=(", ", ": "))
    preview = params if len(params) <= 360 else params[:360] + "…（完整参数见 approved_model_ir.json）"
    return header, f"  - 模型登记的算子参数 `{_cell(preview)}`。"


def _registered_subproblem_modeling_lines(
    result_registry: dict[str, Any],
    model: dict[str, Any],
    executed_nodes: set[str],
) -> list[str]:
    analyses = _identifiability_analysis(result_registry)
    answer_tables = _final_answer_tables(result_registry)
    lines: list[str] = []
    for subproblem in model.get("subproblems", []):
        if subproblem.get("execution_status") == "blocked":
            lines.extend(_blocked_subproblem_modeling_lines(subproblem))
            continue
        lines.extend(["", f"**{_cell(subproblem.get('subproblem_id'))}**", "",
                      f"- 建模目标：{_cell(subproblem.get('objective'))}"])
        for component in subproblem.get("execution_components", []):
            if component["kind"] == "indexed_linear":
                indexed = component["model"]
                node = component["solver_node_id"]
                route = "已执行求解节点" if node in executed_nodes else "模型拟定的求解节点"
                lines.extend([
                    f"- 索引模型参数：{_join_claim_items([p['id'] for p in indexed['parameters']])}。",
                    f"- 约束：{_join_claim_items([c['id'] for c in indexed['constraints']])}。",
                    f"- {route} `{_cell(node)}` 使用 `optimization.milp`。",
                ])
            else:
                for operator in component.get("operators", []):
                    header, params = operator_description(operator, operator["node_id"] in executed_nodes)
                    lines.append(header)
                    if params:
                        lines.append(params)
                    if operator["operator_id"] == "science.numpy_steps" and operator["node_id"] in executed_nodes:
                        lines.extend([
                            "- 按原始列和行序读取数据。使用 Python、NumPy 及所需的 SciPy 数值函数逐步求值。",
                            "- 从原表另用标量方法核对每一步和全部输出。数值通过不能证明公式、单位或采样合理。",
                            "- 已批准的算式见 code/numpy_steps.py.txt，完整序列和依赖见 result_registry.json。",
                        ])
                    if operator["operator_id"] == "regression.additive_formula" and operator["node_id"] in executed_nodes:
                        lines.extend([
                            "- 逐行将 t 减去对应延迟后代入分量公式，再加总与原表响应比较。固定式直接计算，未知系数按最小二乘估计。",
                            "- 在已声明的系数界和候选内比较均方根误差。指定取值点使用分量自身时刻，不能把它与延迟后的总量混淆。",
                            "- 从原表重新构造方程并独立复算。结论限于确认的公式和条件，不能据此证明各分量是真值。",
                        ])
                    if operator["operator_id"] == "graph.shortest_path_max_flow" and operator["node_id"] in executed_nodes:
                        lines.extend([
                            "- 求解步骤为按原方向读取非负边权，使用 Dijkstra 算法更新最短距离，从终点沿前驱回溯路径。",
                            "- 用 Bellman-Ford 逐边松弛复算距离，并把路径上各段的权重相加核对。节点编号从零开始。",
                        ])
                for candidate in subproblem.get("candidate_models", []):
                    if candidate.get("role") == "recommended":
                        lines.append(f"- 模型拟定的适用边界：{_cell(candidate['applicability_boundary'])}")
        for answer in subproblem.get("final_answers", []):
            lines.append(f"- 模型拟定的输出项 `{_cell(answer['id'])}`，说明原文为“{_cell(answer['item'])}”。")
    if analyses:
        for analysis in analyses:
            subproblem_id = str(analysis.get("subproblem_id") or "unknown")
            lines.extend([
                f"### 子问题 {_cell(subproblem_id)}",
                "",
                f"- 目标：{_guidance_text(analysis.get('guidance'))}",
                f"- 已执行模型/公式：`{_guidance_text(analysis.get('equation'))}`",
                f"- 参数或未知量：{_guidance_text(analysis.get('unknowns'))}",
                f"- 观测输入：{_guidance_text(analysis.get('observed'))}",
                f"- 约束与秩条件：{_guidance_text(analysis.get('rank_condition'))}",
                f"- 缺失信息/适用边界：{_guidance_text(analysis.get('missing_information'))}",
                "- 求解步骤 1：按已登记观测构建设计矩阵并拟合上述模型。",
                f"- 求解步骤 2：{_guidance_text(analysis.get('selection_rule'))}",
                f"- 唯一性结论：{_guidance_text(analysis.get('conclusion'))}",
            ])
            for row in _matching_final_answer_rows(answer_tables, subproblem_id):
                lines.append(
                    "- 已登记输出：{item}；答案：{answer}；状态：{status}；证据：{evidence}。".format(
                        item=_guidance_text(row.get("answer_item")),
                        answer=_guidance_text(row.get("answer") or row.get("blocked_reason")),
                        status=_cell(row.get("status")),
                        evidence=_cell(_join_claim_items(row.get("evidence_ids"))),
                    )
                )
            lines.append("")

        for subproblem in model.get("subproblem_models", []):
            if isinstance(subproblem, dict) and subproblem.get("execution_status") == "blocked":
                lines.extend(_blocked_subproblem_modeling_lines(subproblem))
        return lines

    for subproblem in model.get("subproblem_models", []):
        if not isinstance(subproblem, dict):
            continue
        if subproblem.get("execution_status") == "blocked":
            lines.extend(_blocked_subproblem_modeling_lines(subproblem))
            continue
        lines.extend([
            f"### 子问题 {_cell(subproblem.get('subproblem_id'))}",
            "",
            f"- 目标：{_guidance_text(subproblem.get('objective'))}",
            f"- 方法：{_guidance_text(subproblem.get('selected_method'))}",
            f"- 选择理由：{_guidance_text(subproblem.get('rationale'))}",
        ])
        for equation in subproblem.get("equations", []):
            lines.append(f"- 公式：`{_guidance_text(equation)}`")
        for parameter in subproblem.get("parameters", []):
            if isinstance(parameter, dict):
                lines.append(
                    f"- 参数 `{_cell(parameter.get('symbol'))}`："
                    f"{_guidance_text(parameter.get('meaning'))}。"
                )
        for constraint in subproblem.get("constraints", []):
            lines.append(f"- 约束：{_guidance_text(constraint)}")
        for index, step in enumerate(subproblem.get("solve_steps", []), start=1):
            lines.append(f"- 求解步骤 {index}：{_guidance_text(step)}")
        for result in subproblem.get("expected_results", []):
            lines.append(f"- 预期结果：{_guidance_text(result)}")
        lines.append("")
    return lines

def _matching_final_answer_rows(
    answer_tables: list[dict[str, Any]],
    analysis_id: str,
) -> list[dict[str, Any]]:
    base_id = analysis_id.split("-", 1)[0]
    rows: list[dict[str, Any]] = []
    for table in answer_tables:
        table_rows = table.get("rows", [])
        if not isinstance(table_rows, list):
            continue
        for row in table_rows:
            if not isinstance(row, dict):
                continue
            row_id = str(row.get("subproblem_id") or "")
            if row_id == analysis_id or row_id == base_id:
                rows.append(row)
    return rows

def _blocked_subproblem_modeling_lines(subproblem: dict[str, Any]) -> list[str]:
    lines = [
        f"### 子问题 {_cell(subproblem.get('subproblem_id'))}",
        "",
        f"- 目标：{_guidance_text(subproblem.get('objective'))}",
        "- 执行状态：`blocked`，不生成公式、参数或数值。",
        f"- 阻断原因：{_guidance_text(subproblem.get('blocking_reason'))}",
        f"- 缺失输入：{_guidance_text(_join_claim_items(subproblem.get('missing_inputs')))}",
        f"- 恢复动作：{_guidance_text(subproblem.get('recovery_action'))}",
    ]
    for result in subproblem.get("expected_results", []):
        lines.append(f"- 恢复后预期输出：{_guidance_text(result)}")
    lines.append("")
    return lines
