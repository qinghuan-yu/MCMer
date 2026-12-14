"""回放真实提交的结构和工具动作。只用于离线回归，不产生新的真实成绩。"""
import asyncio
from copy import deepcopy
import json

from math_tool_fixtures import scripted_model_reply, tool_reply
from scripts.check_public_case import check_publication
from scripts.public_trials import CASES, FROZEN
from scripts.run_closeout import prepare_run, sha
from test_public_case_delivery import deliver


def recorded_replies(turns):
    class Recorded:
        def __init__(self, **settings):
            self.__dict__.update(settings)

        async def chat(self, *, agent_name, **kwargs):
            turn = next(turns)
            assert turn["agent"] == agent_name
            if "actions" in turn:
                assert kwargs["tools"]
                return tool_reply(*turn["actions"])
            assert not kwargs.get("tools")
            return scripted_model_reply(turn["submission"], kwargs)
    return Recorded


def replay(name, root, monkeypatch):
    case = CASES / name
    receipt = json.loads((case / "live_receipt.json").read_bytes())
    assert sha(case / "case.json") == FROZEN[name] == receipt["case_sha256"]
    assert sha(case / "actions.json") == receipt["actions_sha256"]
    turns = iter(json.loads((case / "actions.json").read_bytes()))
    proofs, report, registry = deliver(name, root, monkeypatch, recorded_replies(turns))
    assert next(turns, None) is None
    for filename in ("input_catalog.json", "problem_spec.json", "model_ir.json", "model_review.json", "approved_model_ir.json"):
        assert sha(root / filename) == receipt["digests"][filename], filename
    return proofs, check_publication(name, registry, report), receipt


def test_pails_real_submissions_recover_the_correct_approved_solution(tmp_path, monkeypatch):
    (proof,), check, live = replay("pails", tmp_path / "run-01", monkeypatch)
    assert live["summary"]["status"] == live["publication"] == "blocked"
    assert live["audit_blocks"][0]["numbers"] == ["1000"]
    assert proof["objective"] == "861" and check["optimum"] == 861
    assert proof["decisions"] == {"a": 3, "b": 1}


def test_norris_real_submissions_require_all_rows_and_both_projected_fields(tmp_path, monkeypatch):
    (proof,), check, live = replay("norris", tmp_path / "run-01", monkeypatch)
    assert live["summary"]["status"] == live["publication"] == "blocked"
    assert live["audit_blocks"][0]["numbers"] == ["0", "0.2"]
    assert proof["observations"] == check["pairs"] == 36
    assert proof["coefficients"] == check["exact"] == {
        "intercept": "-5002755103/19070968600", "slope": "1911133837/1907096860",
    }


def test_cutting_stops_before_submission_and_explains_both_edit_conflicts(tmp_path, monkeypatch):
    from app.guidance import workflow
    from app.guidance.contracts import ProblemSpec
    from app.guidance.math_workspace import MathWorkspace
    from app.guidance.operator_catalog import build_default_operator_registry

    case = CASES / "cutting"
    live = json.loads((case / "live_receipt.json").read_bytes())
    assert live["summary"]["known_tokens"] == 142086
    assert live["summary"]["status"] == live["publication"] == "blocked"
    assert live["case_sha256"] == sha(case / "case.json") == FROZEN["cutting"]
    assert live["actions_sha256"] == sha(case / "actions.json")
    actions = json.loads((case / "actions.json").read_bytes())
    turns = iter(actions)
    root = tmp_path / "run-01"
    task = prepare_run(case / "case.json", root)

    class NoFurtherCalls(recorded_replies(turns)):
        async def chat(self, **kwargs):
            if len(log) == len(actions):
                raise RuntimeError("total token budget cannot reserve this request")
            log.append(kwargs["agent_name"])
            if kwargs["agent_name"] == "GuidanceModeler":
                prompts.append(kwargs["history"][0]["content"])
            return await super().chat(**kwargs)

    log = []
    prompts = []
    monkeypatch.setattr(workflow, "LLM", NoFurtherCalls)

    async def events():
        return [e async for e in workflow.build_default_guidance_pipeline().run(root.name, task)]

    stream = asyncio.run(events())
    assert stream[-1]["data"]["status"] == "blocked"
    assert log == [a["agent"] for a in actions]
    assert not json.loads((root / "result_registry.json").read_bytes())["verified_results"]
    assert not (root / "execution_manifest.json").exists()
    assert "## 最终答案与应填表格" not in (root / "guidance.md").read_text(encoding="utf-8")
    assert sha(root / "problem_spec.json") == live["digests"]["problem_spec.json"]
    spec = ProblemSpec.model_validate_json((root / "problem_spec.json").read_bytes())
    assert not spec.uncertainties
    workspace = MathWorkspace(problem_spec=spec, subproblem_id="problem1", evidence_profile={"evidence": []},
                              registry=build_default_operator_registry())
    parameters, edit = (deepcopy(turn["actions"][0][1]) for turn in actions[-2:])
    assert workspace.execute("edit_model", parameters)["ok"]
    original = workspace.execute("inspect_model", {})
    rejection = workspace.execute("edit_model", edit)
    assert not rejection["ok"] and "problem_ambiguity" in rejection["error"]
    assert rejection["allowed_uncertainty_refs"] == []
    assert rejection["incompatible_indexed_fields"] == {"parameters": [p["id"] for p in parameters["parameters"]]}
    assert workspace.execute("inspect_model", {}) == original
    assert not workspace.execute("submit_model", {})["ok"]
    # Explicit offline correction only. Never mutate the recorded turns or supply an approval.
    edit["remove"] = [{"section": "parameters", "id": p["id"]} for p in parameters["parameters"]]
    assumptions = edit["architecture"]["subproblems"][0]["assumptions"]
    assumptions[2]["source_refs"] = ["problem_spec.json#uncertainties/U001"]
    stale = workspace.execute("edit_model", edit)
    assert not stale["ok"] and stale["allowed_uncertainty_refs"] == []
    assert workspace.execute("inspect_model", {}) == original
    assumptions.pop(2)
    assert workspace.execute("edit_model", edit)["ok"]
    assert workspace.execute("submit_model", {})["ok"]
    assert workspace.result.subproblems[0].execution_components[0].operators[0].parameters["stock"] == [10, 14.5, 19]
    assert live["actions_sha256"] == sha(case / "actions.json")
    assert "operator_graph" in prompts[0] and "problem_ambiguity" in prompts[0]
