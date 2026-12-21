"""The user and the agent share the same approved graph, source material, numerical checks and report."""
import json
from pathlib import Path
from hashlib import sha256
from zipfile import ZipFile

import pytest

from app.api.routes import task_manager
from scripts.verify_workspace import verify_workspace
from test_calculation_tools import approve, preview as tool_preview, provider, reply
from test_guided_api import account, client, confirm, create, run_task, sheet, sheet_url, token, upload, url
from test_numpy_steps import CODE, COLUMNS, OP, OUTPUTS
from test_result_review import answer_request, decide, delivery, explanation
from test_review_plan import mock_replies, preview, propose, send


QUESTION = "根据电压与电流计算功率，按时间用梯形法积分得到电能和电荷量，报告峰值功率和按时长加权的平均功率。"
DATA = "时间,电压,电流,备注\n0,2,1,DO_NOT_SEND\n1,4,1,隐私\n3,3,2,私密\n6,2,2,仅本地\n"
DRAFT = dict(kind="numpy", filename="电路.csv", sheet="",
             bindings=[dict(name=k, column=v) for k, v in zip("tui", ("时间", "电压", "电流"), strict=True)],
             code=CODE, outputs=OUTPUTS)
OPS = ["data.read_excel_table", OP]


def pending(client, *, data=DATA, name=DRAFT["filename"], text=QUESTION):
    tid = create(client, text, review_requests=4)
    assert upload(client, tid, name, data.encode() if isinstance(data, str) else data).status_code == 200
    return tid, sheet(client, tid)


def save(client, tid, state, draft=DRAFT):
    res = client.put(sheet_url(tid), json={**token(state), "draft": draft})
    assert res.status_code == 200, res.text
    return res.json()


def approval(state):
    review = state["review"]
    assert review["items"] and all(item["status"] == "pending" for item in review["items"])
    return {**token(state), "draft": state["draft"], "plan_key": state["plan"]["key"],
            "resolutions": [{"id": item["id"], "action": "link", "target": "本版科学计算步骤和输出", "key": review["key"]}
                            for item in review["items"]]}


def authorize(client, tid, state):
    body = approval(state)
    response = client.post(sheet_url(tid)+"/confirm", json={**body, "confirm": True})
    assert response.status_code == 200, response.text
    return response.json()


def assert_package(client, tid, tmp_path, *, via_agent):
    result = delivery(client, tid)
    assert result["answers"] == ["energy_J = 28", "charge_C = 10", "peak_W = 6", "avg_W = 4.666666666666667"]
    assert result["science"]["columns"] == COLUMNS
    assert result["science"]["steps"][0]["value"] == [2, 4, 6, 4]
    assert bool(result.get("tool_call")) == via_agent
    current = result["result_review"]
    assert current["status"] == "pending" and "电压" in current["facts"]["method"]
    assert "power = u * i" in current["facts"]["calculation"]
    assert "原表" in current["facts"]["verification"]
    document = url(tid) + "/calculation.md"
    assert client.get(document + "?key=" + "0"*64).status_code == 409
    report = client.get(document, params={"key": current["key"]})
    assert report.status_code == 200, report.text
    assert 'filename="calculation.md"' in report.headers["content-disposition"]
    assert report.headers["cache-control"] == "no-store"
    assert client.get(url(tid)+"/review.md").status_code == 409
    assert "已采纳" not in report.text and "采纳版本" not in report.text and "DO_NOT_SEND" not in report.text
    for phrase in ["# 计算报告", "待复核", "power = u * i", "energy_J = 28", "avg_W = 4.666666666666667",
                   sha256(DATA.encode()).hexdigest(), "calculate → science.numpy_steps v1.0.0", "scripts.verify_workspace",
                   result["plan"]["key"], current["key"], "原始题目", "核验依据", "适用范围"]:
        assert phrase in report.text
    if via_agent:
        assert "run_python_plan" in report.text and result["tool_call"]["request_sha256"] in report.text
        assert "AI 解读与复核提示（未核验）" in report.text
    else:
        assert "run_python_plan" not in report.text and "本机直接执行" in report.text
    before = report.text
    download = client.get(url(tid)+"/workspace.zip")
    assert download.status_code == 200, download.text[:300] if download.status_code != 200 else ""
    path = tmp_path/"steps.zip"
    path.write_bytes(download.content)
    with ZipFile(path) as package:
        assert package.read("code/numpy_steps.py.txt").decode() == CODE+"\n"
        report = package.read("guidance.md").decode()
        assert "energy_J" in report and "28" in report and "NumPy" in report
        plan = json.loads(package.read("execution_plan.json"))
        assert [n["operator_id"] for n in plan["graph"]["nodes"]] == OPS
        assert plan["graph"]["nodes"][0]["parameters"]["columns"] == ["时间", "电压", "电流"]
        assert "DO_NOT_SEND" not in str(result)
        runtime = json.loads(package.read("workspace_runtime.json"))
        assert all(f"{name} {runtime[name]}" in before for name in ("python", "numpy", "scipy"))
    receipt = verify_workspace(path, expected_sha256=download.headers["X-Workspace-SHA256"])
    assert receipt["passed"], receipt
    proof, = receipt["calculations"]
    assert proof["outputs"] == dict(zip(OUTPUTS, [28, 10, 6, 28/6], strict=True))
    assert proof["values_checked"] == 8 and proof["step_count"] == 5
    assert bool(receipt.get("tool_call")) == via_agent
    assert decide(client, tid, current).status_code == 200
    assert "已采纳" in client.get(document).text
    review = client.get(url(tid)+"/review.md").text
    assert "energy_J = 28" in review and "power = u * i" in review and "numpy_steps.py.txt" in review
    assert client.get(url(tid)+"/workspace.zip").content == download.content


def test_manual_multicolumn_steps_reach_registration_and_human_review(client, account, tmp_path):
    tid, initial = pending(client)
    state = save(client, tid, initial)
    assert state["plan"]["ready"] and CODE in state["plan"]["scope"]
    root = Path(task_manager.get_task(tid)["work_dir"])
    assert confirm(client, tid, state, plan_key=state["plan"]["key"]).status_code == 400
    assert not (root/"code/numpy_steps.py.txt").exists()
    authorize(client, tid, state)
    event = run_task(client, tid)
    assert event["data"]["status"] == "completed", event["data"]
    assert_package(client, tid, tmp_path, via_agent=False)
    assert not account
    (root/"code/numpy_steps.py.txt").write_text("energy_J = 9823", encoding="utf-8")
    for suffix in ("/delivery", "/workspace.zip", "/review.md", "/calculation.md"):
        assert client.get(url(tid)+suffix).status_code == 409


def test_ai_can_propose_then_call_numpy_but_cannot_receive_table_rows_or_set_results(
        client, account, monkeypatch, tmp_path):
    tid, initial = pending(client)
    pre = preview(client, tid, initial)
    mock_replies(monkeypatch, account, [propose(DRAFT, method="依照真实采样间隔做数值积分。")])
    response = send(client, tid, initial, pre)
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["plan"]["origin"] == "ai" and state["plan"]["ready"]
    assert '"kind":"numpy"' in account[0]["messages"][0]["content"]
    assert len(account) == 1 and not state["confirmed"]
    scope = approval(state)
    quote = tool_preview(client, tid, scope)
    assert quote["input"]["operators"] == OPS and CODE in quote["input"]["scope"]
    assert approve(client, tid, scope, quote).status_code == 200
    provider(monkeypatch, account, reply(json.dumps({"operators": OPS})))
    event = run_task(client, tid)
    assert event["data"]["status"] == "completed", event["data"]
    result = delivery(client, tid)
    assert result["tool_call"]["number"] == 2
    prefix, args, quote = answer_request(client, tid, result["result_review"])
    assert "2, 4, 6, 4" not in str(quote["input"])
    mock_replies(monkeypatch, account, [None, None, explanation()])
    response = client.post(prefix, json={**args, "request_key": quote["request_key"], "confirm": True})
    assert response.status_code == 200, response.text
    for request in account:
        assert "DO_NOT_SEND" not in str(request["messages"]) and "仅本地" not in str(request["messages"])
    assert len(account) == 3
    assert_package(client, tid, tmp_path, via_agent=True)


@pytest.mark.parametrize("changes,data,reason", [
    (dict(code="r = 100", outputs=["r"]), DATA, "原始列"),
    (dict(code="r = np.load(t)", outputs=["r"]), DATA, "清单"),
    (dict(code="r = u+np.diff(i)+t", outputs=["r"]), DATA, "长度"),
    (dict(bindings=[*DRAFT["bindings"], {"name": "u", "column": "备注"}]), DATA, "重复"),
    (dict(bindings=[*DRAFT["bindings"], {"name": "v", "column": "电压"}]), DATA, "重复"),
    (dict(bindings=DRAFT["bindings"][:-1]), DATA, "绑定"),
    (dict(outputs=["omitted"]), DATA, "输出"),
    ({}, DATA.replace("4,1", ",1"), "数值"),
    ({}, DATA.replace("4,1", "=1+3,1"), "数值"),
    ({}, DATA.replace("4,1", "4.1234567890123456789,1"), "精度"),
    ({}, DATA.replace("3,3,2", "1,3,2"), ""),
])
def test_preview_and_runtime_failures_leave_no_accepted_numbers(client, account, changes, data, reason, tmp_path):
    tid, initial = pending(client, data=data)
    draft = {**DRAFT, **changes}
    response = client.post(sheet_url(tid)+"/review", json={**token(initial), "draft": draft})
    assert response.status_code == 200, response.text
    reviewed = response.json()["science_preview"]
    assert reviewed["ready"] == (not reason) and reason in reviewed["reason"], reviewed
    state = save(client, tid, initial, draft)
    if reason:
        decision = client.post(sheet_url(tid)+"/confirm", json={**approval(state), "confirm": True})
        assert decision.status_code == 400
    else:
        authorize(client, tid, state)
        assert run_task(client, tid)["data"]["status"] == "blocked"
        result = delivery(client, tid)
        assert "严格递增" in str(result["missing"])
    result = delivery(client, tid)
    assert not result["answers"] and "science" not in result and "result_review" not in result
    assert not account
    assert client.get(url(tid)+"/calculation.md").status_code == 409
    assert client.get(url(tid)+"/review.md").status_code == 409
    archive = client.get(url(tid)+"/workspace.zip")
    if reason:
        assert archive.status_code == 409
    else:
        # A blocked computation preserves diagnostic artifacts, never certified evidence.
        assert archive.status_code == 200
        diagnostic = tmp_path/"blocked.zip"
        diagnostic.write_bytes(archive.content)
        assert not verify_workspace(diagnostic, expected_sha256=archive.headers["X-Workspace-SHA256"])["passed"]


def test_only_one_measurement_column_and_full_vector_report(client, account, tmp_path):
    tid, initial = pending(client, data="读数\n1\n4\n8\n12\n", text="给出读数的相邻变化与总体标准差。")
    draft = dict(DRAFT, bindings=[{"name": "a", "column": "读数"}],
                 code="delta = np.diff(a)\nsigma = np.std(a)", outputs=["delta", "sigma"])
    state = save(client, tid, initial, draft)
    assert state["plan"]["ready"], state["plan"]["reason"]
    authorize(client, tid, state)
    assert run_task(client, tid)["data"]["status"] == "completed"
    result = delivery(client, tid)
    assert result["science"]["steps"][0]["value"] == [3, 4, 4]
    assert "3 项" in result["answers"][0]
    assert "[3" not in str(answer_request(client, tid, result["result_review"])[2]["input"])
    assert "输出序列 delta" in client.get(url(tid)+"/calculation.md").text
    assert decide(client, tid, result["result_review"]).status_code == 200
    report = client.get(url(tid)+"/review.md").text
    assert "输出序列 delta" in report and "3    4.0" in report
    assert not account


def test_workbook_second_sheet_and_scipy_integral_detect_wrong_columns_and_edited_download(client, account, tmp_path):
    from io import BytesIO
    from openpyxl import Workbook
    from app.guidance.model_ir_compiler import ExecutionPlan
    from app.guidance.model_review_contracts import ApprovedModelIR
    from app.guidance.model_validation.science import check_science

    book = Workbook()
    book.active.append(["t", "rate"])
    book.active.append([1, 123])
    book.active.append([2, 456])
    tab = book.create_sheet("实测")
    tab.append(["t", "rate", "labels"])
    for t, rate in [(0, 2), (1, 4), (3, 3), (6, 2)]:
        tab.append([t, rate, "ignored"])
    buffer = BytesIO()
    book.save(buffer)
    book.close()
    draft = dict(DRAFT, filename="samples.xlsx", sheet="实测",
                 bindings=[{"name": "r", "column": "rate"}, {"name": "t", "column": "t"}],
                 code="area = scipy.integrate.cumulative_trapezoid(r, t)", outputs=["area"])
    tid, initial = pending(client, name=draft["filename"], data=buffer.getvalue(), text="对实测工作表的速率做累积积分。")
    state = save(client, tid, initial, draft)
    assert state["plan"]["ready"], state["plan"]["reason"]
    authorize(client, tid, state)
    event = run_task(client, tid)
    assert event["data"]["status"] == "completed", event
    value = delivery(client, tid)["science"]
    assert value["steps"][0]["value"] == [3, 10, 17.5]
    root = Path(task_manager.get_task(tid)["work_dir"])
    model = ApprovedModelIR.model_validate_json((root/"approved_model_ir.json").read_bytes()).approved_model_ir
    nodes = ExecutionPlan.model_validate_json((root/"execution_plan.json").read_bytes()).graph.nodes
    for index, name, altered in [(0, "sheet", 0), (0, "columns", ["t", "rate"]),
                                 (1, "code", "area = t*r"), (1, "outputs", ["r"])]:
        changed = [node.model_copy(deep=True) for node in nodes]
        changed[index].parameters[name] = altered
        with pytest.raises(ValueError):
            check_science(root=root, model=model, nodes=changed, node=changed[1], value=value)
    data = client.get(url(tid)+"/workspace.zip")
    archive = tmp_path/"integral.zip"
    archive.write_bytes(data.content)
    assert verify_workspace(archive, expected_sha256=data.headers["X-Workspace-SHA256"])["passed"]
    path = tmp_path/"edited.zip"
    with ZipFile(archive) as original, ZipFile(path, "w") as damaged:
        for name in original.namelist():
            content = original.read(name)
            if name == "code/numpy_steps.py.txt":
                content = content.replace(b"(r, t)", b"(t, r)")
            damaged.writestr(name, content)
    assert not verify_workspace(path, expected_sha256=sha256(path.read_bytes()).hexdigest())["passed"]
    assert not account
