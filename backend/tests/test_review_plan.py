"""The plan is editable evidence before calculation, with explicit provider consent and no model-written answers."""
import json
from pathlib import Path

import pytest

from app.api.routes import task_manager
from app.core.llm import llm
from test_guided_api import account, client, confirm, create, run_task, sheet, sheet_url, token, upload, url
from test_guided_suggestion import respond
from test_reviewed_route import QUESTION, EDGES, ROUTE


def new_network(client, **kw):
    tid = create(client, QUESTION, review_requests=kw.get("limit", 4))
    assert upload(client, tid, name="roads.csv", body=EDGES.encode()).status_code == 200
    return tid


def change(client, tid, state, feedback):
    return client.post(sheet_url(tid) + "/plan/edit", json={**token(state), "feedback": feedback})


def consent(client, tid, state, **changes):
    return confirm(client, tid, state, **{"plan_key": state["plan"]["key"], **changes})


def test_planning_is_not_confirmation_and_returning_keeps_versions(client, account):
    tid = new_network(client)
    state = sheet(client, tid)
    plan = state["plan"]
    assert plan["origin"] == "local" and plan["ready"] and not state["confirmed"]
    assert plan["draft"] == state["draft"] == ROUTE
    assert all(plan[k] for k in ("understanding", "assumptions", "approaches", "method", "steps", "checks", "scope"))
    assert "时间" in plan["scope"] and "分钟" in plan["scope"]
    assert "确认" in run_task(client, tid)["data"]["error_message"]
    reply = change(client, tid, state, "改为按距离最短，单位用公里")
    assert reply.status_code == 200, reply.text
    revised = reply.json()
    assert revised["draft"] == dict(ROUTE, weight="距离", unit="公里")
    assert "公里" in revised["plan"]["scope"] and revised["plan"]["key"] != plan["key"]
    assert revised["plan"]["feedback"] == "改为按距离最短，单位用公里"
    assert change(client, tid, state, "改按距离").status_code == 409
    task_manager.cleanup(tid)
    assert sheet(client, tid)["plan"] == revised["plan"]
    assert consent(client, tid, revised, plan_key=plan["key"]).status_code == 409
    assert consent(client, tid, revised, draft=ROUTE).status_code == 409
    assert confirm(client, tid, revised).status_code == 409
    assert not account
    root = Path(task_manager.get_task(tid)["work_dir"])
    assert not (root / "execution_manifest.json").is_file()
    assert consent(client, tid, revised).status_code == 200
    task_manager.cleanup(tid)
    result = run_task(client, tid)["data"]
    assert result["status"] == "completed", result
    record = json.loads((root / "inputs/confirmed/decision.json").read_bytes())
    assert record["plan"]["key"] == revised["plan"]["key"]
    assert client.get(url(tid) + "/delivery").json()["route"]["total"] == 3
    assert not account


@pytest.mark.parametrize("feedback", ["顺便取道 B", "改成距离并且避开 B", "改用负权图算法", "改成距离但保持分钟", ""])
def test_local_free_text_never_approves_unrecognized_or_partial_changes(client, account, feedback):
    tid = new_network(client)
    state = sheet(client, tid)
    response = change(client, tid, state, feedback)
    assert response.status_code in {400, 422}, response.text
    assert sheet(client, tid)["draft"] == ROUTE and not account


def test_replaced_input_with_old_plan_key_cannot_unlock_a_new_approval(client, account):
    tid = new_network(client)
    revised = change(client, tid, sheet(client, tid), "从 A 到 C").json()
    assert revised["draft"]["end"] == "C"
    assert upload(client, tid, name="roads.csv", body=EDGES.replace("B,D,2", "B,D,9").encode()).status_code == 200
    current = sheet(client, tid)
    assert current["plan"]["feedback"] == "" and current["draft"] == ROUTE
    assert consent(client, tid, current, plan_key=revised["plan"]["key"]).status_code == 409
    assert not account


def test_unsupported_question_does_not_present_a_blank_integer_program_as_a_solution(client, account):
    tid = create(client, "请预测明年每个月的客流量，并给出预测区间。", review_requests=4)
    state = sheet(client, tid)
    assert not state["plan"]["ready"] and state["plan"]["reason"]
    assert state["plan"]["draft"] is None and state["plan"]["questions"]
    assert consent(client, tid, state).status_code == 400
    assert not account


def propose(draft=ROUTE, **kw):
    return dict({"understanding": "从起点到终点按有向道路选择总时间最短的路线。",
                 "assumptions": ["非负权重，路段耗时固定。"],
                 "approaches": ["按路段数选路。", "按时间选路。"], "method": "Dijkstra",
                 "steps": ["读取有向边。", "更新最短距离。"], "checks": ["独立复算每条路段。"],
                 "questions": [], "draft": draft}, **kw)


def preview(client, tid, state, feedback=""):
    response = client.post(sheet_url(tid) + "/plan/preview", json={**token(state), "feedback": feedback})
    assert response.status_code == 200, response.text
    return response.json()


def send(client, tid, state, preflight, **changes):
    return client.post(sheet_url(tid) + "/plan", json={
        **token(state), "feedback": preflight["input"]["feedback"], "confirm": True,
        "request_key": preflight["request_key"], **changes,
    })


def mock_replies(monkeypatch, account, replies):
    async def provider(**kwargs):
        account.append(kwargs)
        return respond(json.dumps(replies[len(account)-1], ensure_ascii=False))
    monkeypatch.setattr(llm, "acompletion", provider)


def test_two_round_plan_uses_disclosed_text_and_one_cumulative_budget(client, account, monkeypatch):
    tid = new_network(client)
    assert upload(client, tid, name="unrelated.txt", body=b"private content").status_code == 200
    state = sheet(client, tid)
    pre = preview(client, tid, state)
    assert pre["available"] and pre["input"]["question"] == QUESTION
    policy = client.get(url(tid)).json()["model_budget"]
    assert policy["max_calls"] == 4 and not policy["calls_total"]
    assert send(client, tid, state, pre, confirm=False).status_code == 422
    assert send(client, tid, state, pre, feedback="临时替换").status_code == 409
    assert send(client, tid, state, pre, request_key="0"*64).status_code == 409
    assert not account
    mock_replies(monkeypatch, account, [propose(), propose(method="用 Dijkstra 求最短路并记录前驱")])
    first = send(client, tid, state, pre)
    assert first.status_code == 200, first.text
    proposal = first.json()
    assert proposal["plan"]["origin"] == "ai" and proposal["plan"]["draft"] == ROUTE
    assert not proposal["confirmed"] and not (Path(task_manager.get_task(tid)["work_dir"]) / "model_ir.json").exists()
    assert send(client, tid, state, pre).status_code == 409
    task_manager.cleanup(tid)
    again = preview(client, tid, proposal, "请明确怎么找回路径。")
    assert again["input"]["previous"]["method"] == "Dijkstra"
    second = send(client, tid, proposal, again)
    assert second.status_code == 200, second.text
    assert len(account) == 2 and "记录前驱" in second.json()["plan"]["method"]
    for request, disclosed in zip(account, (pre, again), strict=True):
        assert json.loads(request["messages"][-1]["content"]) == disclosed["input"]
        assert "unrelated.txt" not in str(request) and "private content" not in str(request)
        assert "preview" not in str(request["messages"]) and "A,B,2" not in str(request)
        assert request["num_retries"] == 0 and request["api_base"].startswith("https://api.deepseek.com")
    assert consent(client, tid, second.json()).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    summary = client.get(url(tid)).json()["model_budget"]
    assert summary["calls_total"] == 2 and summary["known_tokens"] == 220 and len(account) == 2


def test_budget_is_not_reset_and_no_ai_result_or_code_field_is_accepted(client, account, monkeypatch):
    tid = new_network(client, limit=2)
    state = sheet(client, tid)
    mock_replies(monkeypatch, account, [propose(answer=4), propose(code="do_something")])
    for _ in range(2):
        prior = state
        bad = send(client, tid, state, preview(client, tid, state))
        assert bad.status_code == 422 and "方案" in bad.text
        state = sheet(client, tid)
        assert state["plan"] == prior["plan"] and not state["confirmed"]
    last = preview(client, tid, state)
    assert not last["available"] and send(client, tid, state, last).status_code == 409
    assert len(account) == 2 and client.get(url(tid)).json()["model_budget"]["calls_total"] == 2


def test_unavailable_method_preserves_the_exploration_and_stops_without_calling_solver(client, account, monkeypatch):
    tid = create(client, "请预测明年每个月的客流量。", review_requests=4)
    state = sheet(client, tid)
    plan = propose(None, method="按月做滚动预测", understanding="需要对未来观测做样本外预测。",
                   assumptions=[], steps=["建立季节基准。"], approaches=["季节基准。"], checks=["留出验证集。"])
    mock_replies(monkeypatch, account, [plan])
    updated = send(client, tid, state, preview(client, tid, state)).json()
    assert not updated["plan"]["ready"] and updated["plan"]["method"] == plan["method"]
    assert consent(client, tid, updated).status_code == 400
    assert not updated["confirmed"] and len(account) == 1


def test_approval_only_for_current_plan_even_if_conditions_are_identical(client, account, monkeypatch):
    tid = new_network(client)
    initial = sheet(client, tid)
    mock_replies(monkeypatch, account, [propose()])
    approved = send(client, tid, initial, preview(client, tid, initial)).json()
    assert consent(client, tid, approved).status_code == 200
    info = task_manager.get_task(tid)
    updated = {**info["model_plan"], "method": "用另一套假设"}
    task_manager.update_task_fields(tid, model_plan=updated)
    assert "失效" in run_task(client, tid)["data"]["error_message"]
    assert len(account) == 1
