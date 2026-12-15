"""A confirmed model goes through the production evidence, review, solver and export stages."""
import asyncio
import json
from pathlib import Path
from shutil import copyfile

import pytest

from app.artifacts.workspace_archive import build_workspace_archive
from app.guidance import workflow
from app.guidance.model_sheet import suggest_draft, table_options
from app.guidance.offline_examples import INTEGER, LINE, WORKBOOK
from app.guidance.verification_stage import ResultVerificationStage
from app.services.source_ingest import ingest_pasted_question
from scripts.verify_workspace import verify_workspace
from test_model_sheet import question, SAMPLES


def input_task(root, name):
    (root / "data").mkdir(parents=True)
    text = {"integer": INTEGER, "line": LINE}.get(name) or question(name)
    if name == "line":
        copyfile(WORKBOOK, root / "data" / WORKBOOK.name)
    if name == "cars":
        copyfile(SAMPLES / name / "cars.csv", root / "data/cars.csv")
    task = dict(task_id=root.name, work_dir=str(root), task_type="guidance", status="pending",
                source_question=text, question=text, modeling_mode="guided")
    task.update(ingest_pasted_question(task))
    return task


def confirm(task, changes=None, *, resolutions=None):
    from app.guidance.confirmation import confirm_sheet, source_digest

    draft = suggest_draft(task["question"], table_options(Path(task["work_dir"])))
    task["model_confirmation"] = confirm_sheet(task, {**draft, **(changes or {})}, source_digest(task), resolutions)
    return task


def run(task, monkeypatch):
    monkeypatch.setattr(workflow, "LLM", lambda **kw: pytest.fail("confirmed calculation called a remote client"))
    monkeypatch.setattr(workflow.task_manager, "update_status", lambda *args: None)

    async def events():
        return [event async for event in workflow.run_guidance_workflow(task["task_id"], task)]

    return asyncio.run(events())[-1]["data"]


def receipt(root):
    package = build_workspace_archive(root.name, root, task_status="completed")
    try:
        check = verify_workspace(package)
        assert check["passed"], check
        return check
    finally:
        package.unlink()


@pytest.mark.parametrize("name,changes,expected", [
    ("integer", {}, "23"),
    ("integer", {"constraints": ["x + 7y <= 17.5", "x <= 2"]}, "22"),
    ("integer", {"sense": "minimize", "objective": "x + 3y", "constraints": ["x + y = 7", "y >= 2"]}, "11"),
    ("cp_sat", {}, "35"),
    ("line", {}, {"intercept": "33001/11000", "slope": "5501/11000"}),
    ("cars", {}, {"intercept": "-301042/17125", "slope": "26937/6850"}),
])
def test_confirmed_selection_is_the_exact_solved_and_recalculated_model(tmp_path, monkeypatch, name, changes, expected):
    root = tmp_path / "solve"
    task = input_task(root, name)
    initial_catalog = (root / "input_catalog.json").read_bytes()
    resolutions = []
    if changes.get("sense") == "minimize":
        from app.guidance.confirmation import source_digest
        from app.guidance.sheet_review import Exclude, compare_sheet

        # This scenario deliberately replaces both original constraints, not just a numeric bound.
        with pytest.raises(ValueError, match="2 条原文需要核对"):
            confirm(task, changes)
        draft = {**suggest_draft(task["question"], []), **changes}
        _, _, review = compare_sheet(task["question"], [], source_digest(task), draft)
        replaced = [c for c in review.items if c.status == "pending"]
        assert [c.expected for c in replaced] == ["x + 7y <= 17.5", "x <= 3.5"]
        resolutions = [Exclude(key=review.key, id=c.id, action="exclude", reason="改为固定总量与最低产量的成本方案")
                       for c in replaced]
    confirm(task, changes, resolutions=resolutions)
    assert not (root / "model_ir.json").exists()
    result = run(task, monkeypatch)
    assert result["status"] == "completed", result
    assert (root / "inputs/form/question.txt").read_text(encoding="utf-8") == task["question"]
    assert (root / "inputs/confirmed/original_catalog.json").read_bytes() == initial_catalog
    decision = json.loads((root / "inputs/confirmed/decision.json").read_bytes())
    assert decision == task["model_confirmation"]
    assert decision["edited"] is bool(changes)
    text = (root / "guidance.md").read_text(encoding="utf-8")
    assert "用户确认" in text and "原题" in text and "本地" in text
    assert "索引模型参数：。" not in text
    assert "独立模型审核通过" not in text
    check = receipt(root)
    assert check["confirmed_model"]["edited"] is bool(changes)
    assert check["confirmed_model"]["kind"] == decision["draft"]["kind"]
    proof, = check["calculations"]
    if isinstance(expected, str):
        assert proof["objective"] == expected
        assert proof["constraints"] and "约束 | 取值" in text
    else:
        assert proof["coefficients"] == expected
        assert proof["normal_equations"]["sum_x_residuals"] == "0"
    if expected == "22":
        assert proof["decisions"] == {"x": 2, "y": 2}
        assert "x <= 2" in text or "x ≤ 2" in text


def test_confirmed_swap_uses_selected_roles_even_when_source_has_a_different_assignment(tmp_path, monkeypatch):
    root = tmp_path / "swap"
    task = confirm(input_task(root, "cars"), {"x": "dist", "y": "speed"})
    result = run(task, monkeypatch)
    assert result["status"] == "completed", result
    check = receipt(root)
    assert check["confirmed_model"]["edited"]
    proof, = check["calculations"]
    from fractions import Fraction
    pairs = [list(map(int, row.split(","))) for row in (root / "data/cars.csv").read_text().splitlines()[1:]]
    slope = Fraction(sum((a-c)*(b-d) for a,b in pairs for c,d in pairs),
                     sum((b-d)**2 for _,b in pairs for _,d in pairs))
    assert Fraction(proof["coefficients"]["slope"]) == slope
    report = (root / "guidance.md").read_text(encoding="utf-8")
    assert "dist" in report and "speed" in report and "调整" in report


@pytest.mark.parametrize("name", ["inputs/form/question.txt", "data/cars.csv", "inputs/confirmed/decision.json",
                                  "inputs/confirmed/conditions.txt", "inputs/confirmed/original_catalog.json"])
def test_confirmation_and_all_sources_are_bound_to_the_execution(tmp_path, monkeypatch, name):
    task = confirm(input_task(tmp_path, "cars"))
    assert run(task, monkeypatch)["status"] == "completed"
    manifest = tmp_path / "execution_manifest.json"
    assert name in json.loads(manifest.read_bytes())["source_files_sha256"]
    path = tmp_path / name
    path.write_bytes(path.read_bytes() + b" ")
    assert ResultVerificationStage.assess(manifest, tmp_path).status == "blocked"


def test_replaced_data_invalidates_a_previously_reviewed_selection(tmp_path, monkeypatch):
    task = confirm(input_task(tmp_path, "cars"))
    (tmp_path / "data/cars.csv").write_text("speed,dist\n0,0\n2,2\n")
    result = run(task, monkeypatch)
    assert result["status"] == "failed"
    assert not (tmp_path / "execution_manifest.json").exists()


def test_changed_objective_cannot_be_approved_or_solved(tmp_path, monkeypatch):
    from app.guidance.math_workspace import MathWorkspace
    original = MathWorkspace.execute

    def change(self, name, arguments):
        result = original(self, name, arguments)
        if name == "submit_model" and self.result:
            self.result.subproblems[0].execution_components[0].model.objective.sense = "minimize"
        return result

    monkeypatch.setattr(MathWorkspace, "execute", change)
    task = confirm(input_task(tmp_path, "integer"))
    assert run(task, monkeypatch)["status"] in {"blocked", "failed"}
    assert not (tmp_path / "execution_manifest.json").exists()


@pytest.mark.parametrize("swap", ["source", "model"])
def test_confirmation_is_rechecked_against_original_and_effective_graph_after_changes(tmp_path, monkeypatch, swap):
    from app.guidance.confirmation import load_confirmation
    from app.guidance.confirmed_model import check_equivalence
    from app.guidance.model_ir import ModelIR

    task = confirm(input_task(tmp_path, "cars"))
    assert run(task, monkeypatch)["status"] == "completed"
    record, sheet = load_confirmation(tmp_path)
    model = ModelIR.model_validate_json((tmp_path / "model_ir.json").read_bytes())
    check_equivalence(record, sheet, model)
    if swap == "source":
        revised = record.model_dump()
        revised["draft"].update(x="dist", y="speed")
        revised["edited"] = True
        (tmp_path / "inputs/confirmed/decision.json").write_text(json.dumps(revised), encoding="utf-8")
        with pytest.raises(ValueError, match="确认模型"):
            load_confirmation(tmp_path)
    else:
        read, fit = model.subproblems[0].execution_components[0].operators
        read.parameters["rename"] = {"speed": "response", "dist": "predictor"}
        with pytest.raises(ValueError, match="列角色"):
            check_equivalence(record, sheet, model)


def test_removing_decision_cannot_turn_confirmation_into_automatic_run(tmp_path, monkeypatch):
    assert run(confirm(input_task(tmp_path, "integer")), monkeypatch)["status"] == "completed"
    (tmp_path / "inputs/confirmed/decision.json").unlink()
    assert ResultVerificationStage.assess(tmp_path / "execution_manifest.json", tmp_path).status == "blocked"


def test_scaled_integer_run_must_retain_a_verifiable_original_unit(tmp_path, monkeypatch):
    from app.guidance.model_validation.milp import check_milp_binding
    from app.guidance.model_ir import ModelIR
    from app.guidance.model_ir_compiler import ExecutionPlan

    task = confirm(input_task(tmp_path, "integer"), {"objective": "0.00000001x + 0.1y"})
    assert run(task, monkeypatch)["status"] == "completed"
    model = ModelIR.model_validate_json((tmp_path / "model_ir.json").read_bytes())
    plan = ExecutionPlan.model_validate_json((tmp_path / "execution_plan.json").read_bytes())
    node, = [n for n in plan.graph.nodes if n.operator_id == "optimization.milp"]
    solution = json.loads((tmp_path / "result_registry.json").read_bytes())["verified_results"][0]["value"]
    check_milp_binding(root=tmp_path, model=model, node=node, solution=solution)
    from scripts.verify_workspace import _integer_result
    _integer_result(tmp_path, model, node, solution)
    objective = solution["objective_value"]
    solution["objective_value"] = objective - 0.00000001
    with pytest.raises(ValueError, match="objective"):
        _integer_result(tmp_path, model, node, solution)
    solution["objective_value"] = objective
    assert solution["solver"].pop("objective_unit") == "1/100000000"
    for metadata in ({}, {"objective_unit": "1"}, {"objective_unit": "1/10000"}):
        solution["solver"].update(metadata)
        with pytest.raises(ValueError, match="objective unit"):
            check_milp_binding(root=tmp_path, model=model, node=node, solution=solution)
