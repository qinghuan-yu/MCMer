"""Exercise the single optional request at the last async boundary. No external API."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from app.api.routes import task_manager
from app.config.setting import settings
from app.core.llm import llm
from app.guidance.offline_examples import INTEGER
from app.services.config_manager import config_manager
from test_guidance_text_entry import client, run_task
from test_task_model_budget import account, _clear_flash_key, FLASH
from test_guided_api import confirm, create, url, sheet, sheet_url, token, upload


def respond(text, usage=110):
    return SimpleNamespace(usage={"total_tokens": usage},
                           choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


def suggest(client, tid, state, **kwargs):
    return client.post(sheet_url(tid) + "/suggest", json={**token(state), "confirm": True, **kwargs})


def test_opt_in_sends_only_approved_question_and_headers_once_and_preserves_edits(client, account, monkeypatch):
    config_manager._config.update(MODELER_MODEL="openai/not-used")
    text = "请用这组观测拟合直线"
    tid = create(client, text)
    upload(client, tid, body=b"temp,height\n1,987654321\n2,3\n")
    upload(client, tid, name="private.txt", body=b"DO NOT SEND")
    state = sheet(client, tid)
    assert state["ai"]["available"] and state["ai"]["status"] == "unused"
    policy = client.get(url(tid)).json()["model_budget"]
    assert policy["max_calls"] == 1 and policy["models"] == [FLASH]
    draft = {**state["draft"], "x": "height", "y": "temp"}
    prior = client.put(sheet_url(tid), json={**token(state), "draft": draft}).json()
    proposed = {**draft, "x": "temp", "y": "height"}
    root = Path(task_manager.get_task(tid)["work_dir"])

    async def provider(**kwargs):
        stored = json.loads((root / "task_info.json").read_bytes())
        assert stored["model_calls"][0]["status"] == "started" and stored["suggestion_status"] == "running"
        account.append(kwargs)
        return respond(json.dumps(proposed))

    monkeypatch.setattr(llm, "acompletion", provider)
    assert suggest(client, tid, prior, confirm=False).status_code == 422
    assert suggest(client, tid, state).status_code == 409
    assert not account
    task_manager.cleanup(tid)
    reply = suggest(client, tid, prior)
    assert reply.status_code == 200, reply.text
    after = reply.json()
    assert after["suggestion"] == proposed and after["draft"] == draft and after["origin"] == "ai"
    assert not after["confirmed"] and after["ai"]["status"] == "returned"
    request, = account
    assert "tools" not in request and request["num_retries"] == 0
    body = json.loads(request["messages"][-1]["content"])
    assert body == {"question": text, "tables": [
        {"filename": "a.csv", "sheet": "", "columns": ["temp", "height"], "count": 2}]}
    for private in ("private.txt", "DO NOT SEND", "987654321", str(root), "fixture-only"):
        assert private not in str(request["messages"])
    assert suggest(client, tid, after).status_code == 409
    assert confirm(client, tid, after, draft=proposed).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    receipt = client.get(url(tid) + "/delivery").json()["confirmation"]
    assert receipt["origin"] == "ai" and not receipt["edited"]
    summary = client.get(url(tid)).json()["model_budget"]
    assert summary["calls_total"] == 1 and summary["known_tokens"] == 110 and len(account) == 1


@pytest.mark.parametrize("change", ["no-key", "new-route", "custom", "token-limit", "locked"])
def test_preflight_without_approval_or_budget_never_calls_provider(client, account, monkeypatch, change):
    if change == "token-limit":
        monkeypatch.setattr(settings, "MODEL_MAX_TOKENS", 5)
    if change == "custom":
        config_manager._config["OPENAI_BASE_URL"] = "https://other.invalid"
    tid = create(client)
    if change == "no-key":
        _clear_flash_key(monkeypatch)
    elif change == "new-route":
        config_manager._config["OPENAI_BASE_URL"] = "https://other.invalid"
    elif change == "locked":
        assert confirm(client, tid, sheet(client, tid)).status_code == 200
    state = sheet(client, tid)
    assert not state["ai"]["available"] and state["ai"]["reason"]
    assert suggest(client, tid, state).status_code == 409
    assert not account
    if change != "locked":
        assert confirm(client, tid, state).status_code == 200


@pytest.mark.parametrize("issue", ["bad-json", "extra-fields", "unknown", "overspend", "transport"])
def test_no_retry_and_unsafe_or_unknown_reply_never_starts_execution(client, account, monkeypatch, issue):
    tid = create(client)
    initial = sheet(client, tid)

    async def provider(**kwargs):
        account.append(True)
        if issue == "transport":
            raise RuntimeError("sensitive-network-details")
        if issue == "unknown":
            return respond("{}", None)
        if issue == "overspend":
            return respond("{}", 99999999)
        return respond("oops" if issue == "bad-json" else json.dumps({**initial["draft"], "code": "never"}))

    monkeypatch.setattr(llm, "acompletion", provider)
    result = suggest(client, tid, initial)
    assert "sensitive-network-details" not in result.text
    task = client.get(url(tid)).json()
    if issue in {"bad-json", "extra-fields"}:
        assert result.status_code == 200
        after = sheet(client, tid)
        assert after["ai"]["status"] == "invalid" and not after["ai"]["available"]
        assert after["origin"] == "local" and after["draft"] == initial["draft"]
        assert suggest(client, tid, after).status_code == 409
        assert confirm(client, tid, after).status_code == 200
    else:
        assert result.status_code == 409 and task["status"] == "failed"
        assert task["model_budget"]["calls_total"] == 1
        if issue != "overspend":
            assert task["model_budget"]["unsettled"]["number"] == 1
            assert client.post(url(tid) + "/remodel", json={}).status_code == 409
            assert client.post(url(tid) + "/usage/reconcile", json={"number": 1, "total_tokens": 61}).status_code == 200
        assert client.post(url(tid) + "/remodel", json={}).status_code == 200
    assert not task["auto_started"] and len(account) == 1


def test_duplicate_send_upload_start_and_delete_are_excluded_during_suggestion_and_cancel_is_recorded(client, account, monkeypatch):
    tid = create(client)
    state = sheet(client, tid)
    started = Event()

    async def provider(**kwargs):
        account.append(True)
        started.set()
        await asyncio.sleep(10)
        return respond("{}")

    monkeypatch.setattr(llm, "acompletion", provider)
    with ThreadPoolExecutor(1) as executor:
        future = executor.submit(suggest, client, tid, state)
        assert started.wait(timeout=3)
        current = sheet(client, tid)
        assert current["ai"]["status"] == "running"
        assert suggest(client, tid, current).status_code == 409
        assert upload(client, tid).status_code == 409
        assert confirm(client, tid, current).status_code == 409
        assert client.delete("/api/history/" + tid).status_code == 400
        assert run_task(client, tid)["type"] == "error"
        assert client.delete(url(tid)).status_code == 200
        assert future.result(timeout=3).status_code == 409
    task = client.get(url(tid)).json()
    assert task["status"] == "cancelled" and task["model_budget"]["unsettled"]
    assert len(account) == 1


def test_suggestion_interrupted_by_restart_stays_failed_and_will_not_resume(client, account):
    tid = create(client, INTEGER)
    initial = sheet(client, tid)
    task_manager.update_task_fields(tid, suggestion_status="running")
    task_manager.cleanup(tid)
    assert client.get(url(tid)).json()["status"] == "failed"
    assert suggest(client, tid, initial).status_code == 409 and not account


def test_consent_does_not_cover_changed_supplement_text(client, account, monkeypatch):
    tid = create(client)
    prior = sheet(client, tid)

    async def provider(**kwargs):
        account.append(True)
        return respond("{}")

    monkeypatch.setattr(llm, "acompletion", provider)
    task_manager.update_task_fields(tid, question="后加的补充要求需要重新确认。")
    assert prior["question"] != sheet(client, tid)["question"]
    assert suggest(client, tid, prior).status_code == 409
    assert confirm(client, tid, prior).status_code == 409
    assert not account and not client.get(url(tid)).json()["model_budget"]["calls_total"]


def test_request_uses_the_approved_text_even_if_metadata_changes_after_claim(client, account, monkeypatch):
    tid = create(client)
    prior = sheet(client, tid)
    original = task_manager.claim_suggestion

    def changed(task_id, task):
        original(task_id, task)
        task["question"] = "不同的文字不得发送"

    async def provider(**kwargs):
        account.append(json.loads(kwargs["messages"][-1]["content"])["question"])
        return respond("{}")

    monkeypatch.setattr(task_manager, "claim_suggestion", changed)
    monkeypatch.setattr(llm, "acompletion", provider)
    result = suggest(client, tid, prior)
    assert account in ([], [prior["question"]])
    assert result.status_code == 409
