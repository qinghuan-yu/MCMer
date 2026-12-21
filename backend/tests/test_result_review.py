"""Separate successful computation from human adoption and untrusted discussion."""
import json
from pathlib import Path

import pytest

from app.api.routes import task_manager
from test_guided_api import account, client, confirm, create, run_task, sheet, token, url
from test_review_plan import change, consent, mock_replies, new_network, preview, propose, send


def calculated(client, *, ai=False):
    tid = new_network(client)
    state = sheet(client, tid)
    if ai:
        state = send(client, tid, state, preview(client, tid, state)).json()
    reply = consent(client, tid, state)
    assert reply.status_code == 200, reply.text
    assert run_task(client, tid)["data"]["status"] == "completed"
    return tid


def delivery(client, tid):
    res = client.get(url(tid) + "/delivery")
    assert res.status_code == 200, res.text
    return res.json()


def decide(client, tid, review, action="accept", feedback="", **updates):
    return client.post(url(tid) + "/result-review", json={"key": review["key"], "action": action,
                       "feedback": feedback, "confirm": True, **updates})


def test_human_decision_is_bound_to_published_evidence_with_the_correct_route_and_process(client, account):
    tid = calculated(client)
    result = delivery(client, tid)
    current = result["result_review"]
    assert current["status"] == "pending" and result["plan"]["origin"] == "local"
    assert "A → B → D" in current["facts"]["answer"] and "4 分钟" in current["facts"]["answer"]
    assert "第 2 行" in current["facts"]["calculation"] and "Bellman-Ford" in current["facts"]["verification"]
    assert "Dijkstra" in current["facts"]["method"] and "容量" in current["facts"]["limits"]
    report = url(tid) + "/review.md"
    assert client.get(report).status_code == 409
    assert decide(client, tid, current, confirm=False).status_code == 422
    assert decide(client, tid, current, key="0"*64).status_code == 409
    assert decide(client, tid, current, feedback="确认按时间核算").status_code == 200
    task_manager.cleanup(tid)
    approved = delivery(client, tid)["result_review"]
    assert approved["status"] == "accepted" and approved["feedback"] == "确认按时间核算"
    response = client.get(report)
    assert response.status_code == 200 and "A → B → D" in response.text and "4 分钟" in response.text
    assert "第 2 行" in response.text and "确认按时间核算" in response.text and "api_key" not in response.text
    assert decide(client, tid, current, "return", "changed").status_code == 409
    assert not account


@pytest.mark.parametrize("file", ["result_registry.json", "data/roads.csv", "inputs/confirmed/decision.json",
                                  "workspace_runtime.json", "execution_manifest.json"])
def test_corrupted_evidence_cannot_be_adopted_or_exported(file, client, account):
    tid = calculated(client)
    decision = delivery(client, tid)["result_review"]
    path = Path(task_manager.get_task(tid)["work_dir"]) / file
    path.write_bytes(path.read_bytes()+b" ")
    assert decide(client, tid, decision).status_code == 409
    assert client.get(url(tid) + "/calculation.md").status_code == 409
    assert client.get(url(tid) + "/review.md").status_code == 409
    assert client.get(url(tid) + "/delivery").status_code == 409
    assert not account


def test_return_to_plan_creates_one_pending_revision_and_preserves_spend_and_previous_answer(
        client, account, monkeypatch):
    mock_replies(monkeypatch, account, [propose()])
    tid = calculated(client, ai=True)
    first = delivery(client, tid)
    current = first["result_review"]
    assert decide(client, tid, current, "return").status_code == 422
    response = decide(client, tid, current, "return", "改按距离，单位为公里")
    assert response.status_code == 200, response.text
    child = response.json()["next_task_id"]
    assert child != tid and child
    task_manager.cleanup(tid)
    assert decide(client, tid, current, "return", "改按距离，单位为公里").status_code == 409
    assert client.get("/api/history").json()["total"] == 2
    parent = delivery(client, tid)
    assert parent["answers"] == first["answers"] and parent["result_review"]["status"] == "returned"
    assert parent["result_review"]["next_task_id"] == child
    report = client.get(url(tid) + "/calculation.md")
    assert report.status_code == 200 and "已退回" in report.text and "已采纳" not in report.text
    assert child in report.text and "改按距离，单位为公里" in report.text and "Bellman-Ford" in report.text
    assert client.get(url(child) + "/calculation.md").status_code == 409
    assert client.get(url(tid) + "/review.md").status_code == 409
    assert client.get(url(child)).json()["model_budget"]["known_tokens"] == 110
    state = sheet(client, child)
    assert not state["confirmed"] and state["return_feedback"] == "改按距离，单位为公里"
    assert "确认" in run_task(client, child)["data"]["error_message"]
    new_plan = change(client, child, state, state["return_feedback"]).json()
    assert consent(client, child, new_plan).status_code == 200
    assert run_task(client, child)["data"]["status"] == "completed"
    revised = delivery(client, child)
    assert revised["route"]["total"] == 3 and revised["result_review"]["status"] == "pending"
    assert revised["parent_task_id"] == tid and len(account) == 1
    assert delivery(client, tid)["route"]["total"] == 4


def test_manual_result_review_is_available_for_integer_estimates_and_not_legacy_auto_tasks(client, account):
    tid = create(client, review_requests=4)
    assert consent(client, tid, sheet(client, tid)).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    current = delivery(client, tid)["result_review"]
    assert "23" in current["facts"]["answer"] and "约束" in current["facts"]["calculation"]
    assert decide(client, tid, current).status_code == 200
    pending = create(client, review_requests=4)
    assert decide(client, pending, current).status_code == 409
    assert not account


def answer_request(client, tid, current, feedback=""):
    prefix = url(tid) + "/result-review/explain"
    args = {"key": current["key"], "feedback": feedback}
    response = client.post(prefix + "/preview", json=args)
    assert response.status_code == 200, response.text
    return prefix, args, response.json()


def explanation(**updates):
    return dict({"order": ["answer", "method", "calculation", "verification", "limits"],
                 "question": "道路时间是否随交通状况变化？"}, **updates)


def test_ai_answer_organizes_verified_steps_and_can_only_change_the_explanation(client, account, monkeypatch):
    mock_replies(monkeypatch, account, [explanation(), explanation(order=["answer", "limits", "method", "calculation", "verification"])])
    tid = calculated(client)
    first = delivery(client, tid)["result_review"]
    original = client.get(url(tid) + "/workspace.zip").content
    for i in range(2):
        current = delivery(client, tid)["result_review"]
        prefix, args, pre = answer_request(client, tid, current, "请先讲局限" if i else "")
        assert pre["input"]["facts"] == first["facts"]
        assert client.post(prefix, json={**args, "request_key": pre["request_key"], "confirm": False}).status_code == 422
        out = client.post(prefix, json={**args, "request_key": pre["request_key"], "confirm": True})
        assert out.status_code == 200, out.text
        assert json.loads(account[i]["messages"][-1]["content"]) == pre["input"]
        assert "data/roads" not in str(pre["input"]) and "model_calls" not in str(pre["input"])
        task_manager.cleanup(tid)
        updated = delivery(client, tid)["result_review"]
        assert updated["origin"] == "ai" and updated["facts"] == first["facts"]
        assert updated["key"] != current["key"] and updated["question"] == explanation()["question"]
        assert client.get(url(tid) + "/workspace.zip").content == original
        assert decide(client, tid, current).status_code == 409
    assert updated["order"][1] == "limits"
    assert decide(client, tid, updated).status_code == 200
    assert explanation()["question"] in client.get(url(tid) + "/review.md").text
    assert len(account) == 2


@pytest.mark.parametrize("bad", [explanation(answer="5 分钟"), explanation(question="改成五分钟？"),
                                 explanation(order=["answer", "answer"]), explanation(question="实际距离是 4 公里吗？")])
def test_untrusted_text_cannot_change_the_answer_or_skip_verification(client, account, monkeypatch, bad):
    mock_replies(monkeypatch, account, [bad])
    tid = calculated(client)
    current = delivery(client, tid)["result_review"]
    prefix, args, pre = answer_request(client, tid, current)
    res = client.post(prefix, json={**args, "request_key": pre["request_key"], "confirm": True})
    assert res.status_code == 422
    assert delivery(client, tid)["result_review"]["origin"] == "local"
    assert client.get(url(tid)).json()["model_budget"]["known_tokens"] == 110 and len(account) == 1


def test_explanation_insight_stays_outside_evidence_and_never_replaces_it(client, account, monkeypatch):
    insight = "若通行时间随时段变化，静态路径需要按时段重新评估。"
    mock_replies(monkeypatch, account, [explanation(insight=insight)])
    tid = calculated(client)
    review = delivery(client, tid)["result_review"]
    prefix, args, pre = answer_request(client, tid, review)
    assert client.post(prefix, json={**args, "request_key": pre["request_key"], "confirm": True}).status_code == 200
    updated = delivery(client, tid)["result_review"]
    assert updated["insight"] == insight and insight not in str(updated["facts"])
    assert decide(client, tid, updated).status_code == 200
    report = client.get(url(tid) + "/review.md").text
    assert "AI 解读" in report and "未核验" in report and insight in report


def test_unknown_explanation_usage_preserves_results_but_stops_paid_requests(client, account, monkeypatch):
    async def fail(**kwargs):
        account.append(kwargs)
        raise TimeoutError

    from app.core.llm import llm
    monkeypatch.setattr(llm, "acompletion", fail)
    tid = calculated(client)
    review = delivery(client, tid)["result_review"]
    prefix, args, pre = answer_request(client, tid, review)
    assert client.post(prefix, json={**args, "request_key": pre["request_key"], "confirm": True}).status_code == 409
    task_manager.cleanup(tid)
    check = client.get(url(tid)).json()
    assert check["status"] == "completed" and check["model_budget"]["unsettled"]
    assert delivery(client, tid)["result_review"]["facts"] == review["facts"]
    assert client.post(url(tid) + "/usage/reconcile", json={"number": 1, "total_tokens": 75}).status_code == 200
    latest = delivery(client, tid)["result_review"]
    assert not answer_request(client, tid, latest)[2]["available"] and len(account) == 1
    assert decide(client, tid, latest).status_code == 200


@pytest.mark.parametrize("invalid,field", [
    (explanation(insight="未获批准的额外数字 67082"), "insight"),
    (explanation(question="未获批准的陈述。"), "question"),
    (explanation(order=["answer"]*5), "order"),
    (explanation(**{"未获批准的字段": "未获批准的内容"}), "extra"),
])
def test_invalid_reply_has_safe_actionable_reason_but_no_rejected_content(invalid, field, client, account, monkeypatch):
    mock_replies(monkeypatch, account, [invalid])
    tid = calculated(client)
    current = delivery(client, tid)["result_review"]
    prefix, args, pre = answer_request(client, tid, current)
    reply = client.post(prefix, json={**args, "request_key": pre["request_key"], "confirm": True})
    assert reply.status_code == 422
    assert field in reply.text and "未获批准" not in reply.text
    task_manager.cleanup(tid)
    stored = task_manager.get_task(tid)
    assert stored["explanation_status"] == "invalid"
    assert stored["review_issues"] == [{"number": 1, "stage": "explanation", "field": field}]
    assert "未获批准" not in json.dumps(stored, ensure_ascii=False)
    assert delivery(client, tid)["result_review"] == current
    assert len(account) == 1


def test_unsafe_duplicate_field_cannot_be_hidden_by_a_valid_last_value(client, account, monkeypatch):
    from app.core.llm import llm
    from test_guided_suggestion import respond

    async def provider(**kwargs):
        account.append(kwargs)
        return respond('{"insight":"改为 67082。",' + json.dumps(explanation(insight="请检查道路方向。"))[1:])

    monkeypatch.setattr(llm, "acompletion", provider)
    tid = calculated(client)
    current = delivery(client, tid)["result_review"]
    prefix, args, pre = answer_request(client, tid, current)
    reply = client.post(prefix, json={**args, "request_key": pre["request_key"], "confirm": True})
    assert reply.status_code == 422 and "JSON" in reply.text
    assert delivery(client, tid)["result_review"] == current
    assert len(account) == 1


@pytest.mark.parametrize("kind", ["integer", "regression"])
def test_full_example_text_maps_output_request_and_calculates_without_discarding_clauses(kind, client, account):
    from app.guidance.offline_examples import WORKBOOK
    from test_guided_api import upload

    text = ("变量 x 和 y 均为非负整数。最大化 x + 10y。\n须同时满足 x + 7y ≤ 17.5 和 x ≤ 3.5。\n求一组最优解和对应目标值。"
            if kind == "integer" else
            "附件 observations.xlsx 的工作表 observations 含有 11 对观测。x1 是自变量，y1 是响应变量。\n"
            "请用全部观测做带截距的一元线性回归，报告截距和斜率。")
    tid = create(client, text, review_requests=4)
    if kind == "regression":
        assert upload(client, tid, "observations.xlsx", WORKBOOK.read_bytes()).status_code == 200
    state = sheet(client, tid)
    assert state["plan"]["ready"] and state["draft"]["kind"] == kind
    assert all(item["status"] == "matched" for item in state["review"]["items"]), state["review"]
    assert any(item["field"] == "output" for item in state["review"]["items"])
    decision = consent(client, tid, state)
    assert decision.status_code == 200, decision.text
    assert run_task(client, tid)["data"]["status"] == "completed"
    current = delivery(client, tid)["result_review"]
    facts = current["facts"]
    if kind == "integer":
        assert "23" in facts["answer"] and "17.5" in facts["calculation"]
    else:
        assert "3.0000909091" in facts["answer"] and "0.5000909091" in facts["answer"]
        assert "11" in facts["method"] and "均方根误差" in facts["calculation"]
    assert decide(client, tid, current).status_code == 200
    assert client.get(url(tid) + "/review.md").status_code == 200
    assert not account


@pytest.mark.parametrize("request_text", [
    "附件 observations.xlsx 的工作表 observations 含有 12 对观测",
    "报告截距和斜率以及预测区间",
    "请用全部观测做带截距的一元线性回归但排除缺失值",
    "仅用前 5 对观测",
])
def test_output_clauses_never_suppress_wrong_rows_or_other_requests(request_text, client, account):
    from app.guidance.offline_examples import WORKBOOK
    from test_guided_api import upload

    tid = create(client, "x1 是自变量，y1 是响应变量。回归。" + request_text, review_requests=4)
    assert upload(client, tid, "observations.xlsx", WORKBOOK.read_bytes()).status_code == 200
    state = sheet(client, tid)
    assert any(item["status"] == "pending" and request_text in item["source"] for item in state["review"]["items"])
    assert consent(client, tid, state).status_code == 400
    assert not account
