"""Real workflow, real DeepSeek tool loop and solvers. The external provider alone is simulated."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api.routes import task_manager
from app.core.llm import llm
from app.core.llm.budget import reserve_tokens
from scripts.verify_workspace import verify_workspace
from test_formula_review import FORMULA, pending
from test_guided_api import account, client, run_task, sheet, sheet_url, token, url
from test_result_review import decide, delivery


OPS = ["data.read_excel_table", "regression.additive_formula"]


def reviewed(client):
    tid, state = pending(client)
    saved = client.put(sheet_url(tid), json={**token(state), "draft": FORMULA}).json()
    choice = dict(id=1, action="link", target="本版全部公式及取值条件", key=saved["review"]["key"])
    return tid, {**token(saved), "draft": saved["draft"], "resolutions": [choice], "plan_key": saved["plan"]["key"]}


def preview(client, tid, payload):
    response = client.post(sheet_url(tid)+"/execute/preview", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def approve(client, tid, payload, quote, **changes):
    data = {**payload, "request_key": quote["request_key"], "confirm": True, **changes}
    return client.post(sheet_url(tid)+"/execute", json=data)


def reply(arguments, *, name="run_python_plan", multiple=False, truncated=False, usage=315):
    call = dict(type="function", id="call_test", function=dict(name=name, arguments=arguments))
    message = {"role": "assistant", "content": "模型给出的答案是 982347，不可采信。"}
    if arguments is not None:
        message["tool_calls"] = [call, call] if multiple else [call]
    choice = SimpleNamespace(message=SimpleNamespace(model_dump=lambda **kw: message),
                             finish_reason="length" if truncated else "tool_calls" if arguments is not None else "stop")
    return SimpleNamespace(choices=[choice], usage={"total_tokens": usage} if usage else None)


def provider(monkeypatch, account, response):
    async def request(**kwargs):
        account.append(kwargs)
        return response
    monkeypatch.setattr(llm, "acompletion", request)


def test_tool_preview_is_bound_to_the_confirmed_scope_and_uses_the_existing_budget(client, account):
    tid, payload = reviewed(client)
    quote = preview(client, tid, payload)
    assert quote["available"] and quote["model"] == "deepseek/deepseek-flash"
    assert quote["destination"] == "https://api.deepseek.com"
    assert quote["input"]["operators"] == OPS and FORMULA["equations"] in quote["input"]["scope"]
    assert "DO_NOT_SEND" not in json.dumps(quote) and "signal,note" not in json.dumps(quote)
    assert not account and not sheet(client, tid)["confirmed"]
    for changes in [dict(confirm=False), dict(request_key="0"*64), dict(plan_key="0"*64),
                    dict(draft={**FORMULA, "grid": "1:3"}), dict(resolutions=[])]:
        assert approve(client, tid, payload, quote, **changes).status_code in (400, 409, 422)
    assert not account and not sheet(client, tid)["confirmed"]
    response = approve(client, tid, payload, quote)
    assert response.status_code == 200, response.text
    assert response.json()["confirmed"] and response.json()["agent_execution"]
    assert not account
    assert approve(client, tid, payload, quote).status_code == 409
    assert not (Path(task_manager.get_task(tid)["work_dir"])/"execution_manifest.json").exists()


def test_native_tool_call_is_what_runs_the_approved_graph_and_enters_the_verified_package(
        client, account, monkeypatch, tmp_path):
    tid, payload = reviewed(client)
    quote = preview(client, tid, payload)
    root = Path(task_manager.get_task(tid)["work_dir"])
    assert approve(client, tid, payload, quote).status_code == 200
    task_manager.cleanup(tid)
    assert sheet(client, tid)["agent_execution"]

    async def respond(**kwargs):
        account.append(kwargs)
        assert (root/"inputs/confirmed/decision.json").exists() and (root/"execution_plan.json").exists()
        assert not (root/"execution_manifest.json").exists()
        assert json.loads((root/"task_info.json").read_bytes())["model_calls"][-1]["status"] == "started"
        return reply(json.dumps(dict(operators=OPS)))
    monkeypatch.setattr(llm, "acompletion", respond)
    event = run_task(client, tid)
    assert event["data"]["status"] == "completed", event["data"].get("error_message")
    request, = account
    assert request["num_retries"] == 0 and request["api_base"] == quote["destination"]
    assert json.loads(request["messages"][-1]["content"]) == quote["input"]
    assert request["tools"] == quote["tools"]
    assert quote["reserved_tokens"] == reserve_tokens(request["messages"], request["tools"], request["max_tokens"])
    assert "DO_NOT_SEND" not in str(request["messages"])
    result = delivery(client, tid)
    assert result["formula"]["selected"] == 2 and "982347" not in str(result)
    trace = json.loads((root/"code/tool_call.json").read_bytes())
    assert trace == result["tool_call"]
    assert trace["name"] == "run_python_plan" and trace["arguments"] == {"operators": OPS}
    assert trace["status"] == "passed" and trace["nodes"] == ["read", "estimate"]
    assert trace["request_key"] == quote["request_key"]
    assert trace["number"] == 1 and trace["model"] == quote["model"]
    assert result["result_review"]["status"] == "pending"
    assert decide(client, tid, result["result_review"]).status_code == 200
    assert "run_python_plan" in client.get(url(tid)+"/review.md").text
    download = client.get(url(tid)+"/workspace.zip")
    assert download.status_code == 200
    path = tmp_path/"science.zip"
    path.write_bytes(download.content)
    proof = verify_workspace(path, expected_sha256=download.headers["X-Workspace-SHA256"])
    assert proof["passed"], proof
    assert proof["tool_call"] == trace
    assert client.get(url(tid)).json()["model_budget"]["known_tokens"] == 315
    assert len(account) == 1
    (root/"code/tool_call.json").write_text("{}", encoding="utf-8")
    for suffix in ("/delivery", "/review.md", "/workspace.zip"):
        assert client.get(url(tid)+suffix).status_code == 409


@pytest.mark.parametrize("arguments, options", [
    (None, {}), ("{}", {}), (json.dumps(dict(operators=OPS[::-1])), {}),
    (json.dumps(dict(operators=OPS, answer=999)), {}), (json.dumps(dict(operators=OPS)), {"name": "run_shell"}),
    (json.dumps(dict(operators=OPS)), {"multiple": True}), (json.dumps(dict(operators=OPS)), {"truncated": True}),
    ('{"operators":[],"operators":'+json.dumps(OPS)+'}', {}),
    (json.dumps(dict(operators=OPS)), {"usage": None}),
])
def test_no_direct_answer_changed_step_or_silent_fallback(client, account, monkeypatch, arguments, options):
    tid, payload = reviewed(client)
    assert approve(client, tid, payload, preview(client, tid, payload)).status_code == 200
    provider(monkeypatch, account, reply(arguments, **options))
    event = run_task(client, tid)
    assert event["data"]["status"] == "failed"
    assert "982347" not in str(event) and len(account) == 1
    task = task_manager.get_task(tid)
    assert task["model_budget"]["calls_total"] == 1
    assert task["model_budget"]["unknown_usage_calls"] == int("usage" in options)
    root = Path(task["work_dir"])
    assert not (root/"execution_manifest.json").exists()
    assert not (root/"result_registry.json").exists()
    assert not delivery(client, tid)["answers"]
    assert client.get(url(tid)+"/workspace.zip").status_code == 409
    assert client.get(url(tid)+"/review.md").status_code == 409


@pytest.mark.parametrize("kind,operations", [
    ("route", ["data.read_excel_table", "graph.shortest_path_max_flow"]),
    ("integer", ["optimization.milp"]),
    ("regression", ["data.read_excel_table", "regression.basis_least_squares"]),
])
def test_existing_plans_can_be_called_once_and_ledger_mutation_is_detected(kind, operations, client, account, monkeypatch):
    from app.guidance.offline_examples import WORKBOOK
    from test_guided_api import create, upload
    from test_review_plan import new_network

    if kind == "route":
        tid = new_network(client)
    elif kind == "integer":
        tid = create(client, "变量 x 和 y 均为非负整数。最大化 x + 10y。\n须同时满足 x + 7y ≤ 17.5 和 x ≤ 3.5。\n"
                             "求一组最优解和对应目标值。", review_requests=4)
    else:
        tid = create(client, "附件 observations.xlsx 的工作表 observations 含有 11 对观测。x1 是自变量，y1 是响应变量。\n"
                             "请用全部观测做带截距的一元线性回归，报告截距和斜率。", review_requests=4)
        assert upload(client, tid, "observations.xlsx", WORKBOOK.read_bytes()).status_code == 200
    state = sheet(client, tid)
    payload = {**token(state), "draft": state["draft"], "plan_key": state["plan"]["key"]}
    quote = preview(client, tid, payload)
    assert quote["input"]["operators"] == operations
    assert approve(client, tid, payload, quote).status_code == 200
    provider(monkeypatch, account, reply(json.dumps(dict(operators=operations))))
    for _ in range(2):
        event = run_task(client, tid)
        assert event["data"]["status"] == "completed", event
    result = delivery(client, tid)
    assert result["answers"] and len(account) == 1
    trace = result["tool_call"]
    assert trace["total_tokens"] == 315 and trace["reserved_tokens"] == quote["reserved_tokens"]
    assert len(trace["request_sha256"]) == len(trace["ledger_sha256"]) == 64
    assert len(trace["versions"]) == len(operations) and trace["versions"][0]
    row, = task_manager.get_task(tid)["model_calls"]
    task_manager.update_task_fields(tid, model_calls=[dict(row, total_tokens=316)])
    assert client.get(url(tid)+"/delivery").status_code == 409


@pytest.mark.parametrize("when", ["before", "waiting", "revoke", "budget"])
def test_source_is_checked_before_and_after_request(when, client, account, monkeypatch):
    tid, payload = reviewed(client)
    quote = preview(client, tid, payload)
    assert approve(client, tid, payload, quote).status_code == 200
    task = task_manager.get_task(tid)
    root = Path(task["work_dir"])
    data = root/"data/sample.csv"

    async def tamper(**kwargs):
        account.append(kwargs)
        data.write_bytes(data.read_bytes().replace(b"6.5", b"7.5"))
        return reply(json.dumps(dict(operators=OPS)))
    monkeypatch.setattr(llm, "acompletion", tamper)
    if when == "before":
        data.write_bytes(data.read_bytes().replace(b"6.5", b"7.5"))
    if when == "revoke":
        assert client.post(sheet_url(tid)+"/edit", json=token(sheet(client, tid))).status_code == 200
        assert approve(client, tid, payload, quote).status_code == 409
    if when == "budget":
        task_manager.update_task_fields(tid, model_budget=dict(task["model_budget"], max_calls=1))
    assert run_task(client, tid)["data"].get("status") != "completed"
    assert len(account) == int(when == "waiting")
    assert not (root/"execution_manifest.json").exists()
    assert not (root/"code/tool_call.json").exists()


def test_harness_must_obtain_a_valid_provider_call_first(client, account, monkeypatch):
    from app.guidance import calculation_tools
    tid, payload = reviewed(client)
    assert approve(client, tid, payload, preview(client, tid, payload)).status_code == 200

    async def tool_without_provider(**kwargs):
        kwargs["execute_tool"]("run_python_plan", {"operators": OPS})
    monkeypatch.setattr(calculation_tools, "run_math_turn", tool_without_provider)
    assert run_task(client, tid)["data"]["status"] == "failed"
    assert not account
    assert not (Path(task_manager.get_task(tid)["work_dir"])/"execution_manifest.json").exists()


def test_cancel_inflight_preserves_unknown_usage_without_restarting(client, account, monkeypatch):
    import threading
    entered = threading.Event()
    tid, payload = reviewed(client)
    assert approve(client, tid, payload, preview(client, tid, payload)).status_code == 200

    async def hold(**kwargs):
        account.append(kwargs)
        entered.set()
        await asyncio.sleep(30)
    monkeypatch.setattr(llm, "acompletion", hold)
    with client.websocket_connect("/ws/"+tid) as stream:
        assert entered.wait(10)
        assert client.delete(url(tid)).status_code == 200
        for _ in range(100):
            if stream.receive_json()["type"] == "cancelled":
                break
    assert run_task(client, tid)["type"] == "cancelled"
    task = task_manager.get_task(tid)
    assert len(account) == 1 and task["model_calls"][0]["status"] == "interrupted"
    assert task["model_budget"]["unknown_usage_calls"] == 1
    assert not (Path(task["work_dir"])/"execution_manifest.json").exists()
    assert client.post(url(tid)+"/remodel", json={}).status_code == 409
    assert client.post(url(tid)+"/usage/reconcile", json={"number": 1, "total_tokens": 72}).status_code == 200
    assert run_task(client, tid)["type"] == "cancelled" and len(account) == 1


def test_revoked_preview_cannot_authorize_identical_new_revision(client, account):
    tid, payload = reviewed(client)
    quote = preview(client, tid, payload)
    assert approve(client, tid, payload, quote).status_code == 200
    revised = client.post(sheet_url(tid)+"/edit", json=token(sheet(client, tid))).json()
    fresh = {**payload, **token(revised)}
    assert approve(client, tid, fresh, quote).status_code == 409
    assert not sheet(client, tid)["confirmed"] and not account


def test_reservation_overrun_blocks_tool_even_when_arguments_match(client, account, monkeypatch):
    tid, payload = reviewed(client)
    quote = preview(client, tid, payload)
    assert approve(client, tid, payload, quote).status_code == 200
    provider(monkeypatch, account, reply(json.dumps(dict(operators=OPS)), usage=quote["reserved_tokens"]+1))
    event = run_task(client, tid)
    assert event["data"]["error_code"] == "MODEL_RESERVATION_EXCEEDED"
    assert len(account) == 1
    assert not (Path(task_manager.get_task(tid)["work_dir"])/"execution_manifest.json").exists()
