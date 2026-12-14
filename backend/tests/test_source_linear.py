"""Check explicit linear source clauses independently of a model's claimed optimum."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app.artifacts.input_catalog import build_input_catalog
from app.guidance import workflow
from app.guidance.model_validation.integer_proof import enumerate_optimum
from scripts.run_closeout import prepare_run
import test_verify_ortools_simple_mip as ortools
from test_guidance_text_entry import client, run_task
from test_scipy_milp_guidance import QUESTION as SCIPY


def _matrix():
    return {
        "variable_labels": ["x", "y"], "integrality": [1, 1], "objective_sense": "maximize",
        "objective": [1, 10], "lower_bounds": [0, 0], "upper_bounds": [None, None],
        "matrix": [[1, 7], [1, 0]], "constraint_lower": [None, None], "constraint_upper": [17.5, 3.5],
    }


def _check(root, text, matrix):
    from app.guidance.model_validation.source_linear import check_source_linear

    path = root / "question.txt"
    path.write_text(text, encoding="utf-8")
    build_input_catalog(path, work_dir=root, extracted_text=text)
    node = SimpleNamespace(subproblem_id="p", node_id="solve")
    component = SimpleNamespace(kind="indexed_linear", solver_node_id="solve")
    part = SimpleNamespace(subproblem_id="p", execution_components=[component])
    check_source_linear(root=root, model=SimpleNamespace(subproblems=[part]), node=node, compiled=matrix)


def test_unfaithful_upper_bound_blocked_even_with_the_same_unique_optimum(tmp_path, monkeypatch):
    changed = {**_matrix(), "constraint_upper": [17.5, 4.5]}
    assert enumerate_optimum(changed).objective == enumerate_optimum(_matrix()).objective == 23
    assert enumerate_optimum(changed).feasible_count == 14
    task = prepare_run(ortools.QUESTION.parent / "case.json", tmp_path / "run")
    original = ortools.scripted_model_reply

    def substitute(reply, kwargs):
        if "constraints" in reply:
            reply["constraints"][1]["rhs"]["multiplier"] = 4.5 / 3.5
        return original(reply, kwargs)

    monkeypatch.setattr(ortools, "scripted_model_reply", substitute)
    monkeypatch.setattr(workflow, "LLM", ortools.OfflineExample)

    async def run():
        return [e async for e in workflow.build_default_guidance_pipeline().run("run", task)]

    terminal = asyncio.run(run())[-1]["data"]
    assert terminal["status"] == "blocked"
    registry = json.loads((tmp_path / "run/result_registry.json").read_bytes())
    assert not registry["verified_results"]
    assert "source" in registry["blocked_results"][0]["reason"]


@pytest.mark.parametrize("change", [
    {"constraint_upper": [17.5, 4.5]}, {"objective_sense": "minimize"}, {"objective": [3, 7]},
    {"matrix": [[1, 7]], "constraint_lower": [None], "constraint_upper": [17.5]},
    {"constraint_lower": [17.5, None], "constraint_upper": [None, 3.5]},
    {"matrix": [[1, 6], [1, 0]]}, {"integrality": [1, 0]}, {"lower_bounds": [1, 0]},
])
def test_explicit_problem_disagrees_with_compiled_model(tmp_path, change):
    with pytest.raises(ValueError, match="source"):
        _check(tmp_path, ortools.QUESTION.read_text("utf-8"), {**_matrix(), **change})


def test_equivalent_reordering_scaling_and_integer_bound(tmp_path):
    transformed = {
        **_matrix(), "variable_labels": ["y", "x"], "objective": [10, 1],
        "upper_bounds": [None, 3], "matrix": [[-14, -2]],
        "constraint_lower": [-34], "constraint_upper": [None],
    }
    _check(tmp_path, ortools.QUESTION.read_text("utf-8"), transformed)


def test_extra_bounds_must_not_remove_feasible_points(tmp_path):
    text = ortools.QUESTION.read_text("utf-8")
    # y <= 2 follows from x + 7y <= 17.5 and nonnegativity, y <= 1 does not.
    _check(tmp_path, text, {**_matrix(), "upper_bounds": [None, 2]})
    with pytest.raises(ValueError, match="source"):
        _check(tmp_path, text, {**_matrix(), "upper_bounds": [None, 1]})
    # Excluding (0, 0) preserves the optimum. The two problems still differ.
    extra = {**_matrix(), "matrix": [[1, 7], [1, 0], [1, 1]],
             "constraint_lower": [None, None, 1], "constraint_upper": [17.5, 3.5, None]}
    with pytest.raises(ValueError, match="source"):
        _check(tmp_path, text, extra)


def test_explicit_equality_must_be_enforced_in_both_directions(tmp_path):
    text = ortools.QUESTION.read_text("utf-8") + "\n约束：x + y = 5。"
    with pytest.raises(ValueError, match="source"):
        _check(tmp_path, text, _matrix())
    _check(tmp_path, text, {**_matrix(), "matrix": [[1, 7], [1, 0], [1, 1]],
                           "constraint_lower": [None, None, 5], "constraint_upper": [17.5, 3.5, 5]})


def test_source_negative_terms_and_verb_objective(tmp_path):
    scipy = {**_matrix(), "matrix": [[-1, 1], [3, 2], [2, 3]], "objective": [0, 1],
             "constraint_lower": [None] * 3, "constraint_upper": [1, 12, 12]}
    text = SCIPY.read_text("utf-8")
    _check(tmp_path, text, scipy)
    for change in ({"objective": [1, 0]}, {"constraint_upper": [1, 12, 13]}):
        with pytest.raises(ValueError, match="source"):
            _check(tmp_path, text, {**scipy, **change})


def test_symbolic_and_non_linear_expressions_are_not_partially_interpreted(tmp_path):
    _check(tmp_path, "目标是最大化 x * y。x / 2 + 7y <= 9。上季度 x ≤ 2。需求 x + 7y ≤ B。", _matrix())


@pytest.mark.parametrize("extra", [
    "x 不超过 2。", "另需满足 x + y > 3。", "必须让 x 为偶数。", "y 至少为 1。",
    "另有约束 x ≤ 300 万元。", "求解前请将所有金额从元换算为万元。", "x + z <= 5。",
    "同时最小化 x。", "x、y 不得同时为零。", "x < 3。",
])
def test_a_declared_integer_problem_cannot_drop_supplementary_conditions(tmp_path, extra):
    with pytest.raises(ValueError, match="source|题面"):
        _check(tmp_path, ortools.QUESTION.read_text("utf-8") + "\n" + extra, _matrix())


def test_aliases_require_an_explicit_one_to_one_mapping_in_the_source(tmp_path):
    text = ortools.QUESTION.read_text("utf-8")
    renamed = {**_matrix(), "variable_labels": ["a", "b"]}
    for alias in ("", "变量映射：x -> a", "变量映射：x -> a，y -> a", "变量映射：x -> b，y -> a"):
        with pytest.raises(ValueError, match="source|题面"):
            _check(tmp_path, text + "\n" + alias, renamed)
    _check(tmp_path, text + "\n变量映射：x -> a，y -> b", renamed)


def test_unreadable_or_conflicting_objectives_do_not_disable_linear_verification(tmp_path):
    text = ortools.QUESTION.read_text("utf-8")
    for change in ["最大化 x + 10y + 25", "最大化 x + 10y。最小化 y", "最小化 x + z"]:
        with pytest.raises(ValueError, match="source|题面"):
            _check(tmp_path, text.replace("最大化 x + 10y", change), _matrix())


def test_supported_word_bounds_must_also_be_in_the_executed_matrix(tmp_path):
    text = ortools.QUESTION.read_text("utf-8").replace("x ≤ 3.5", "x 不超过 3.5")
    _check(tmp_path, text, _matrix())
    with pytest.raises(ValueError, match="source|题面"):
        _check(tmp_path, text, {**_matrix(), "constraint_upper": [17.5, 4.5]})


@pytest.mark.parametrize("domain", [
    "x、y 为非负整数", "设 x 和 y 都是非负整数", "x，y 均取非负整数",
    "决策变量 x 与 y 只能取非负整数", "x, y are nonnegative integers",
    "Let x and y be non-negative integers", "Variables x and y must be nonnegative integers",
])
def test_equivalent_domain_wording_still_checks_integrality_aliases_and_hidden_restrictions(tmp_path, domain):
    text = domain + ". Maximize x + 10y. Subject to x + 7y <= 17.5 and x <= 3.5."
    _check(tmp_path, text, _matrix())
    for change in ({"upper_bounds": [None, 1]}, {"integrality": [0, 1]}, {"variable_labels": ["a", "b"]}):
        with pytest.raises(ValueError, match="source|题面"):
            _check(tmp_path, text, {**_matrix(), **change})


@pytest.mark.parametrize("extra", [
    "x 不高于 2。", "x 不能大于 2。", "x 应小于 3。", "x 取值范围为 0 到 2。",
    "要求 y 取 1 或 0。", "x 和 y 不可同时大于 0。", "x 以千元计，目标值以元计。",
    "x is strictly less than 3.", "y cannot exceed 1.", "x is even.", "Use only multiples of 2 for x.",
])
def test_an_unverified_verbal_limit_cannot_be_silently_discarded(tmp_path, extra):
    with pytest.raises(ValueError, match="source|题面"):
        _check(tmp_path, ortools.QUESTION.read_text("utf-8") + "\n" + extra, _matrix())


def test_equivalent_english_and_chinese_bounds_do_not_require_a_manual_override(tmp_path):
    for bound in ("x 不高于 3.5", "x 不能大于 3.5", "x is at most 3.5", "x cannot exceed 3.5"):
        text = ortools.QUESTION.read_text("utf-8").replace("x ≤ 3.5", bound)
        _check(tmp_path, text, _matrix())


def test_conditional_optimum_needs_clarification_before_publication_and_can_be_resubmitted(client, monkeypatch):
    monkeypatch.setattr(workflow, "LLM", ortools.OfflineExample)
    text = ortools.QUESTION.read_text("utf-8").replace("变量 x 和 y 均为非负整数", "x、y 为非负整数")
    # The scripted model drops the last condition. Its (3,2) would violate x <= 2.
    first = client.post("/api/tasks", json={"question": text + "\nx 不高于 2。"}).json()
    url = "/api/tasks/" + first["task_id"]
    event = run_task(client, first["task_id"])
    assert event["data"]["status"] == "blocked", client.get(url + "/delivery").json()["answers"]
    old = client.get(url + "/delivery").json()
    assert not old["answers"] and "题面待确认" in str(old["missing"])
    # A clarified statement keeps the tighter original condition. Simulate a new
    # extraction which now reads that limit instead of reusing the previous model.
    original = ortools.scripted_model_reply

    def with_tighter_limit(reply, kwargs):
        for fact in reply.get("locked_facts", []):
            if fact["fact_id"] == "x_limit":
                assert "x ≤ 2" in fact["statement"]
                fact["value"] = 2
        return original(reply, kwargs)

    monkeypatch.setattr(ortools, "scripted_model_reply", with_tighter_limit)
    clarified = client.post(url + "/remodel", json={"question": text.replace("x ≤ 3.5", "x ≤ 2")}).json()
    assert run_task(client, clarified["task_id"])["data"]["status"] == "completed"
    delivery = client.get(f"/api/tasks/{clarified['task_id']}/delivery").json()
    assert delivery["parent_task_id"] == first["task_id"]
    assert "x = 2，y = 2，目标值 = 22" in str(delivery["answers"])
    assert client.get(url + "/delivery").json() == old


def _tie_problem(root, upper, request):
    text = f"变量 x 和 y 均为非负整数。最大化 x。x <= 1。y <= {upper}。\n{request}"
    model = {**_matrix(), "objective": [1, 0], "matrix": [[1, 0], [0, 1]], "constraint_upper": [1, upper]}
    _check(root, text, model)


@pytest.mark.parametrize("cells,expected", [
    (["x 不高于 2。"], "blocked"),
    (["x", "≤", "2"], "blocked"),
    (["约束", "x ≤ 2"], "blocked"),
    (["x", "≤", "3.5"], "completed"),
    (["x 不高于 3.5。"], "completed"),
])
def test_docx_table_constraint_survives_submission_and_recalculation(client, monkeypatch, tmp_path, cells, expected):
    from io import BytesIO
    from docx import Document
    from scripts.verify_workspace import verify_workspace

    monkeypatch.setattr(workflow, "LLM", ortools.OfflineExample)
    paper = Document()
    for text in ortools.QUESTION.read_text(encoding="utf-8").splitlines():
        paper.add_paragraph(text)
    table = paper.add_table(rows=1, cols=len(cells))
    for cell, text in zip(table.rows[0].cells, cells, strict=True):
        cell.text = text
    stream = BytesIO()
    paper.save(stream)
    task = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True}).json()
    url = "/api/tasks/" + task["task_id"]
    uploaded = client.post(url + "/upload", data={"purpose": "question_source"},
                           files={"file": ("problem.docx", stream.getvalue())})
    assert uploaded.status_code == 200
    pending = client.get(url).json()["pending_inputs"]
    assert all(c in pending["question"] for c in cells)
    event = run_task(client, task["task_id"])
    delivery = client.get(url + "/delivery").json()
    assert event["data"]["status"] == expected, delivery.get("answers")
    if expected == "blocked":
        assert not delivery["answers"] and "题面待确认" in str(delivery["missing"])
    else:
        assert "目标值 = 23" in str(delivery["answers"])
        response = client.get(url + "/workspace.zip")
        assert response.status_code == 200
        path = tmp_path / "out.zip"
        path.write_bytes(response.content)
        audit = verify_workspace(path, expected_sha256=response.headers["X-Workspace-SHA256"])
        assert audit["passed"], audit


@pytest.mark.parametrize("request_text", [
    "请列出所有最优解。", "请给出全部最优整数解。", "求出所有并列的最优方案。", "List all optimal solutions.",
])
def test_a_count_cannot_replace_an_explicit_request_for_every_optimizer(tmp_path, request_text):
    _tie_problem(tmp_path, 31, request_text)
    with pytest.raises(ValueError, match="全部|列出"):
        _tie_problem(tmp_path, 32, request_text)


@pytest.mark.parametrize("request_text", [
    "请判断最优解是否唯一。", "最优解有多少个？", "给出最优解的数量。", "Is the optimal solution unique?",
])
def test_a_proof_of_no_better_point_does_not_prove_the_number_of_ties(tmp_path, request_text):
    _tie_problem(tmp_path, 32, request_text)
    _tie_problem(tmp_path, 50_000, "请给出一个最优解。")
    with pytest.raises(ValueError, match="枚举|唯一|数量"):
        _tie_problem(tmp_path, 50_000, request_text)
