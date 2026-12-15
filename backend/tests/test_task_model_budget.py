"""Simulated provider responses at the last async boundary. No API account is used."""
import asyncio
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from zipfile import ZipFile
from io import BytesIO

import pytest

from app.api import routes
from app.config.setting import settings
from app.core import workflow
from app.core.llm import llm
from app.guidance import workflow as guidance
from app.services.config_manager import config_manager
from test_guidance_text_entry import client, run_task


FLASH = "deepseek/deepseek-flash"


@pytest.fixture
def account(client, monkeypatch):
    monkeypatch.setattr(config_manager, "_config", {
        "DEFAULT_MODEL": FLASH, "OPENAI_BASE_URL": "https://api.deepseek.com",
        "DEEPSEEK_API_KEY": "fixture-only-do-not-log",
    })
    for key, value in {
        "MODEL_MAX_CALLS": 12, "MODEL_MAX_TOKENS": 250000, "MODEL_MAX_SECONDS": 720,
        "MODEL_MAX_CNY": 2, "MODEL_RATE_CNY_PER_MILLION": None,
    }.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    calls = []

    async def respond(**kwargs):
        calls.append(kwargs["model"])
        return SimpleNamespace(usage={"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100})

    monkeypatch.setattr(llm, "acompletion", respond)
    return calls


def create(client, **fields):
    response = client.post("/api/tasks", json={"question": "测试题面", **fields})
    assert response.status_code == 200, response.text
    return response.json()


def probe(monkeypatch, *, count=1, kind="guidance", output=100):
    async def run(task_id, task):
        for _ in range(count):
            model = llm.LLM(model=config_manager.get_effective_model("MODELER_MODEL"), max_tokens=output)
            await model.chat(history=[{"role": "user", "content": "private prompt"}],
                             tools=[{"name": "example", "description": "private tool"}])
        yield {"type": "result", "data": {"task_id": task_id, "status": "failed",
                                         "error_code": "PROBE_ENDED", "task_type": kind}}

    if kind == "polish":
        from app.polish import workflow as polish
        monkeypatch.setattr(polish, "run_polish_workflow", run)
    else:
        monkeypatch.setattr(workflow, "run_guidance_workflow", run)


def read_task(task):
    return json.loads((Path(task["work_dir"]) / "task_info.json").read_bytes())


def _clear_flash_key(monkeypatch):
    config_manager._config.pop("DEEPSEEK_API_KEY", None)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "")


def test_missing_credential_review_updates_without_recreating_task_or_disclosing_secrets(client, account, monkeypatch):
    _clear_flash_key(monkeypatch)
    probe(monkeypatch)
    task = create(client)
    url = "/api/tasks/" + task["task_id"]
    pending = client.get(url).json()["pending_inputs"]
    assert pending["missing_credentials"] == ["DEEPSEEK_API_KEY"]
    assert pending["destinations"] == ["api.deepseek.com"] and not pending["model_config_changed"]
    config_manager._config["DEEPSEEK_API_KEY"] = "fixture-test-only"
    before = client.get(url)
    assert before.json()["pending_inputs"]["missing_credentials"] == []
    assert "fixture-test-only" not in before.text and not account
    assert run_task(client, task["task_id"])["data"]["error_code"] == "PROBE_ENDED"
    assert len(account) == 1


@pytest.mark.parametrize("kind", ["guidance", "polish"])
def test_key_removed_after_preview_does_not_reserve_or_send(client, account, monkeypatch, kind):
    probe(monkeypatch, kind=kind)
    task = create(client, task_type=kind, paper_content="正文" if kind == "polish" else "")
    _clear_flash_key(monkeypatch)
    event = run_task(client, task["task_id"])
    assert not account
    assert event["data"]["error_code"] == "MODEL_KEY_MISSING" and "密钥" in event["data"]["error_message"]
    quota = read_task(task)["model_budget"]
    assert quota["calls_total"] == quota["unknown_usage_calls"] == 0 and not quota["unsettled"]


def test_route_changes_are_visible_by_host_only_before_outbound_approval(client, account, monkeypatch):
    before = create(client)
    config_manager._config["OPENAI_BASE_URL"] = "https://provider.invalid/private-token/path?key=private-token"
    current = create(client)
    old = client.get("/api/tasks/" + before["task_id"]).json()["pending_inputs"]
    assert old["model_config_changed"]
    new = client.get("/api/tasks/" + current["task_id"])
    assert "private-token" not in new.text
    assert new.json()["pending_inputs"]["destinations"] == ["provider.invalid"]
    assert not account


def test_deepseek_compatibility_does_not_reuse_an_unrelated_credential(client, account, monkeypatch):
    _clear_flash_key(monkeypatch)
    config_manager._config.update(DEFAULT_MODEL="openai/gpt-4.1", OPENAI_API_KEY="fixture-other-provider")
    model = llm.LLM(model="openai/gpt-4.1")
    assert model.model.startswith("deepseek/") and not model.api_key
    config_manager._config.update(OPENAI_BASE_URL="https://provider.invalid/deepseek.com")
    assert llm.LLM(model="openai/gpt-4.1").model == "openai/gpt-4.1"
    assert not account


def test_persist_before_dispatch_settle_and_share_between_clients(client, account, monkeypatch):
    probe(monkeypatch, count=2)
    task = create(client)
    quota = task["model_budget"]
    assert (quota["max_calls"], quota["max_tokens"], quota["max_seconds"]) == (12, 250000, 720)
    assert float(quota["max_cny"]) == 2 and float(quota["rate_cny_per_million"]) == 8
    original = llm.acompletion
    snapshots = []

    async def respond(**kwargs):
        snapshots.append(read_task(task))
        return await original(**kwargs)

    monkeypatch.setattr(llm, "acompletion", respond)
    event = run_task(client, task["task_id"])
    assert event["data"]["error_code"] == "PROBE_ENDED"
    assert account == [FLASH, FLASH]
    assert [v["model_budget"]["calls_total"] for v in snapshots] == [1, 2]
    assert all(v["model_calls"][-1]["status"] == "started" for v in snapshots)
    assert snapshots[-1]["model_calls"][0]["total_tokens"] == 100
    saved = read_task(task)
    assert saved["model_calls"][0]["reserved_tokens"] > 1124
    for secret in ["fixture-only-do-not-log", "private prompt", "private tool"]:
        assert secret not in str(saved)
    quota = client.get("/api/tasks/" + task["task_id"]).json()["model_budget"]
    assert quota["calls_total"] == 2 and quota["known_tokens"] == quota["charged_tokens"] == 200
    assert quota["unknown_usage_calls"] == 0
    assert float(quota["conservative_cny"]) == 0.0016


@pytest.mark.parametrize("field,limit,allowed,code", [
    ("MODEL_MAX_CALLS", 1, 1, "MODEL_CALL_LIMIT"),
    ("MODEL_MAX_TOKENS", 1125, 0, "MODEL_TOKEN_LIMIT"),
    ("MODEL_MAX_CNY", "0.008", 0, "MODEL_COST_LIMIT"),
])
@pytest.mark.parametrize("kind", ["guidance", "polish"])
def test_refuse_before_overspending_and_never_recharge_on_reconnect(
    client, account, monkeypatch, field, limit, allowed, code, kind,
):
    monkeypatch.setattr(settings, field, limit)
    probe(monkeypatch, count=2, kind=kind)
    task = create(client, task_type=kind, paper_content="稿件" if kind == "polish" else "")
    first = run_task(client, task["task_id"])
    assert first["data"]["error_code"] == code
    assert first["data"]["status"] == "failed" and "上限" in first["data"]["error_message"]
    assert run_task(client, task["task_id"]) == first
    assert len(account) == allowed
    assert read_task(task)["model_budget"]["calls_total"] == allowed


@pytest.mark.parametrize("usage,code", [
    (None, "MODEL_USAGE_UNKNOWN"), ({"total_tokens": True}, "MODEL_USAGE_UNKNOWN"),
    ({"total_tokens": 1, "completion_tokens": 5, "prompt_tokens": 3}, "MODEL_USAGE_UNKNOWN"),
    ({"total_tokens": 90000}, "MODEL_RESERVATION_EXCEEDED"),
])
def test_unreliable_usage_stops_even_when_pipeline_catches_transport_errors(
    client, account, monkeypatch, usage, code,
):
    monkeypatch.setattr(guidance, "LLM", llm.LLM)

    async def bad_response(**kwargs):
        account.append(1)
        return SimpleNamespace(usage=usage)

    monkeypatch.setattr(llm, "acompletion", bad_response)
    task = create(client)
    first = run_task(client, task["task_id"])
    assert first["data"]["error_code"] == code
    assert run_task(client, task["task_id"]) == first and account == [1]
    ledger = read_task(task)
    summary = ledger["model_budget"]
    assert summary["unknown_usage_calls"] == int(code == "MODEL_USAGE_UNKNOWN")
    assert summary["charged_tokens"] == (ledger["model_calls"][0]["reserved_tokens"]
                                         if code == "MODEL_USAGE_UNKNOWN" else 90000)


def test_provider_exception_is_private_and_not_retried(client, account, monkeypatch):
    probe(monkeypatch, count=2)

    async def timeout(**kwargs):
        account.append(1)
        raise asyncio.TimeoutError("secret-provider-details")

    monkeypatch.setattr(llm, "acompletion", timeout)
    task = create(client)
    event = run_task(client, task["task_id"])
    assert "secret-provider-details" not in str(event) + str(read_task(task))
    assert event["data"]["error_code"] == "MODEL_USAGE_UNKNOWN"
    assert account == [1]


def test_task_deadline_cancels_inflight_request_and_preserves_unknown_usage(client, account, monkeypatch):
    probe(monkeypatch)
    monkeypatch.setattr(settings, "MODEL_MAX_SECONDS", 1)

    async def slow(**kwargs):
        account.append(kwargs["timeout"])
        await asyncio.sleep(1.5)
        return SimpleNamespace(usage={"total_tokens": 10})

    monkeypatch.setattr(llm, "acompletion", slow)
    task = create(client)
    event = run_task(client, task["task_id"])
    assert event["data"]["error_code"] == "MODEL_TIME_LIMIT"
    assert len(account) == 1 and 0 < account[0] <= 1
    assert read_task(task)["model_budget"]["unknown_usage_calls"] == 1


def test_expired_task_timer_wins_over_an_early_clock_read_without_releasing_usage(client, account, monkeypatch):
    """The event loop may run a scheduled timer up to one clock resolution early."""
    from app.core.llm import budget

    probe(monkeypatch, count=2)
    monkeypatch.setattr(settings, "MODEL_MAX_SECONDS", 1)

    async def pending(**kwargs):
        account.append(kwargs["timeout"])
        deadline = budget.ACTIVE_BUDGET.get().deadline
        # Keep the real asyncio timer. Only the accounting code reads one tick before its deadline.
        monotonic = budget.time.monotonic
        monkeypatch.setattr(budget, "time", SimpleNamespace(monotonic=lambda: min(deadline - 0.01, monotonic())))
        await asyncio.Event().wait()

    monkeypatch.setattr(llm, "acompletion", pending)
    task = create(client)
    result = run_task(client, task["task_id"])
    ledger = read_task(task)
    assert len(account) == 1 and 0 < account[0] <= 1
    assert ledger["model_budget"]["unknown_usage_calls"] == 1
    assert ledger["model_budget"]["charged_tokens"] == ledger["model_calls"][0]["reserved_tokens"]
    assert result["data"]["error_code"] == "MODEL_TIME_LIMIT"


def test_a_stage_timeout_cannot_be_swallowed_as_a_success_with_unsettled_usage(client, account, monkeypatch):
    async def waiting(**kwargs):
        account.append(kwargs["model"])
        await asyncio.Event().wait()

    async def limited(task_id, task):
        try:
            await asyncio.wait_for(llm.LLM().chat(history=[]), timeout=0.1)
        except TimeoutError:
            # An inner stage has its own deadline and turns the timeout into a result.
            routes.task_manager.update_task_fields(task_id, status="completed")
            yield {"type": "result", "data": {"task_id": task_id, "status": "completed"}}

    monkeypatch.setattr(llm, "acompletion", waiting)
    monkeypatch.setattr(workflow, "run_guidance_workflow", limited)
    task = create(client)
    first = run_task(client, task["task_id"])
    assert account == [FLASH]
    assert first["data"]["status"] == "failed"
    assert first["data"]["error_code"] == "MODEL_USAGE_UNKNOWN"
    saved = read_task(task)
    assert saved["status"] == "failed" and saved["model_budget"]["unsettled"]["status"] == "interrupted"
    assert run_task(client, task["task_id"]) == first and account == [FLASH]


@pytest.mark.parametrize("mode", ["stream", "sync"])
def test_unsupported_transports_cannot_bypass_task_accounting(client, account, monkeypatch, mode):
    def direct(**kwargs):
        account.append(kwargs["model"])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="unused"))])

    async def run(task_id, task):
        model = llm.LLM()
        if mode == "sync":
            model.chat_sync([])
        else:
            async for _ in model.chat_stream([]):
                pass
        yield {"type": "result", "data": {"task_id": task_id, "status": "completed"}}

    monkeypatch.setattr(llm, "completion", direct)
    monkeypatch.setattr(workflow, "run_guidance_workflow", run)
    task = create(client)
    event = run_task(client, task["task_id"])
    assert not account
    assert event["data"]["error_code"] == "MODEL_USAGE_UNSUPPORTED"
    assert read_task(task)["model_budget"]["calls_total"] == 0


def test_history_offers_only_possible_actions_while_a_receipt_is_missing(client, account, monkeypatch):
    probe(monkeypatch)

    async def no_receipt(**kwargs):
        return SimpleNamespace(usage=None)

    monkeypatch.setattr(llm, "acompletion", no_receipt)
    task = create(client)
    task_id = task["task_id"]

    def history():
        return next(t for t in client.get("/api/history").json()["tasks"] if t["task_id"] == task_id)

    assert run_task(client, task_id)["data"]["error_code"] == "MODEL_USAGE_UNKNOWN"
    assert not history()["can_delete"] and history()["needs_reconciliation"]
    assert client.post(f"/api/tasks/{task_id}/usage/reconcile", json={"number": 1, "total_tokens": 5}).status_code == 200
    assert history()["can_delete"] and not history()["needs_reconciliation"]


def test_switching_provider_or_using_an_unpriced_endpoint_never_inherits_flash_price(
    client, account, monkeypatch,
):
    probe(monkeypatch)
    first = create(client)
    config_manager._config["OPENAI_BASE_URL"] = "https://provider.invalid"
    second = create(client)
    assert run_task(client, first["task_id"])["data"]["error_code"] == "MODEL_CONFIG_CHANGED"
    assert run_task(client, second["task_id"])["data"]["error_code"] == "MODEL_RATE_MISSING"
    assert not account
    monkeypatch.setattr(settings, "MODEL_RATE_CNY_PER_MILLION", 20)
    third = create(client)
    assert run_task(client, third["task_id"])["data"]["error_code"] == "PROBE_ENDED"
    assert float(read_task(third)["model_budget"]["conservative_cny"]) == 0.002


def test_offline_tasks_never_consume_a_paid_budget(client, account):
    task = client.post("/api/tasks", json={"offline_example": "integer"}).json()
    assert run_task(client, task["task_id"])["data"]["status"] == "completed"
    assert not account and not read_task(task).get("model_budget")
    assert task["offline_example"] == "integer"
    missing = client.post("/api/tasks", json={"offline_example": "missing"}).json()
    assert run_task(client, missing["task_id"])["data"]["status"] == "blocked"
    child = client.post("/api/tasks/" + missing["task_id"] + "/remodel", json={}).json()
    assert child["offline_example"] == "missing" and not child.get("model_budget")


def test_full_integer_workflow_accounts_for_the_harness_and_excludes_private_ledger(client, account, monkeypatch):
    from litellm import Usage
    from test_scipy_milp_guidance import QUESTION, ScriptedIntegerExample

    monkeypatch.setattr(guidance, "LLM", llm.LLM)
    names = [
        "GuidanceDecomposerStructure", "GuidanceDecomposerFacts", "GuidanceModeler",
        "GuidanceModeler", "GuidanceModelReviewer_integer_optimum",
    ]

    async def reply(messages, **kwargs):
        name = names[len(account)]
        account.append(name)
        response = await ScriptedIntegerExample().chat(agent_name=name, history=messages, **kwargs)
        response.usage = Usage(prompt_tokens=500, completion_tokens=70, total_tokens=570)
        return response

    monkeypatch.setattr(llm, "acompletion", reply)
    task = create(client, question=QUESTION.read_text(encoding="utf-8"))
    task_id = task["task_id"]
    event = run_task(client, task_id)
    assert event["data"]["status"] == "completed", (event, account)
    assert run_task(client, task_id) == event and account == names
    url = "/api/tasks/" + task_id
    summary = client.get(url).json()["model_budget"]
    assert summary["calls_total"] == 5 and summary["known_tokens"] == 2850
    assert client.get(url + "/messages").json()["model_budget"] == summary
    assert float(summary["conservative_cny"]) == 0.0228
    with ZipFile(BytesIO(client.get(url + "/workspace.zip").content)) as archive:
        assert not any("task_info" in name or "model_calls" in name for name in archive.namelist())
        assert all(b"fixture-only-do-not-log" not in archive.read(name) for name in archive.namelist())


def test_cancellation_keeps_the_unsettled_reservation_and_blocks_unreviewed_retry(client, account, monkeypatch):
    probe(monkeypatch)
    entered = threading.Event()

    async def wait(**kwargs):
        account.append(1)
        entered.set()
        await asyncio.sleep(10)

    monkeypatch.setattr(llm, "acompletion", wait)
    task = create(client)
    task_id = task["task_id"]
    url = "/api/tasks/" + task_id
    with client.websocket_connect("/ws/" + task_id) as stream:
        assert entered.wait(3)
        assert client.post(url + "/usage/reconcile", json={"number": 1, "total_tokens": 0}).status_code == 409
        assert client.delete(url).status_code == 200
        assert stream.receive_json()["type"] == "cancelled"
    assert run_task(client, task_id)["type"] == "cancelled"
    assert read_task(task)["model_calls"][0]["status"] == "interrupted"
    assert client.get(url).json()["model_budget"]["unknown_usage_calls"] == 1
    assert client.post(url + "/remodel", json={}).status_code == 409
    assert account == [1]


@pytest.mark.parametrize("interrupted,amount", [(False, 0), (True, 3205)])
def test_settle_only_against_an_explicit_bill_and_never_edit_original_request(
    client, account, monkeypatch, interrupted, amount,
):
    probe(monkeypatch)

    async def no_usage(**kwargs):
        account.append(1)
        return SimpleNamespace(usage=None)

    monkeypatch.setattr(llm, "acompletion", no_usage)
    task = create(client)
    task_id = task["task_id"]
    url = "/api/tasks/" + task_id
    assert run_task(client, task_id)["data"]["error_code"] == "MODEL_USAGE_UNKNOWN"
    if interrupted:
        original = read_task(task)["model_calls"][0]
        routes.task_manager.update_task_fields(task_id, status="running", model_calls=[{**original, "status": "started"}])
        routes.task_manager.cleanup(task_id)
    pending = client.get(url).json()
    assert pending["status"] == "failed"
    assert pending["model_budget"]["unsettled"]["number"] == 1
    assert pending["model_budget"]["unsettled"]["model"] == FLASH
    before = read_task(task)["model_calls"]
    assert client.post(url + "/remodel", json={}).status_code == 409
    assert client.delete("/api/history/" + task_id).status_code == 409
    reconcile = url + "/usage/reconcile"
    for invalid in [True, -1, 1.5, "2", None]:
        assert client.post(reconcile, json={"number": 1, "total_tokens": invalid}).status_code == 422
    assert client.post(reconcile, json={"number": 2, "total_tokens": amount}).status_code == 409
    receipt = {"number": 1, "total_tokens": amount}
    assert client.post(reconcile, json=receipt).status_code == 200
    assert client.post(reconcile, json=receipt).status_code == 409
    saved = read_task(task)
    assert saved["model_calls"] == before
    summary = saved["model_budget"]
    assert summary["reconciliation"]["source"] == "user"
    assert summary["unknown_usage_calls"] == 1 and summary["known_tokens"] == 0
    assert summary["charged_tokens"] == amount and not summary.get("unsettled")
    assert client.get(url).json()["model_budget"] == summary
    assert run_task(client, task_id)["data"]["status"] == "failed"
    child = client.post(url + "/remodel", json={})
    assert child.status_code == 200, child.text
    assert child.json()["status"] == "pending" and child.json()["model_budget"]["calls_total"] == 0
    assert account == [1]


def test_old_pending_task_acquires_budget_on_open_without_a_request(client, account):
    task = create(client)
    task_id = task["task_id"]
    data = read_task(task)
    data.pop("model_budget")
    routes.task_manager._save_task_info(task_id, data)
    routes.task_manager.cleanup(task_id)
    reloaded = client.get("/api/tasks/" + task_id).json()
    assert reloaded["model_budget"]["max_calls"] == 12
    assert reloaded["status"] == "pending" and account == []
