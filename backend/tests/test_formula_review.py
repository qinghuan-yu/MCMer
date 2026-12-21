"""Formula edits, model suggestions and disclosures on the same reviewed task."""
import json
from pathlib import Path

import pytest

from app.api.routes import task_manager
from app.core.llm import llm
from test_guided_api import account, client, create, run_task, sheet, sheet_url, token, upload, url
from test_guided_suggestion import respond
from test_review_plan import consent, mock_replies, preview, propose, send


FORMULA = dict(kind="formula", filename="sample.csv", sheet="", x="time", y="signal",
               equations="底值@1 = 2+0.5*t\n增量 = a+b*t+c*max(t-k,0)",
               grid="1:4", bounds="b>=0,c<=0", points="0,3")
QUESTION = "按给定的底值和折线模型计算全表。"


def pending(client):
    tid = create(client, QUESTION, review_requests=3)
    data = b"time,signal,note\n0,6.5,DO_NOT_SEND\n1,8,x\n2,9.5,x\n3,9,x\n4,8.5,x\n5,8,x\n"
    assert upload(client, tid, FORMULA["filename"], data).status_code == 200
    return tid, sheet(client, tid)


@pytest.mark.parametrize("update, reason", [
    ({}, ""), ({"equations": "甲=a*b*t"}, "线性"), ({"grid": ""}, "候选"),
    ({"points": "5"}, "外推"), ({"y": "note"}, "数值"), ({"bounds": "m<=1"}, "界"),
])
def test_formula_preview_checks_the_actual_scope_without_saving_or_calculating(client, account, update, reason):
    tid, before = pending(client)
    draft = {**FORMULA, **update}
    response = client.post(sheet_url(tid) + "/review", json={**token(before), "draft": draft})
    assert response.status_code == 200, response.text
    review = response.json()
    checked = review["formula_preview"]
    assert checked["ready"] == (not reason)
    assert reason in checked["reason"]
    assert draft["equations"] in checked["scope"] and draft["points"] in checked["scope"]
    assert all(row["status"] == "pending" for row in review["items"])
    assert sheet(client, tid) == before
    assert not (Path(task_manager.get_task(tid)["work_dir"]) / "execution_manifest.json").exists()
    assert not account


def test_manual_formula_is_disclosed_before_request_and_never_confused_with_a_line(client, account, monkeypatch):
    tid, initial = pending(client)
    saved = client.put(sheet_url(tid), json={**token(initial), "draft": FORMULA}).json()
    assert saved["plan"]["ready"] and saved["plan"]["origin"] == "local"
    external = preview(client, tid, saved)
    assert external["input"]["previous"]["draft"] == FORMULA
    assert "DO_NOT_SEND" not in json.dumps(external)
    assert not account
    mock_replies(monkeypatch, account, [propose(FORMULA, understanding="核对底值与转折时间。", method="分段拟合")])
    suggested = send(client, tid, saved, external)
    assert suggested.status_code == 200, suggested.text
    state = suggested.json()
    instruction, actual = account[0]["messages"]
    assert json.loads(actual["content"]) == external["input"]
    for part in ('"kind":"formula"', "bounds", "points", "grid", "max(", "pulse(", "window(", "延迟", "无权"):
        assert part in instruction["content"]
    assert state["draft"] == FORMULA and state["plan"]["origin"] == "ai"
    assert not state["confirmed"] and state["plan"]["key"] != saved["plan"]["key"]
    assert consent(client, tid, state, plan_key=saved["plan"]["key"]).status_code == 409
    assert consent(client, tid, state).status_code == 400
    choice = dict(id=1, action="link", target="本版全部公式及取值条件", key=state["review"]["key"])
    assert consent(client, tid, state, resolutions=[choice]).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    result = client.get(url(tid) + "/delivery").json()
    assert result["formula"]["selected"] == 2
    assert result["result_review"]["status"] == "pending" and len(account) == 1


def test_unidentifiable_branches_give_an_actionable_reason_and_no_review(client, account):
    tid, state = pending(client)
    draft = dict(FORMULA, equations="甲=a+b*t\n乙=c+d*t", grid="", bounds="")
    saved = client.put(sheet_url(tid), json={**token(state), "draft": draft}).json()
    choice = dict(id=1, action="link", target="本版全部公式及取值条件", key=saved["review"]["key"])
    assert consent(client, tid, saved, resolutions=[choice]).status_code == 200
    assert run_task(client, tid)["data"]["status"] != "completed"
    result = client.get(url(tid) + "/delivery").json()
    assert result["answers"] == [] and not result.get("result_review") and "formula" not in result
    message, = result["missing"]
    assert "辨识" in message and "调整条件重算" in message
    assert "ValueError" not in message and "confirmed" not in message
    assert client.get(url(tid) + "/review.md").status_code == 409
    assert not account


def test_discussion_only_reply_keeps_the_teams_formula_but_never_reuses_approval(client, account, monkeypatch):
    tid, state = pending(client)
    saved = client.put(sheet_url(tid), json={**token(state), "draft": FORMULA}).json()
    first = saved["review"]
    choice = dict(id=1, action="link", target="本版全部公式及取值条件", key=first["key"])
    saved = client.put(sheet_url(tid), json={**token(saved), "draft": FORMULA, "resolutions": [choice]}).json()
    mock_replies(monkeypatch, account, [propose(None, questions=["希望改用哪一种新的标定方法？"])])
    response = send(client, tid, saved, preview(client, tid, saved, "讨论替代标定方案。"))
    assert response.status_code == 200
    task_manager.cleanup(tid)
    current = sheet(client, tid)
    assert current["plan"]["draft"] is None and not current["plan"]["ready"]
    assert current["draft"] == FORMULA and current["resolutions"] == []
    assert consent(client, tid, current).status_code == 400
    restored = client.put(sheet_url(tid), json={**token(current), "draft": FORMULA}).json()
    assert restored["plan"]["origin"] == "local" and restored["plan"]["ready"]
    assert consent(client, tid, restored).status_code == 400
    assert consent(client, tid, restored, resolutions=[choice]).status_code == 200
    assert len(account) == 1


def test_truncated_response_cannot_replace_a_saved_plan_even_when_json_parses(client, account, monkeypatch):
    tid, state = pending(client)

    async def provider(**kwargs):
        account.append(kwargs)
        response = respond(json.dumps(propose(FORMULA), ensure_ascii=False))
        response.choices[0].finish_reason = "length"
        return response

    monkeypatch.setattr(llm, "acompletion", provider)
    result = send(client, tid, state, preview(client, tid, state))
    assert result.status_code == 422 and "输出上限" in result.text
    assert sheet(client, tid)["plan"] == state["plan"]
    assert client.get(url(tid)).json()["model_budget"]["calls_total"] == len(account) == 1
