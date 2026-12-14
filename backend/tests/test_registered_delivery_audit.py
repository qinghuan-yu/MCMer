"""正式答案表中每个标签、取值和来源都必须与同一次登记匹配。"""
import pytest

from app.artifacts.guidance_audit import build_guidance_audit_report
from app.guidance.renderer import REGISTERED_HEADER, registered_answer_rows


def issues(document, registry):
    audit = build_guidance_audit_report(
        guidance_markdown=document, guidance_context={}, result_registry=registry,
    )
    return {block["type"] for block in audit["blocks"]}


@pytest.mark.parametrize("value", [
    {"decision_values": {"x": 3, "y": 2}, "objective_value": 23},
    {"named_coefficients": {"intercept": 3.0, "slope": 2.0}},
])
def test_existing_numbers_cannot_be_reassigned_to_another_answer(value):
    registry = {"verified_results": [{"id": "answer", "source_node": "solver",
                "subproblem_id": "part", "status": "evidence_verified", "value": value}]}
    rows = registered_answer_rows(registry)
    report = "## 最终答案与应填表格\n\n" + "\n".join([*REGISTERED_HEADER, *rows]) + "\n\n## 说明\n"
    assert not issues(report, registry)
    for wrong in (rows[-1].replace(" 2", " 3"), rows[-1].replace("#answer", "#other"),
                  rows[-1].replace("evidence_verified", "candidate_design"), "", rows[-1] + "\n" + rows[-1]):
        assert "result_table_mismatch" in issues(report.replace(rows[-1], wrong), registry), wrong


def test_projected_answer_with_right_number_but_wrong_field_and_reference():
    registry = {"verified_results": [
        {"id": name, "value_ref": "fit.named_coefficients." + name,
         "support_ref": "result_registry.json#/supporting_outputs/line/fit",
         "subproblem_id": "line", "source_node": "fit_line", "status": "evidence_verified", "value": 1.0}
        for name in ("intercept", "slope")
    ]}
    text = "## 最终答案与应填表格\n" + "\n".join([*REGISTERED_HEADER, *registered_answer_rows(registry)])
    assert not issues(text, registry)
    for wrong in (text.replace("slope", "intercept"), text.replace("#intercept", "#slope"), text + "\n" + text):
        assert "result_table_mismatch" in issues(wrong, registry)


def test_a_wrong_optimal_count_cannot_be_published_even_if_the_number_occurs_elsewhere(tmp_path, monkeypatch):
    from app.guidance import guidance_stage
    from test_knapsack_delivery import run_case

    render = guidance_stage.render_verified_guidance

    def tamper(**kwargs):
        text = render(**kwargs)
        if "最优解共 1 个" in text:
            return text.replace("最优解共 1 个", "最优解共 16 个")
        return text.replace("## 必要计算结果", "## 求解证书与最优性\n\n- 最优解共 16 个。\n\n## 必要计算结果")

    monkeypatch.setattr(guidance_stage, "render_verified_guidance", tamper)
    status, _, publication = run_case(tmp_path, monkeypatch)
    assert status == publication == "blocked"
    assert "最优解共 16 个" not in (tmp_path / "guidance.md").read_text(encoding="utf-8")


def test_indexed_draft_preserves_the_exact_fields_to_be_checked():
    from app.guidance.model_ir_drafts import ModelIRGenerationDraft
    from test_scipy_milp_guidance import _proposal

    draft = _proposal([{"fact_id": "limit", "source_refs": ["question.txt#p1"]}])
    draft.pop("indexed_data")
    sub, = draft["subproblems"]
    ref = "solution.decision_values.x"
    sub["final_answers"][0]["value_ref"] = ref
    normalized = ModelIRGenerationDraft.model_validate(draft).normalize_indexed_execution()
    assert normalized.subproblems[0].final_answers[0].value_ref == ref


def test_each_projected_integer_certificate_requires_its_own_validation():
    from app.guidance.guidance_rendering.sections import _milp_certificate_lines
    from app.guidance.output_references import supporting_output_ref

    nodes = ["solve_first", "solve_second"]
    model = {"subproblems": [{"subproblem_id": "p", "execution_components": [
        {"kind": "indexed_linear", "solver_node_id": node} for node in nodes
    ]}]}
    registry = {"verified_results": [], "supporting_outputs": {"p": {}}}
    checks = {}
    for index, node in enumerate(nodes, start=1):
        ref = supporting_output_ref("p", node)
        value = {
            "x": [index], "solver": {"mip_gap": 0},
            "bound_certificate": {"primal_bound": index, "dual_bound": index},
            "compiled_model": {"objective": [1], "variable_labels": ["x"], "objective_sense": "maximize",
                               "integrality": [1], "lower_bounds": [0], "upper_bounds": [index], "matrix": [],
                               "constraint_lower": [], "constraint_upper": []},
        }
        registry["supporting_outputs"]["p"][node] = {"source_node": node, "value": value}
        registry["verified_results"].append({"subproblem_id": "p", "source_node": node, "support_ref": ref})
        checks[f"p.mixed_integer_linear_optimization.{node}.bound_and_gap"] = "passed"
    report = {"execution_verified": {"status": "passed"}, "evidence_supported": {"status": "passed"},
              "model_adequate": {"numerical_validation": {"status": "passed", "checks": checks}}}
    text = "\n".join(_milp_certificate_lines(model, registry, set(nodes), report))
    for i, node in enumerate(nodes, start=1):
        assert f"唯一最优解 (x) 为 ({i})。证据见 " in text
        assert text.count(supporting_output_ref("p", node)) == 2
    checks.pop("p.mixed_integer_linear_optimization.solve_second.bound_and_gap")
    checks["p.mixed_integer_linear_optimization.bound_and_gap"] = "passed"
    text = "\n".join(_milp_certificate_lines(model, registry, set(nodes), report))
    assert "solve_first" in text and "solve_second" not in text
