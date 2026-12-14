"""A five-item instance where the solver's default relative gap can hide a better solution."""
import asyncio
import json
from itertools import product

import pytest

from app.artifacts.evidence_profile import build_evidence_profile
from app.guidance import workflow
from app.guidance.model_validation.milp import milp_bounds
from app.services.source_ingest import ingest_question_source
from math_tool_fixtures import scripted_model_reply
from test_portfolio_harness_loop import _review
from test_scipy_milp_guidance import ScriptedIntegerExample, _proposal

ITEMS = list("abcde")
VALUES = [1000045, 48, 16, 21, 42]
WEIGHTS = [14, 24, 17, 13, 9]
DATA = {
    **dict(zip(("value_" + x for x in ITEMS), VALUES)),
    **dict(zip(("weight_" + x for x in ITEMS), WEIGHTS)),
    "capacity": 38,
}
QUESTION = (
    "背包问题。物品 a、b、c、d、e 每件可以取一次或者不取。\n"
    + "\n".join(f"{key} = {v}" for key, v in DATA.items())
    + "\n要求总重量不超过容量，求最大总价值以及一个最优选择。"
)


def _terms(prefix):
    return [
        {"coefficient": {"kind": "parameter", "parameter_id": prefix + "_" + x},
         "variable": {"variable_id": x}}
        for x in ITEMS
    ]


class KnapsackProvider(ScriptedIntegerExample):
    wrong_capacity = False

    async def chat(self, *, agent_name, history, **kwargs):
        ctx = json.loads(history[1]["content"])
        assert "validation_error" not in ctx, ctx.get("validation_error")
        if agent_name == "GuidanceDecomposerStructure":
            reply = {"subproblems": [{"id": "integer_optimum", "objective": "最大化背包总价值",
                                      "depends_on_subproblem_ids": []}]}
        elif agent_name == "GuidanceDecomposerFacts":
            facts = []
            for block in ctx["input_catalog"]["blocks"]:
                if " = " in block["text"]:
                    key, value = block["text"].split(" = ")
                    facts.append(dict(fact_id=key, semantic_key=key, value=int(value), unit="",
                                      statement=block["text"], source_refs=[block["source_ref"]],
                                      subproblem_ids=["integer_optimum"]))
            assert len(facts) == len(DATA)
            reply = {"locked_facts": facts, "uncertainties": []}
        elif agent_name == "GuidanceModeler":
            if not any(m["role"] == "tool" for m in history):
                reply = _proposal(ctx["locked_facts"])
                sub = reply["subproblems"][0]
                sub["objective"] = "最大化背包总价值"
                for model in sub["candidate_models"]:
                    model["applicability_boundary"] = "每件物品仅可选择一次。"
                reply["indexed_data"]["index_sets"][0]["values"] = ITEMS
            else:
                rhs = {"kind": "parameter", "parameter_id": "capacity"}
                if self.wrong_capacity:
                    rhs["multiplier"] = 37 / 38
                reply = {
                    "variables": [{"id": x, "domain": "binary"} for x in ITEMS],
                    "objective": {"sense": "maximize", "terms": _terms("value")},
                    "constraints": [{"id": "budget", "relation": "less_equal",
                                     "terms": _terms("weight"), "rhs": rhs}],
                }
        elif agent_name == "GuidanceModelReviewer_integer_optimum":
            reply = _review(ctx["subproblem_model"])
            reply["subproblem_id"] = "integer_optimum"
            reply["mathematical_checks"][-2]["rationale"] = "目标为所选物品价值之和。"
            reply["mathematical_checks"][-1]["rationale"] = "二元变量表示选或不选，总重量不超过容量。"
        else:
            raise AssertionError(agent_name)
        return scripted_model_reply(reply, kwargs)


def run_case(root, monkeypatch, *, wrong_capacity=False):
    source = root / "inputs/question/question.txt"
    source.parent.mkdir(parents=True)
    source.write_text(QUESTION, encoding="utf-8")
    task = dict(task_id=root.name, task_type="guidance", workflow_mode="standard", work_dir=str(root))
    task.update(ingest_question_source(str(source), task))
    build_evidence_profile(root)
    monkeypatch.setattr(KnapsackProvider, "wrong_capacity", wrong_capacity)
    monkeypatch.setattr(workflow, "LLM", KnapsackProvider)

    async def run():
        return [event async for event in workflow.build_default_guidance_pipeline().run(root.name, task)]

    events = asyncio.run(run())
    results = json.loads((root / "result_registry.json").read_bytes())
    audit = json.loads((root / "guidance_audit_report.json").read_bytes())
    return events[-1]["data"]["status"], results["verified_results"], audit["publication_status"]


def reference(capacity):
    feasible = [
        (sum(p*x for p, x in zip(VALUES, bits)), bits)
        for bits in product([0, 1], repeat=len(ITEMS))
        if sum(w*x for w, x in zip(WEIGHTS, bits)) <= capacity
    ]
    return sorted(feasible)


def test_default_pipeline_delivers_exact_knapsack_optimum(tmp_path, monkeypatch):
    status, results, publication = run_case(tmp_path, monkeypatch)
    assert (status, publication) == ("completed", "verified")
    solution = results[0]["value"]
    feasible = reference(38)
    assert len(feasible) == 16 and feasible[-2][0] < feasible[-1][0]
    assert (solution["objective_value"], tuple(solution["decision_values"][x] for x in ITEMS)) == feasible[-1]
    report = (tmp_path / "guidance.md").read_text(encoding="utf-8")
    assert "| objective_value | 1000108.0 |" in report
    assert "枚举 32 个候选点，16 个可行点，最优解共 1 个" in report
    assert "唯一最优解 (a, b, c, d, e) 为 (1, 0, 0, 1, 1)" in report


def test_rejects_altered_capacity_even_when_optimum_matches(tmp_path, monkeypatch):
    assert reference(37)[-1] == reference(38)[-1] and len(reference(37)) == 15
    assert run_case(tmp_path, monkeypatch, wrong_capacity=True) == ("blocked", [], "blocked")


@pytest.mark.parametrize("upper", [1000117, 1000087])
def test_neither_old_nor_forged_zero_gap_proves_optimality(upper):
    value = 1000087
    solution = {
        "compiled_model": {
            "variable_labels": ITEMS, "objective_sense": "maximize", "objective": VALUES,
            "integrality": [1]*5, "lower_bounds": [0]*5, "upper_bounds": [1]*5,
            "matrix": [WEIGHTS], "constraint_lower": [None], "constraint_upper": [38],
        },
        "x": [1, 0, 0, 0, 1], "objective_value": value,
        "solver": {"success": True, "mip_gap": (upper-value)/value},
        "bound_certificate": {"primal_bound": value, "dual_bound": upper}, "baseline": {},
    }
    assert milp_bounds([solution]).status == "failed"


def test_forged_constraint_activity_cannot_reach_the_delivery_summary(tmp_path, monkeypatch):
    from app.guidance.operators import RegisteredOperator

    original = RegisteredOperator.invoke

    def altered(self, **kwargs):
        output = original(self, **kwargs)
        if self.definition.operator_id == "optimization.milp":
            output["solution"]["feasibility_certificate"]["constraint_activity"] = [0.0]
        return output

    monkeypatch.setattr(RegisteredOperator, "invoke", altered)
    assert run_case(tmp_path, monkeypatch) == ("blocked", [], "blocked")


def test_summary_preserves_large_integer_decisions_and_objectives():
    from app.services.guidance_delivery import _answer_lines

    value = {"compiled_model": {}, "decision_values": {"count": 1000001.0}, "objective_value": 1000001000001.0}
    assert next(_answer_lines(value)) == "count = 1000001，目标值 = 1000001000001"
