"""路径 C。仅替代模型回复，通过任务接口补全资源上限并重新建模。"""
import json
from pathlib import Path

from app.guidance import workflow
from math_tool_fixtures import scripted_model_reply
from test_guidance_text_entry import client, run_task
from test_portfolio_harness_loop import _review
from test_scipy_milp_guidance import ScriptedIntegerExample, _proposal


REQUESTS = {
    "alpha": "甲问：求甲车间的最大产量。",
    "beta": "乙问：求乙车间的最大产量。",
    "gamma": "丙问：按乙问的最大产量和每件收益 unit_gain，求乙车间的总收益。",
}
SCOPES = {"capacity_a": ["alpha"], "capacity_b": ["beta", "gamma"], "unit_gain": ["gamma"]}
QUESTION = (
    "两车间产量均为非负整数，各自不得超过产能上限 capacity_a 和 capacity_b。\n"
    "capacity_a = 3\nunit_gain = 2\n" + "\n".join(REQUESTS.values())
)
MISSING = "乙车间产能上限 capacity_b"


def _model(context, editing):
    sid = context["target_subproblem_id"]
    facts = context["locked_facts"]
    if sid == "beta" and not facts:
        return {"model_id": sid, "subproblems": [{
            "subproblem_id": sid, "objective": REQUESTS[sid], "execution_status": "blocked",
            "blocking_reason": "未提供乙车间产能上限。", "missing_inputs": [MISSING],
            "recovery_action": "请补充 capacity_b 后重新建模。", "expected_outputs": ["乙车间最大产量"],
        }]}
    if sid == "gamma":
        assert context["dependency_models"]["beta"]["execution_status"] == "solvable"
    if not editing:
        draft = _proposal(facts)
        draft["model_id"] = sid
        sub = draft["subproblems"][0]
        sub.update(subproblem_id=sid, objective=REQUESTS[sid])
        sub["final_answers"][0].update(id=sid + "_answer", item=REQUESTS[sid])
        for candidate in sub["candidate_models"]:
            candidate["applicability_boundary"] = "车间产量为非负整数。"
        draft["indexed_data"]["index_sets"] = []
        return draft

    limit = "capacity_a" if sid == "alpha" else "capacity_b"
    one = {"kind": "constant", "value": 1}
    gain = {"kind": "parameter", "parameter_id": "unit_gain"} if sid == "gamma" else one
    variable = {"variable_id": "quantity"}
    return {
        "variables": [{"id": "quantity", "domain": "integer", "lower_bound": 0}],
        "objective": {"sense": "maximize", "terms": [{"variable": variable, "coefficient": gain}]},
        "constraints": [{"id": "capacity", "relation": "less_equal",
                         "terms": [{"variable": variable, "coefficient": one}],
                         "rhs": {"kind": "parameter", "parameter_id": limit}}],
    }


class ThreeQuestions(ScriptedIntegerExample):
    async def chat(self, *, agent_name, history, **kwargs):
        context = json.loads(history[1]["content"])
        assert "validation_error" not in context, context.get("validation_error")
        if agent_name == "GuidanceDecomposerStructure":
            reply = {"subproblems": [
                {"id": sid, "request_quote": quote, "objective": quote,
                 "depends_on_subproblem_ids": ["beta"] if sid == "gamma" else []}
                for sid, quote in REQUESTS.items()
            ]}
        elif agent_name == "GuidanceDecomposerFacts":
            facts = []
            for block in context["input_catalog"]["blocks"]:
                key, _, value = block["text"].partition(" = ")
                if key in SCOPES:
                    facts.append(dict(fact_id=key, semantic_key=key, value=int(value), unit="",
                                      statement=block["text"], source_refs=[block["source_ref"]],
                                      subproblem_ids=SCOPES[key]))
            reply = {"locked_facts": facts, "uncertainties": []}
        elif agent_name.startswith("GuidanceModeler_"):
            reply = _model(context, any(m["role"] == "tool" for m in history))
        elif agent_name.startswith("GuidanceModelReviewer_"):
            reply = _review(context["subproblem_model"])
            reply["subproblem_id"] = context["target_subproblem_id"]
            reply["mathematical_checks"][-2]["rationale"] = "单位收益为正，最大产量对应最大收益。"
            reply["mathematical_checks"][-1]["rationale"] = "产量为非负整数且不能超过本车间的产能。"
        else:
            raise AssertionError(agent_name)
        return scripted_model_reply(reply, kwargs)


def test_partial_then_remodel_recovers_dependent_questions(client, monkeypatch):
    monkeypatch.setattr(workflow, "LLM", ThreeQuestions)
    task = client.post("/api/tasks", json={"task_type": "guidance", "question": QUESTION}).json()
    url = f"/api/tasks/{task['task_id']}"
    root = Path(task["work_dir"])
    event = run_task(client, task["task_id"])
    assert event["data"]["status"] == "partial", event
    registry = json.loads((root / "result_registry.json").read_bytes())
    first, = registry["verified_results"]
    assert (first["subproblem_id"], first["value"]["objective_value"]) == ("alpha", 3)
    blocked = {r["subproblem_id"]: r for r in registry["blocked_results"]}
    assert set(blocked) == {"beta", "gamma"}
    assert MISSING in blocked["beta"]["missing_inputs"]
    assert "beta" in blocked["gamma"]["reason"]
    audit = json.loads((root / "guidance_audit_report.json").read_bytes())
    assert (audit["status"], audit["publication_status"]) == ("PASS", "partial")
    before = client.get(url + "/delivery").json()
    assert "alpha · quantity = 3，目标值 = 3" in before["answers"]
    assert all(line.startswith("alpha · ") for line in before["answers"])
    assert any(MISSING in line for line in before["missing"])
    assert any("gamma" in line and "依赖" in line and "beta" in line
               for line in before["missing"]), before["missing"]
    report = client.get(url + "/guidance.md")
    assert report.status_code == 200 and MISSING in report.text
    assert "result_registry.json#alpha_answer" in report.text
    assert all(f"result_registry.json#{sid}_answer" not in report.text for sid in ("beta", "gamma"))
    snapshot = {name: (root / name).read_bytes() for name in (
        "inputs/form/question.txt", "input_catalog.json", "result_registry.json", "guidance.md",
        "guidance_audit_report.json",
    )}

    replacement = QUESTION + "\ncapacity_b = 7"
    response = client.post(url + "/remodel", json={"question": replacement})
    assert response.status_code == 200, response.text
    child = response.json()
    assert child["task_id"] != task["task_id"]
    event = run_task(client, child["task_id"])
    assert event["data"]["status"] == "completed", event
    new = Path(child["work_dir"])
    assert (new / "inputs/form/question.txt").read_bytes() == replacement.encode("utf-8")
    registry = json.loads((new / "result_registry.json").read_bytes())
    assert not registry["blocked_results"]
    results = registry["verified_results"]
    assert {r["subproblem_id"]: r["value"]["objective_value"] for r in results} == {
        "alpha": 3, "beta": 7, "gamma": 14,
    }
    manifest = json.loads((new / "execution_manifest.json").read_bytes())
    assert not manifest["reused_node_ids"]
    assert len(manifest["executed_node_ids"]) == 3
    assert set(manifest["executed_node_ids"]) == {r["source_node"] for r in results}
    assert json.loads((new / "guidance_audit_report.json").read_bytes())["publication_status"] == "verified"
    child_url = f"/api/tasks/{child['task_id']}"
    after = client.get(child_url + "/delivery").json()
    assert after["parent_task_id"] == task["task_id"] and not after["missing"]
    assert {line.split(" · ")[0] for line in after["answers"]} == set(REQUESTS)
    report = client.get(child_url + "/guidance.md")
    assert report.status_code == 200
    for sid, value in (("alpha", 3), ("beta", 7), ("gamma", 14)):
        assert f"| {sid} | objective_value | {value}.0 |" in report.text
    assert client.get(url + "/delivery").json() == before
    assert all((root / name).read_bytes() == data for name, data in snapshot.items())
