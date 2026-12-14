"""Each published constraint must be traceable to the correct solution, side and row."""
from copy import deepcopy
import json

import pytest

from app.guidance import guidance_stage
from app.guidance.guidance_rendering.sections import _milp_certificate_lines
from app.guidance.model_validation.integer_proof import enumerate_optimum
from app.guidance.operator_runtimes.milp import solve_milp
from app.services.guidance_delivery import _answer_lines, _published_lines
from test_guidance_model_validators import _milp_evidence
from test_independent_replay import independent_check, load_actions, run_offline
from test_knapsack_delivery import run_case


def test_integer_replay_reports_each_constraint_once_with_its_own_slack(tmp_path, monkeypatch):
    turns, _ = load_actions("cp_sat")
    root = tmp_path / "run-01"
    assert run_offline("cp_sat", root, monkeypatch, turns) == "completed"
    reg = json.loads((root / "result_registry.json").read_bytes())
    assert reg["summary"]["report_format"] == "registered-v2"
    text = (root / "guidance.md").read_text(encoding="utf-8")
    card = list(_published_lines(reg))
    proof, = independent_check("cp_sat", root)["calculations"]
    expected = []
    for name, value, upper, slack in [("c1", "25", "25", "0"), ("c2", "41", "45", "4"), ("c3", "11", "37", "26")]:
        assert text.count(f"| {name} | {value} | — | {upper} | — | {slack} |") == 1
        assert f"sp1 · {name} 取值 {value}，上界 {upper}，上界余量 {slack}" in card
        expected.append({"label": name, "activity": value, "lower": None, "upper": upper,
                         "lower_slack": None, "upper_slack": slack})
    assert proof["constraints"] == expected


def test_decimal_row_activities_and_both_slacks_are_exact():
    from app.guidance.model_validation.integer_proof import integer_constraint_rows

    value = _milp_evidence()
    model = value["compiled_model"]
    model.update(matrix=[[0.1, -0.4], [0.2, 0.1], [-0.1, 0.5], [0.1, 0.1]],
                 constraint_labels=["eq", "band", "min", "free"],
                 constraint_lower=[0.3, 0.35, -0.4, None], constraint_upper=[0.3, 0.7, None, None])
    value["decision_values"] = dict(zip(model["variable_labels"], value["x"]))
    value["feasibility_certificate"]["constraint_activity"] = [0.1*3, 0.2*3, -0.1*3, 0.1*3]
    rows = integer_constraint_rows(model, value["x"])
    assert [tuple(r[key] for key in ("label", "activity", "lower_slack", "upper_slack")) for r in rows] == [
        ("eq", "0.3", "0", "0"), ("band", "0.6", "0.25", "0.1"),
        ("min", "-0.3", "0.1", None), ("free", "0.3", None, None)]
    card = list(_answer_lines(value))
    assert "eq 取值 0.3，等式右端 0.3，差值 0" in card
    assert "band 取值 0.6，下界 0.35，下界余量 0.25，上界 0.7，上界余量 0.1" in card
    assert "min 取值 -0.3，下界 -0.4，下界余量 0.1" in card
    assert "free 取值 0.3，无上下界" in card
    for bad in ([4, 0], [3.1, 0], [3], [3, True]):
        with pytest.raises(ValueError):
            integer_constraint_rows(model, bad)


@pytest.mark.parametrize(("upper", "optimum", "slack", "count"), [(20, 19, "8", 48), (12, 19, "0", 48), (11, 18, "0", 47)])
def test_an_inactive_constraint_is_valid_when_the_optimum_matches_the_box(tmp_path, upper, optimum, slack, count):
    from app.guidance.model_validation.integer_proof import integer_constraint_rows

    model = _milp_evidence()["compiled_model"]
    model.update(objective=[2, 1], objective_sense="maximize", upper_bounds=[7, 5],
                 constraint_lower=[None], constraint_upper=[upper])
    value = solve_milp(inputs={}, parameters={"compiled_model": model}, random_seed=None, work_dir=tmp_path)["solution"]
    proof = enumerate_optimum(model, candidate=value["x"])
    assert proof.objective == value["objective_value"] == optimum
    assert proof.feasible_count == count
    row, = integer_constraint_rows(model, value["x"])
    assert row["upper_slack"] == slack


@pytest.mark.parametrize("mutation", ["replace", "omit", "duplicate"])
def test_bad_slack_in_certificate_rejects_publication(tmp_path, monkeypatch, mutation):
    render = guidance_stage.render_verified_guidance

    def change(**kwargs):
        text = render(**kwargs)
        row = next((line for line in text.splitlines() if " | 36 | — | 38 | — | 2 |" in line), None)
        if not row:
            return text
        replacement = {"replace": row.replace(" | 2 |", " | 1 |"), "omit": "", "duplicate": row + "\n" + row}
        return text.replace(row, replacement[mutation])

    monkeypatch.setattr(guidance_stage, "render_verified_guidance", change)
    status, _, publication = run_case(tmp_path, monkeypatch)
    assert status == publication == "blocked"
    audit = json.loads((tmp_path / "guidance_audit_report.json").read_bytes())
    assert "certificate_mismatch" in {block["type"] for block in audit["blocks"]}


def test_constraint_rows_need_their_own_numerical_check_and_version():
    model = {"subproblems": [{"subproblem_id": "p", "execution_components": [
        {"kind": "indexed_linear", "solver_node_id": node} for node in ("first", "second")
    ]}]}
    checks = {}
    registry = {"summary": {"report_format": "registered-v2"}, "verified_results": []}
    for i, node in enumerate(("first", "second"), 1):
        value = deepcopy(_milp_evidence())
        value["compiled_model"]["constraint_labels"] = [f"bound_{i}"]
        registry["verified_results"].append({"id": node, "subproblem_id": "p", "source_node": node, "value": value})
        prefix = f"p.mixed_integer_linear_optimization.{node}."
        for check in ("bound_and_gap", "integrality_recompute", "objective_recompute", "feasibility_and_conservation"):
            checks[prefix + check] = "passed"
    report = {"execution_verified": {"status": "passed"}, "evidence_supported": {"status": "passed"},
              "model_adequate": {"numerical_validation": {"status": "passed", "checks": checks}}}

    def certificate():
        return "\n".join(_milp_certificate_lines(model, registry, {"first", "second"}, report))

    text = certificate()
    assert "| bound_1 |" in text and "| bound_2 |" in text
    checks.pop("p.mixed_integer_linear_optimization.second.feasibility_and_conservation")
    assert "| bound_1 |" in certificate() and "| bound_2 |" not in certificate()
    registry["summary"].clear()
    assert "| bound_1 |" not in certificate()
    registry["summary"]["report_format"] = "unknown"
    with pytest.raises(ValueError, match="report format"):
        certificate()
