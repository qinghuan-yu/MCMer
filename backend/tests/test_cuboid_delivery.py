"""从正式来源到登记、报告和工作区复算，不读取参考答案生成模型。"""
from copy import deepcopy
import json

import pytest

from app.guidance import workflow
from app.guidance.offline_examples import _proposal
from app.services.guidance_delivery import delivery_summary
from math_tool_fixtures import scripted_model_reply
from scripts.public_trials import CASES
from scripts.run_closeout import prepare_run
from test_cuboid_cutting import PARAMETERS
from test_public_case_delivery import deliver


OPERATOR = "optimization.cuboid_cut_sequence"


def test_audit_requires_exact_order_lists_and_charge_rows_in_the_final_answer_section(tmp_path):
    from app.artifacts.guidance_audit import build_guidance_audit_report
    from app.guidance.guidance_rendering.cuboid import cutting_rows
    from test_cuboid_cutting import solve

    result = {"id": "solution", "subproblem_id": "part", "value": solve(tmp_path), "status": "evidence_verified"}
    text = "## 最终答案与应填表格\n" + "\n".join(cutting_rows(result)) + "\n## 下一节\n"

    def issues(document):
        audit = build_guidance_audit_report(guidance_markdown=document, guidance_context={},
                                            result_registry={"verified_results": [result]})
        return {block["type"] for block in audit["blocks"]}

    assert not issues(text)
    assert "result_table_mismatch" in issues(text.replace("FLDBUR", "FLBRUD", 1))
    assert "result_table_mismatch" in issues(text.replace("437.5", "442.5", 1))
    assert "result_table_mismatch" in issues(text.replace("最终答案与应填表格", "其他段落"))
    assert "unregistered_numeric_claim" in issues(text + "利润 = 437.5 元")
    duplicate = next(line for line in text.splitlines() if "FLDBUR" in line)
    for extra in (duplicate, duplicate.replace("FLDBUR", "FLBRUD"), "| 假答案 | 374 |", "## 最终答案与应填表格"):
        assert "result_table_mismatch" in issues(text.replace("## 下一节", extra + "\n## 下一节"))
    result["value"] = {"kind": "cuboid_cut_sequence"}
    assert "result_table_mismatch" in issues(text)


class CutReplies:
    parameters = PARAMETERS
    reviews = []

    def __init__(self, **settings):
        self.__dict__.update(settings)

    async def chat(self, *, agent_name, history, **kwargs):
        ctx = json.loads(history[1]["content"])
        if ctx.get("validation_error"):
            raise ValueError(ctx["validation_error"])
        if agent_name == "GuidanceDecomposerStructure":
            reply = {"subproblems": [{"id": "example", "depends_on_subproblem_ids": [],
                     "objective": "求最少加工费用、切割方式总数、策略比较及各情景的全部最优切序"}]}
        elif agent_name == "GuidanceDecomposerFacts":
            reply = {"uncertainties": [], "locked_facts": [
                {"fact_id": f"item_{i}", "semantic_key": f"requirement_{i}", "value": row["text"], "unit": "",
                 "statement": row["text"], "source_refs": [row["source_ref"]], "subproblem_ids": ["example"]}
                for i, row in enumerate(ctx["input_catalog"]["blocks"]) if i]}
        elif agent_name == "GuidanceModeler":
            if any(m.get("role") == "tool" for m in history):
                raise ValueError(str(history[-2:])[:1800])
            sub, = _proposal(True, [])["architecture"]["subproblems"]
            sub.update(
                objective="最小化六面切割的总加工费用",
                variables=[{"id": "cuts", "role": "derived", "symbol": "C", "unit": "unspecified", "shape": []}],
                data=[{"id": "conditions", "source_ref": ctx["locked_facts"][0]["source_refs"][0],
                       "fields": {"geometry": "工件尺寸"}}],
                operators=[{"node_id": "schedule", "operator_id": OPERATOR, "inputs": {}, "outputs": ["cuts"],
                            "parameters": deepcopy(self.parameters),
                            "source_fact_ids": [f["fact_id"] for f in ctx["locked_facts"]]}],
                candidate_models=[{"id": name, "role": role, "selection_metric": "total_cost",
                      "operator_node_ids": ["schedule"], "applicability_boundary": "固定底面，不计切缝。"}
                      for name, role in (("greedy", "baseline"), ("dynamic", "recommended"))],
                validation={"model_families": ["cuboid_cutting"], "identifiability_checks": ["positive thickness"],
                            "evidence_checks": ["charges"], "robustness_checks": ["ties"]},
                final_answers=[{"id": "plan", "item": "全部方案、准则、最优费用及切序", "value_ref": "cuts",
                                "status": "evidence_verified", "evidence_ids": ["schedule"]}],
            )
            reply = {"model_id": "cutting", "subproblems": [sub]}
        elif agent_name == "GuidanceModelReviewer_example":
            self.reviews.append(ctx)
            reply = {"subproblem_id": "example", "status": "approved", "mathematical_checks": [
                     {"requirement_id": key, "status": "passed", "model_paths": ["/execution_components/0/operators/0"],
                      "rationale": "核对几何、换向费和全部实例。"} for key in ctx["mathematical_requirements"]]}
        else:
            raise AssertionError(agent_name)
        return scripted_model_reply(reply, kwargs)


def test_model_editor_catches_output_unit_conflict_before_spending_a_review():
    from app.guidance.contracts import ProblemSpec
    from app.guidance.math_workspace import MathWorkspace
    from app.guidance.operator_catalog import build_default_operator_registry

    fact = {"fact_id": "sample", "semantic_key": "sample", "value": 36, "unit": "对",
            "statement": "观测数为 36", "source_refs": ["inputs/question.txt#paragraph-1"],
            "subproblem_ids": ["example"]}
    spec = ProblemSpec(task_summary="回归", locked_facts=[fact], subproblems=[{
        "id": "example", "depends_on_subproblem_ids": [], "required_uncertainty_ids": [],
        "required_fact_ids": ["sample"]}])
    workspace = MathWorkspace(problem_spec=spec, subproblem_id="example", evidence_profile={"evidence": []},
                              registry=build_default_operator_registry())
    edit = _proposal(True, [])
    assert workspace.execute("edit_model", edit)["ok"]
    accepted = workspace.execute("inspect_model", {})
    edit["architecture"]["subproblems"][0]["variables"][0]["unit"] = "元"
    rejected = workspace.execute("edit_model", edit)
    assert not rejected["ok"] and "table" in rejected["error"] and "unspecified" in rejected["error"]
    assert workspace.execute("inspect_model", {}) == accepted
    assert not workspace.execute("submit_model", {})["ok"]


def test_registered_cuboid_plan_answers_each_part_and_recomputes_from_the_zip(tmp_path, monkeypatch):
    from scripts.check_public_case import check_publication
    root = tmp_path / "run"
    CutReplies.reviews.clear()
    (proof,), markdown, registry = deliver("cutting", root, monkeypatch, CutReplies)
    assert proof["order_count"] == 720 and proof["scenario_count"] == 4
    assert proof["ties"][-1]["e"] == "5/2"
    assert registry["verified_results"][0]["value"]["order_count"] == 720
    evidence = check_publication("cutting", registry, markdown)
    assert evidence["orders_at_breakpoint"] == ["FDBLUR", "FDLBUR", "FLDBUR"]
    for wrong in (markdown.replace("FDLBUR", "FLRDBU"), markdown.replace("542.5", "540.5"),
                  markdown.replace("交换", ""), markdown.replace("2.5 ≤ e", "2.6 ≤ e")):
        with pytest.raises(ValueError):
            check_publication("cutting", registry, wrong)
    assert len(CutReplies.reviews) == 1
    contract, = CutReplies.reviews[0]["operator_contracts"]
    assert contract["operator_id"] == OPERATOR and "scenarios" in contract["parameters_schema"]["properties"]
    for word in ("720", "动态规划", "贪心", "交换", "零换向费", "374", "437.5", "540.5", "542.5",
                 "442.5", "2.5", "445", "FDLBUR", "FDBLUR", "FLDBUR"):
        assert word in markdown, word
    assert "…（完整输出见登记记录）" not in markdown
    view = delivery_summary({"task_id": root.name, "work_dir": str(root), "status": "completed"})
    assert all(any(s in line for line in view["answers"]) for s in ("374", "437.5", "540.5", "2.5", "445"))


@pytest.mark.parametrize("change", ["stock", "costs", "missing_last"])
def test_review_cannot_authorize_wrong_cuboid_inputs(tmp_path, monkeypatch, change):
    import asyncio

    params = deepcopy(PARAMETERS)
    if change == "stock":
        params["stock"][0] = 11
    if change == "costs":
        params["scenarios"][-1]["e"] = [1, 15]
    if change == "missing_last":
        params["scenarios"].pop()
    root = tmp_path / "run"
    task = prepare_run(CASES / "cutting/case.json", root)
    monkeypatch.setattr(workflow, "LLM", type("Altered", (CutReplies,), {"parameters": params}))

    async def run():
        return [e async for e in workflow.build_default_guidance_pipeline().run(root.name, task)]
    stream = asyncio.run(run())
    assert stream[-1]["data"]["status"] == "blocked"
    assert json.loads((root / "model_review.json").read_bytes())["status"] == "approved"
    assert json.loads((root / "compilation_result.json").read_bytes())["status"] == "compiled"
    results = json.loads((root / "result_registry.json").read_bytes())
    assert not results["verified_results"]
    assert any("source" in row["reason"] for row in results["blocked_results"])
