"""A reviewer chooses the metric. Guidance solves and verifies the original directed edge list."""
import json
from pathlib import Path

import pytest

from app.guidance.confirmation import confirm_sheet, pending_confirmation, source_digest
from app.guidance.model_sheet import suggest_draft, table_options
from app.services.guidance_delivery import delivery_summary
from app.services.source_ingest import ingest_pasted_question
from test_confirmed_model import receipt, run


QUESTION = "在有向路网中，从 A 到 D 找出总时间最短的路径，时间单位为分钟。"
EDGES = "起点,终点,时间,距离,容量\nA,B,2,4,10\nB,D,2,4,10\nA,C,4,1,10\nC,D,2,2,10\n"
ROUTE = dict(kind="route", filename="roads.csv", sheet="", tail="起点", head="终点",
             weight="时间", capacity="容量", start="A", end="D", unit="分钟")


def route_task(root: Path, table=EDGES, question=QUESTION):
    (root / "data").mkdir(parents=True)
    (root / "data/roads.csv").write_bytes(table.encode())
    task = dict(task_id=root.name, work_dir=str(root), task_type="guidance", status="pending",
                source_question=question, question=question, modeling_mode="guided")
    task.update(ingest_pasted_question(task))
    return task


def approve(task, draft):
    task["model_confirmation"] = confirm_sheet(task, draft, source_digest(task))
    return task


def test_network_proposal_precedes_any_calculation(tmp_path):
    root = tmp_path / "preview"
    task = route_task(root)
    draft = suggest_draft(QUESTION, table_options(root))
    assert draft == ROUTE
    approve(task, draft)
    assert not (root / "model_ir.json").exists()
    assert not (root / "execution_manifest.json").exists()
    assert pending_confirmation(task).draft.weight == "时间"
    (root / "data/roads.csv").write_bytes(EDGES.replace("B,D,2", "B,D,9").encode())
    with pytest.raises(ValueError, match="失效|改变"):
        pending_confirmation(task)


@pytest.mark.parametrize("weight,unit,table,path,total", [
    ("时间", "分钟", EDGES, ["A", "B", "D"], 4),
    ("距离", "公里", EDGES, ["A", "C", "D"], 3),
    ("时间", "分钟", EDGES.replace("B,D,2", "B,D,9"), ["A", "C", "D"], 6),
])
def test_verified_route_uses_selected_column_on_each_original_row(
        tmp_path, monkeypatch, weight, unit, table, path, total):
    root = tmp_path / "roads"
    task = approve(route_task(root, table), dict(ROUTE, weight=weight, unit=unit))
    event = run(task, monkeypatch)
    assert event["status"] == "completed", event
    summary = delivery_summary({**task, "status": "completed"})
    route = summary["route"]
    assert (route["path"], route["total"], route["unit"]) == (path, total, unit)
    assert sum(leg["weight"] for leg in route["legs"]) == total
    assert [leg["row"] for leg in route["legs"]] == ([2, 3] if path[1] == "B" else [4, 5])
    assert " → ".join(path) in summary["answers"][0] and f"{total} {unit}" in summary["answers"][0]
    proof, = receipt(root)["calculations"]
    assert proof["path"] == path and proof["distance"] == total and proof["unit"] == unit


@pytest.mark.parametrize("change", [
    {"weight": "路费"}, {"start": "D"}, {"start": "Z"}, {"capacity": "时间"},
    {"unit": ""}, {"tail": "终点"}, {"filename": "../roads.csv"},
])
def test_invalid_binding_is_rejected_before_start(tmp_path, change):
    task = route_task(tmp_path)
    with pytest.raises(ValueError):
        approve(task, dict(ROUTE, **change))


@pytest.mark.parametrize("bad", ["-2", "nan", "", "Inf", "=1+1", "1e400"])
def test_invalid_weight_cannot_be_dropped_or_imputed(tmp_path, bad):
    task = route_task(tmp_path, EDGES.replace("A,B,2,", f"A,B,{bad},"))
    with pytest.raises(ValueError):
        approve(task, ROUTE)


def test_otherwise_consistent_graph_from_another_metric_is_refused(tmp_path, monkeypatch):
    from app.guidance.confirmation import load_confirmation
    from app.guidance.confirmed_model import check_equivalence
    from app.guidance.model_ir import ModelIR

    root = tmp_path / "mixed"
    task = approve(route_task(root), ROUTE)
    assert run(task, monkeypatch)["status"] == "completed"
    model = ModelIR.model_validate_json((root / "model_ir.json").read_bytes())
    record, sheet = load_confirmation(root)
    read, graph = model.subproblems[0].execution_components[0].operators
    read.parameters["columns"][0] = "距离"
    with pytest.raises(ValueError):
        check_equivalence(record, sheet, model)
    read.parameters["columns"][0] = "时间"
    graph.parameters["endpoints"][0][1] = 2
    with pytest.raises(ValueError):
        check_equivalence(record, sheet, model)


def test_result_must_recheck_unused_edges_from_original_before_registration(tmp_path, monkeypatch):
    from app.guidance.model_ir import ModelIR
    from app.guidance.model_ir_compiler import ExecutionPlan
    from app.guidance.model_validators import build_default_model_validator_registry, solution_family

    task = approve(route_task(tmp_path), ROUTE)
    run(task, monkeypatch)
    model = ModelIR.model_validate_json((tmp_path / "model_ir.json").read_bytes())
    nodes = ExecutionPlan.model_validate_json((tmp_path / "execution_plan.json").read_bytes()).graph.nodes
    value = json.loads((tmp_path / "result_registry.json").read_bytes())["verified_results"][0]["value"]
    assert solution_family(nodes[-1]) == "graph"
    # No change in the optimal path, labels, or min cut.
    value["edges"][-1]["weight"] += 3
    with pytest.raises(ValueError, match="原始表格"):
        build_default_model_validator_registry().assess_solution(
            root=tmp_path, model=model, nodes=nodes, node=nodes[-1], value=value,
        )


def test_specific_route_steps_and_primary_distance_in_registered_table(tmp_path, monkeypatch):
    run(approve(route_task(tmp_path), ROUTE), monkeypatch)
    md = (tmp_path / "guidance.md").read_text(encoding="utf-8")
    assert "Dijkstra" in md and "Bellman-Ford" in md
    assert "累计权重 | 4.0 |" in md and "节点编号" in md


def test_extra_requirements_are_not_silently_treated_as_simple_shortest_path(tmp_path):
    task = route_task(tmp_path, question=QUESTION + "必须经过 C。")
    with pytest.raises(ValueError, match="核对"):
        approve(task, ROUTE)
