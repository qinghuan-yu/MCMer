"""guidance audit responsibilities."""

from __future__ import annotations

import json
from pathlib import Path
from app.artifacts.guidance_audit_evidence import AssumptionNumbers, _check_minimum_guidance_evidence, _check_parameter_coverage, _check_registered_numbers
from app.artifacts.guidance_audit_sections import _check_blocked_disclosure, _check_data_source_section_context, _check_figure_coverage, _check_figure_interpretation_context, _check_identifiability_section_structure, _check_problem_understanding_section_context, _check_reader_decision_section_structure, _check_reader_guidance_value, _check_required_sections, _check_route_tradeoff_section_structure
from app.artifacts.guidance_audit_answers import _check_calculation_results_section_structure, _check_claim_registry_section_structure, _check_final_answer_evidence_binding, _check_parameter_source_table_structure, _check_review_section_error_context, _check_subproblem_steps_section_structure


def build_guidance_audit_report(
    *,
    guidance_markdown: str,
    guidance_context: dict[str, object] | None,
    result_registry: dict[str, object] | None,
    parameter_registry: dict[str, object] | None = None,
    figure_registry: dict[str, object] | None = None,
    artifact_root: Path | None = None,
    expected_fact_appendix: str = "",
    verification_rows: list[str] | None = None,
    parameter_table: list[str] | None = None,
    certificate_lines: list[str] | None = None,
    assumption_number_context: dict[str, AssumptionNumbers] | None = None,
    candidate_bound_context: dict[str, str] | None = None,
    operator_parameter_context: set[tuple[str, str]] | None = None,
) -> dict[str, object]:
    """Audit whether a guidance document is traceable enough to trust."""
    text = guidance_markdown or ""
    context = guidance_context if isinstance(guidance_context, dict) else {}
    results = result_registry if isinstance(result_registry, dict) else {}
    parameters = parameter_registry if isinstance(parameter_registry, dict) else {}
    figures = figure_registry if isinstance(figure_registry, dict) else {}

    blocks: list[dict[str, object]] = []
    warnings: list[dict[str, object]] = []

    _check_required_sections(text, context, blocks)
    _check_blocked_disclosure(text, results, blocks)
    if not _is_blocking_diagnostic(text):
        _check_reader_guidance_value(text, context, blocks)
        _check_reader_decision_section_structure(text, context, blocks)
        _check_problem_understanding_section_context(text, context, blocks)
        _check_data_source_section_context(text, context, results, parameters, blocks)
        _check_route_tradeoff_section_structure(text, context, blocks)
        _check_identifiability_section_structure(text, context, blocks)
        _check_claim_registry_section_structure(text, context, blocks)
        _check_subproblem_steps_section_structure(text, context, blocks)
        _check_calculation_results_section_structure(text, context, parameters, blocks)
        _check_final_answer_evidence_binding(text, context, results, parameters, blocks)
        _check_parameter_coverage(text, parameters, blocks)
        _check_parameter_source_table_structure(text, context, parameters, blocks)
        _check_review_section_error_context(text, context, blocks)
        _check_minimum_guidance_evidence(results, parameters, blocks)
        # 来源附录逐字对照已核验的题面与模型。正文数字仍逐项对照结果与参数。
        numeric_text = text.rstrip()
        numeric_text = _check_registered_table(numeric_text, results, blocks)
        for section_name, expected, code, fix in (
            ("参数与来源表", parameter_table, "parameter_table_mismatch", "按登记参数及审核后的模型重新生成参数表和来源。"),
            ("求解证书与最优性", certificate_lines, "certificate_mismatch", "按复核通过的求解节点重新生成证书和最优解统计。"),
        ):
            if expected is None:
                continue
            heading = f"## {section_name}\n"
            prefix, found, tail = numeric_text.partition(heading)
            section, boundary, rest = tail.partition("\n## ")
            if found or expected:
                if (expected and numeric_text.count(heading) == 1 and (not prefix or prefix.endswith("\n"))
                        and section.strip("\n").splitlines() == expected):
                    numeric_text = prefix + boundary + rest
                else:
                    blocks.append({"type": code, "location": section_name, "severity": "high", "fix": fix})
        if expected_fact_appendix:
            if numeric_text.endswith("\n" + expected_fact_appendix):
                numeric_text = numeric_text.removesuffix(expected_fact_appendix)
            else:
                blocks.append({"type": "fact_trace_mismatch", "location": "题面事实追踪",
                               "severity": "high", "fix": "Regenerate the trace from the verified source and ModelIR."})
        if verification_rows:
            # 验证计数只属于相应的状态表，不能授权正文中的同值数学结论。
            summary = "\n".join(verification_rows)
            if summary in numeric_text:
                numeric_text = numeric_text.replace(summary, "", 1)
            else:
                blocks.append({"type": "verification_summary_mismatch", "location": "可信度摘要",
                               "severity": "high", "fix": "Render the recorded verification layers."})
        if candidate_bound_context or operator_parameter_context:
            lines = numeric_text.splitlines()
            section = ""
            for index, line in enumerate(lines):
                if line.startswith("## "):
                    section = line
                if section == "## 模型选择理由" and candidate_bound_context:
                    lines[index] = candidate_bound_context.get(line, line)
                if (section == "## 分问题建模步骤" and operator_parameter_context and index
                        and (lines[index-1], line) in operator_parameter_context):
                    lines[index] = ""
            numeric_text = "\n".join(lines)
        _check_registered_numbers(numeric_text, results, parameters, blocks, assumption_number_context)
        _check_figure_interpretation_context(text, context, figures, blocks)
        _check_figure_coverage(text, figures, artifact_root, blocks)

    status = "PASS"
    if blocks:
        status = "BLOCK"
    elif warnings:
        status = "PARTIAL"

    return {
        "artifact_type": "guidance",
        "status": status,
        "scores": _score_report(
            text=text,
            blocks=blocks,
            warnings=warnings,
            result_registry=results,
            parameter_registry=parameters,
        ),
        "blocks": blocks,
        "warnings": warnings,
    }


def _check_registered_table(text, results, blocks):
    """逐行匹配题号、字段、值、状态和证据。仅数字相同无法证明对应关系。"""
    answers = [row for row in results.get("verified_results", []) if isinstance(row, dict) and "value" in row]
    cutting = [row for row in answers if isinstance(row["value"], dict)
               and row["value"].get("kind") == "cuboid_cut_sequence"]
    if not cutting and not any(row.get("source_node") for row in answers):
        return text
    from app.guidance.renderer import REGISTERED_HEADER, registered_answer_rows

    heading = "## 最终答案与应填表格\n"
    prefix, found, tail = text.partition(heading)
    section, boundary, rest = tail.partition("\n## ")
    try:
        expected = registered_answer_rows(results)
        body = section.strip("\n").splitlines()
        if (found and text.count(heading) == 1 and (not prefix or prefix.endswith("\n"))
                and (body == [*REGISTERED_HEADER, *expected] or (cutting and body == expected))):
            if not cutting:
                return text
            # 仅在本表允许有理数切割费用的显示形式，正文仍须单独核验。
            others = [row for row in answers if row not in cutting]
            rows = registered_answer_rows({"verified_results": others})
            return prefix + heading + "\n".join(rows) + boundary + rest
    except (KeyError, ValueError, TypeError, ArithmeticError):
        pass
    blocks.append({"type": "result_table_mismatch", "location": "最终答案与应填表格", "severity": "high",
                   "fix": "请按登记记录逐项重新生成答案、状态和证据引用。"})
    return text


def _is_blocking_diagnostic(text: str) -> bool:
    return text.startswith((
        "# 计算链路阻断诊断",
        "# 建模链路阻断诊断",
        "# 结果复核阻断诊断",
    ))


def _score_report(
    *,
    text: str,
    blocks: list[dict[str, object]],
    warnings: list[dict[str, object]],
    result_registry: dict[str, object],
    parameter_registry: dict[str, object],
) -> dict[str, float]:
    verified = result_registry.get("verified_results", [])
    blocked = result_registry.get("blocked_results", [])
    parameters = parameter_registry.get("parameters", [])

    verified_count = len(verified) if isinstance(verified, list) else 0
    blocked_count = len(blocked) if isinstance(blocked, list) else 0
    parameter_count = len(parameters) if isinstance(parameters, list) else 0

    block_types = {str(block.get("type")) for block in blocks}
    warning_penalty = min(len(warnings) * 0.08, 0.4)

    return {
        "result_traceability": 0.0 if "unregistered_numeric_claim" in block_types else (1.0 if verified_count else 0.5),
        "parameter_provenance": 0.0 if "missing_parameter_registry_coverage" in block_types else (1.0 if parameter_count else 0.4),
        "blocked_disclosure": 0.0 if "blocked_items_not_disclosed" in block_types else (1.0 if blocked_count else 1.0),
        "guidance_actionability": max(0.0, min(1.0, (0.8 if text.strip() else 0.0) - warning_penalty)),
    }


def report_to_json(report: dict[str, object]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2)
