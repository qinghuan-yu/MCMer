"""Only public structured actions are replayed. Repaired cars edits and review are scripted."""
import asyncio
from copy import deepcopy
import json

import pytest

from app.artifacts.workspace_archive import build_workspace_archive
from app.guidance import workflow
from app.guidance.contracts import ProblemSpec
from app.guidance.math_workspace import MathWorkspace
from app.guidance.operator_catalog import build_default_operator_registry
from scripts.check_public_case import verify_public_archive
from scripts.public_trials import SAMPLES, SAMPLE_SHA
from scripts.run_closeout import prepare_run, sha
from test_public_case_replay import recorded_replies

ACTION_DIGEST = {
    "cars": "1d5f69ef4d6a778d85ee3c6993521599e4dcbfe441bed69e849785d4aacf54fa",
    "cp_sat": "553f5f1f7bbe8a7a9d6008088cfee0f2c42397c68c3d25fe2802a29d72e6ce5c",
}


def load_actions(name):
    case = SAMPLES / name
    receipt = json.loads((case / "live_receipt.json").read_bytes())
    assert sha(case / "case.json") == SAMPLE_SHA[name] == receipt["case_sha256"]
    assert sha(case / "actions.json") == ACTION_DIGEST[name]
    turns = json.loads((case / "actions.json").read_bytes())
    for turn, call in zip(turns, receipt["calls"], strict=True):
        assert turn["agent"] == call["agent"]
        assert set(turn) == {"agent", "actions" if turn["agent"] == "GuidanceModeler" else "submission"}
    return turns, receipt


def run_offline(name, root, monkeypatch, actions):
    task = prepare_run(SAMPLES / name / "case.json", root)
    turns = iter(actions)
    agents = []

    class Replay(recorded_replies(turns)):
        async def chat(self, *, agent_name, **kwargs):
            if len(agents) == len(actions):
                raise RuntimeError("total token budget cannot reserve this request")
            agents.append(agent_name)
            return await super().chat(agent_name=agent_name, **kwargs)

    monkeypatch.setattr(workflow, "LLM", Replay)

    async def events():
        return [e async for e in workflow.build_default_guidance_pipeline().run(root.name, task)]

    stream = asyncio.run(events())
    assert agents == [a["agent"] for a in actions]
    return stream[-1]["data"]["status"]


def independent_check(name, root):
    package = build_workspace_archive(root.name, root, task_status="completed")
    try:
        check = verify_public_archive(name, package, expected_sha256=sha(package))
    finally:
        package.unlink()
    assert check["passed"] and check["external_digest_checked"], check.get("reason", check)
    return check


def test_replay_integer_including_original_review(tmp_path, monkeypatch):
    turns, live = load_actions("cp_sat")
    root = tmp_path / "run-01"
    assert live["publication"] == "verified"
    assert run_offline("cp_sat", root, monkeypatch, turns) == "completed"
    for file in ("input_catalog.json", "problem_spec.json", "model_ir.json",
                 "model_review.json", "approved_model_ir.json"):
        assert sha(root / file) == live["digests"][file], file
    check = independent_check("cp_sat", root)
    assert check["independent"] == {"candidates": 3536, "feasible": 307, "optimum": 35,
                                    "optimal_points": [[7, 3, 5]], "slacks": [0, 4, 26]}


def test_cars_replay_still_blocks_all_three_invalid_edits(tmp_path, monkeypatch):
    turns, live = load_actions("cars")
    root = tmp_path / "run-01"
    assert live["publication"] == "blocked"
    assert run_offline("cars", root, monkeypatch, turns) == "blocked"
    assert not (root / "execution_manifest.json").exists()
    assert not json.loads((root / "result_registry.json").read_bytes())["verified_results"]
    assert sha(root / "problem_spec.json") == live["digests"]["problem_spec.json"]
    workspace = MathWorkspace(
        problem_spec=ProblemSpec.model_validate_json((root / "problem_spec.json").read_bytes()),
        subproblem_id="sp1", evidence_profile=json.loads((root / "evidence_profile.json").read_bytes()),
        registry=build_default_operator_registry(),
    )
    replies = []
    for turn, error in zip(turns[-3:], ("source_fact_ids", "selection_metric", "speed_vector"), strict=True):
        action, = turn["actions"]
        reply = workspace.execute(*action)
        assert not reply["ok"] and error in reply["error"]
        replies.append(reply)
        assert not workspace.execute("submit_model", {})["ok"]
        assert workspace.execute("inspect_model", {})["draft"]["architecture"] is None

    # The first edit already contains all four problems. Do not require the
    # operator graph to be parsed successfully before suggesting corrections.
    first = replies[0]
    assert "selection_metric" in first["error"] and "100" in first["error"]
    for reply in replies:
        assert reply["output_shapes"] == {"speed_vector": ["n"], "dist_vector": ["n"]}
        assert set(reply["file_input_errors"]) == {"node_inspect_source.source", "node_read_csv.source"}
        assert reply["registered_files"] == ["data/cars.csv"]
        assert "operators" in reply["graph_contract"] and "source_fact_ids" in reply["graph_contract"]
        assert "reasoning" not in json.dumps(reply)
        assert len(json.dumps(reply, ensure_ascii=False)) < 2100

    _, corrected = corrected_edit()
    shape_only = deepcopy(turns[-1]["actions"][0][1])
    shape_only["architecture"]["subproblems"][0]["variables"] = corrected["architecture"]["subproblems"][0]["variables"]
    for label in ("upload.file.1", "cars.csv", "data/missing.csv"):
        for op in shape_only["architecture"]["subproblems"][0]["operators"][:2]:
            op["inputs"]["source"] = label
        reply = workspace.execute("edit_model", shape_only)
        assert not reply["ok"] and "data/cars.csv" in reply["error"]
        assert not workspace.execute("submit_model", {})["ok"]
    assert workspace.execute("edit_model", corrected)["ok"]
    assert workspace.execute("submit_model", {})["ok"]


def test_graph_contract_is_discoverable_without_full_or_indexed_schema():
    from app.guidance.modeling_context import MODEL_IR_ARCHITECTURE_CONTRACT
    from test_math_workspace import make_workspace

    workspace, _, _ = make_workspace()
    tool = {t["function"]["name"]: t["function"] for t in workspace.tools()}
    properties = tool["edit_model"]["parameters"]["properties"]
    hint = properties["architecture"]["description"]
    for key in ('shape', 'source_fact_ids', 'selection_metric', '100', 'source_ref'):
        assert key in hint and key in MODEL_IR_ARCHITECTURE_CONTRACT
    report = workspace.execute("inspect_model", {"schema": "graph_variables"})
    assert report["ok"]
    graph = json.dumps(report["schema"])
    assert "shape" in graph and "source_fact_ids" not in graph and "domain" not in graph
    candidates = workspace.execute("inspect_model", {"schema": "candidate_models"})
    assert candidates["ok"] and "selection_metric" in str(candidates["schema"])
    full = json.dumps(workspace.execute("inspect_model", {"schema": "architecture"})["schema"])
    assert len(graph) + len(json.dumps(candidates["schema"])) < len(full) / 2


def test_compiler_declines_a_file_identifier_even_after_shape_repair():
    from app.guidance.model_ir_compiler import ModelIRCompiler
    from app.guidance.model_ir_drafts import ModelIRGenerationDraft

    _, edit = corrected_edit()
    part, = edit["architecture"]["subproblems"]
    part["operators"][0]["inputs"]["source"] = "upload.file.1"
    model = ModelIRGenerationDraft.model_validate(edit["architecture"]).promote()
    profile = {"evidence": [{"kind": "uploaded_csv", "source_file": "data/cars.csv",
                             "source_ref": "data/cars.csv", "evidence_id": "upload.file.1"}]}
    result = ModelIRCompiler(registry=build_default_operator_registry()).compile(model, evidence_profile=profile)
    assert result.status == "blocked"
    assert any(d.code == "unregistered_file_input" and d.node_id == "node_inspect_source"
               and "data/cars.csv" in d.message for d in result.diagnostics)


def corrected_edit():
    turns, _ = load_actions("cars")
    edit = deepcopy(turns[-1]["actions"][0][1])
    part, = edit["architecture"]["subproblems"]
    for variable in part["variables"][3:5]:
        variable["shape"] = ["n"]
    for node in part["operators"][:2]:
        node["inputs"]["source"] = part["data"][0]["source_ref"]
    return turns[:7], edit


def scripted_review(edit):
    plan, = edit["architecture"]["subproblems"]
    nodes = plan["operators"]
    paths = {}
    for i, node in enumerate(nodes):
        for fact in node["source_fact_ids"]:
            paths.setdefault(fact, []).append(f"/execution_components/0/operators/{i}")
    paths.update({"$objective": ["/execution_components/0/operators/5"],
                  "$formulation": ["/execution_components/0/operators"]})
    return {"agent": "GuidanceModelReviewer_sp1", "submission": {
        "subproblem_id": "sp1", "status": "approved",
        "assumption_checks": [{
            "assumption_id": "assump_rounding_convention", "status": "accepted",
            "rationale": "离线脚本模拟审核。按原题下限显示截距和斜率。",
            "alternative_scenario_coverage": "比较不同的小数位数，仅改变显示。",
            "sensitivity_check_coverage": "从原观测复算全精度值后再核对显示精度。",
        }],
        "mathematical_checks": [
            {"requirement_id": key, "status": "passed", "model_paths": refs,
             "rationale": "离线脚本模拟审核。实际核验仍须检查原表、列方向、原始单位、观测范围与带截距拟合。"}
            for key, refs in paths.items()
        ],
    }}


def corrected_cars(root, monkeypatch, *, scalars_only=False):
    turns, edit = corrected_edit()
    if scalars_only:
        edit["architecture"]["subproblems"][0]["final_answers"].pop()
    turns.extend([{"agent": "GuidanceModeler", "actions": [("edit_model", edit), ("submit_model", {})]},
                  scripted_review(edit)])
    return run_offline("cars", root, monkeypatch, turns)


@pytest.mark.parametrize("scalars_only", [False, True])
def test_script_corrected_cars_recalculates_every_extracted_coefficient(tmp_path, monkeypatch, scalars_only):
    root = tmp_path / "run-01"
    assert corrected_cars(root, monkeypatch, scalars_only=scalars_only) == "completed"
    check = independent_check("cars", root)
    fit, = check["calculations"]
    assert fit["observations"] == check["independent"]["pairs"] == 50
    assert fit["coefficients"] == check["independent"]["exact"] == {
        "intercept": "-301042/17125", "slope": "26937/6850",
    }
    assert check["independent"]["sse"] == "194429048/17125"
    normal = fit["normal_equations"]
    assert normal["sum_residuals"] == normal["sum_x_residuals"] == "0"
    assert normal["sse"] == check["independent"]["sse"]
    assert normal["determinant"] == "68500"
    registry = json.loads((root / "result_registry.json").read_bytes())
    rows = registry["verified_results"]
    assert len(rows) == (2 if scalars_only else 3)
    for row, key in zip(rows[:2], ("intercept", "slope"), strict=True):
        assert row["source_node"].startswith("node_extract_b")
        assert row["value_ref"] == "ols_fit.named_coefficients." + key
        assert row["support_ref"] == "result_registry.json#/supporting_outputs/sp1/ols_fit"
        assert row["value"] == check["independent"]["published"][key]


def test_extraction_must_not_publish_a_changed_number(tmp_path, monkeypatch):
    from app.guidance.operators import RegisteredOperator

    original = RegisteredOperator.invoke

    def changed_scalar(self, **kwargs):
        output = original(self, **kwargs)
        if self.definition.operator_id == "artifact.extract_scalar":
            output["value"] += 100
        return output

    monkeypatch.setattr(RegisteredOperator, "invoke", changed_scalar)
    root = tmp_path / "run-01"
    assert corrected_cars(root, monkeypatch) != "completed"
    registry = json.loads((root / "result_registry.json").read_bytes())
    assert not any(row["source_node"].startswith("node_extract_b") for row in registry["verified_results"])
    assert "coefficient" in str(registry["blocked_results"])


def test_rehashed_scalar_and_misbound_coefficient_are_rejected(tmp_path, monkeypatch):
    from app.guidance.recovery import file_snapshots
    from app.guidance.verification_stage import ResultVerificationStage

    root = tmp_path / "run-01"
    assert corrected_cars(root, monkeypatch) == "completed"
    path = root / "result_registry.json"
    manifest_path = root / "execution_manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    original = json.loads(path.read_bytes())
    for fields in (
        {"value": -3.0},
        {"value_ref": "ols_fit.named_coefficients.slope"},
        {"source_node": "node_extract_b1"},
        {"support_ref": "result_registry.json#/supporting_outputs/sp1/loo_diagnostic"},
        None,
    ):
        registry = deepcopy(original)
        row = registry["verified_results"][0]
        if fields is None:
            row.pop("support_ref", None)
            row.pop("value_ref", None)
        else:
            row.update(fields)
        path.write_text(json.dumps(registry), encoding="utf-8")
        manifest["output_files_sha256"].update(file_snapshots(root, [path.name]))
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        report = ResultVerificationStage.assess(manifest_path, root)
        assert report.evidence_supported.status == "failed", fields
        assert "fa_b0_estimate" in str(report.evidence_supported.reasons)


def test_execution_and_registry_cannot_together_redirect_an_approved_field(tmp_path, monkeypatch):
    """Re-hashing a consistently redirected pair must not turn a slope into an intercept."""
    import hashlib
    from app.guidance.model_ir_compiler import ExecutionPlan
    from app.guidance.recovery import file_snapshots
    from app.guidance.verification_stage import ResultVerificationStage

    root = tmp_path / "run-01"
    assert corrected_cars(root, monkeypatch) == "completed"
    plan_path, path = root / "execution_plan.json", root / "result_registry.json"
    manifest_path = root / "execution_manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    plan = ExecutionPlan.model_validate_json(plan_path.read_bytes())
    scalar = next(n for n in plan.graph.nodes if n.node_id == "node_extract_b0")
    scalar.parameters["path"] = "named_coefficients.slope"
    plan_path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
    registry = json.loads(path.read_bytes())
    b0, b1, _ = registry["verified_results"]
    b0.update(value=b1["value"], value_ref=b1["value_ref"])
    path.write_text(json.dumps(registry), encoding="utf-8")
    manifest["output_files_sha256"].update(file_snapshots(root, [path.name, plan_path.name]))
    manifest["execution_plan_sha256"] = hashlib.sha256(plan.model_dump_json().encode()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    report = ResultVerificationStage.assess(manifest_path, root)
    assert report.status != "verified"
    assert report.execution_verified.status == "failed"
    assert "approved model" in str(report.execution_verified.reasons)


def test_archived_operator_schemas_are_valid_for_recompilation_only():
    from app.guidance.operator_catalog import compilation_registry

    archived = "3156ec5315a6813510ae8072760aae9c85847d447cff3812e97d818dc74e21e3"
    current = build_default_operator_registry()
    for digest, version in [(archived, "2.1.0"), (current.contract_sha256(), "2.2.0")]:
        snapshot = compilation_registry(digest)
        assert snapshot.contract_sha256() == digest
        assert snapshot.get("regression.basis_least_squares").version == version
        assert all(snapshot.runtime(item.operator_id).executor is None for item in snapshot.definitions())
    with pytest.raises(ValueError, match="operator contract"):
        compilation_registry("0" * 64)
    assert current.get("regression.basis_least_squares").version == "2.2.0"


@pytest.mark.parametrize("change", ["after_upload", "undeclared"])
def test_no_fitting_from_a_replacement_or_undeclared_input(tmp_path, monkeypatch, change):
    from app.guidance.model_ir_compiler import ExecutionPlan
    from app.guidance.model_review_contracts import ApprovedModelIR
    from app.guidance.operator_execution import OperatorGraphExecutor

    root = tmp_path / "run-01"
    assert corrected_cars(root, monkeypatch) == "completed"
    plan = ExecutionPlan.model_validate_json((root / "execution_plan.json").read_bytes())
    model = ApprovedModelIR.model_validate_json((root / "approved_model_ir.json").read_bytes()).approved_model_ir
    source = root / "data/cars.csv"
    if change == "after_upload":
        source.write_bytes(source.read_bytes().replace(b"4,2\n", b"4,3\n", 1))
    else:
        other = root / "data/other.csv"
        other.write_bytes(source.read_bytes())
        for node in plan.graph.nodes:
            if "source" in node.inputs:
                node.inputs["source"] = "data/other.csv"
    manifest = OperatorGraphExecutor(registry=build_default_operator_registry()).execute(
        execution_plan=plan, model_ir=model, work_dir=root,
    )
    assert "node_read_csv" not in manifest.executed_node_ids
    assert "node_ols_fit" not in manifest.executed_node_ids
    assert "uploaded" in manifest.failure.message
    assert not json.loads((root / "result_registry.json").read_bytes())["verified_results"]


def test_upload_snapshot_cannot_be_dropped_from_a_reviewed_run(tmp_path, monkeypatch):
    from app.guidance.verification_stage import ResultVerificationStage

    root = tmp_path / "run-01"
    assert corrected_cars(root, monkeypatch) == "completed"
    manifest_path = root / "execution_manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    assert manifest["input_files_sha256"].pop("data/cars.csv")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    report = ResultVerificationStage.assess(manifest_path, root)
    assert report.execution_verified.status == "failed"
    assert "data/cars.csv" in str(report.execution_verified.reasons)
