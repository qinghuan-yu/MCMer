"""HTTP and WS must agree on the exact editable, confirmed and published input."""
import json
from pathlib import Path

import pytest

from app.api.routes import task_manager
from app.guidance.offline_examples import INTEGER, LINE, WORKBOOK
from test_guidance_text_entry import client, run_task
from test_task_model_budget import account, _clear_flash_key


def create(client, text=INTEGER, **kwargs):
    response = client.post("/api/tasks", json={
        "question": text, "task_type": "guidance", "modeling_mode": "guided", **kwargs,
    })
    assert response.status_code == 200, response.text
    info = response.json()
    assert info["modeling_mode"] == "guided"
    return info["task_id"]


def url(tid):
    return "/api/tasks/" + tid


def sheet_url(tid):
    return url(tid) + "/model-sheet"


def sheet(client, tid):
    res = client.get(sheet_url(tid))
    assert res.status_code == 200, res.text
    return res.json()


def token(state):
    return {k: state[k] for k in ("version", "source_digest")}


def confirm(client, tid, state, **changes):
    return client.post(sheet_url(tid) + "/confirm", json={
        **token(state), "draft": state["draft"], "confirm": True, **changes,
    })


def upload(client, tid, name="a.csv", body=b"temp,height\n1,2\n3,4\n"):
    return client.post(url(tid) + "/upload", data={"purpose": "supplementary_data"}, files={"file": (name, body)})


def test_ordinary_entry_still_automatic_and_examples_or_polish_cannot_use_confirmation(client, account):
    old = client.post("/api/tasks", json={"question": INTEGER}).json()
    assert old["modeling_mode"] == "automatic"
    assert client.get(sheet_url(old["task_id"])).status_code == 409
    assert client.post("/api/tasks", json={"modeling_mode": "guided", "offline_example": "integer"}).status_code == 400
    assert client.post("/api/tasks", json={"modeling_mode": "guided", "task_type": "polish"}).status_code == 422
    assert not account


def test_unconfirmed_or_invalid_sheet_never_starts_workflow(client, account):
    tid = create(client)
    snapshot = sheet(client, tid)
    assert snapshot["draft"]["objective"] == "x + 10y"
    assert snapshot["question"] == INTEGER and snapshot["origin"] == "local"
    assert str(task_manager.get_task(tid)["work_dir"]) not in json.dumps(snapshot, ensure_ascii=False)
    assert not snapshot["confirmed"]
    assert "确认" in run_task(client, tid)["data"]["error_message"]
    assert confirm(client, tid, snapshot, confirm=False).status_code == 422
    assert confirm(client, tid, snapshot, confirm=1).status_code == 422
    assert confirm(client, tid, snapshot, draft={**snapshot["draft"], "script": "no"}).status_code == 422
    bad = confirm(client, tid, snapshot, draft={**snapshot["draft"], "objective": "xx + 4"})
    assert bad.status_code == 400 and "目标函数" in bad.text
    assert not client.get(url(tid)).json()["auto_started"] and not account


def test_save_incomplete_draft_resume_concurrent_tabs_and_confirmation_lock(client, account):
    tid = create(client)
    initial = sheet(client, tid)
    draft = {**initial["draft"], "objective": ""}
    saved = client.put(sheet_url(tid), json={**token(initial), "draft": draft})
    assert saved.status_code == 200
    task_manager.cleanup(tid)
    next_state = sheet(client, tid)
    assert next_state["draft"] == draft and next_state["suggestion"] == initial["draft"]
    assert next_state["version"] > initial["version"]
    assert confirm(client, tid, initial).status_code == 409
    assert confirm(client, tid, next_state, draft=initial["draft"]).status_code == 200
    task_manager.cleanup(tid)
    final = sheet(client, tid)
    assert final["confirmed"] and final["draft"] == initial["draft"]
    assert client.get(url(tid)).json()["model_confirmed"]
    assert confirm(client, tid, final).status_code == 409
    assert client.put(sheet_url(tid), json={**token(final), "draft": draft}).status_code == 409
    assert upload(client, tid).status_code == 409
    assert client.post(sheet_url(tid) + "/edit", json=token(final)).status_code == 200
    assert not sheet(client, tid)["confirmed"]
    assert "确认" in run_task(client, tid)["data"]["error_message"] and not account


def test_replaced_files_invalidate_source_and_cannot_race_start(client, account):
    tid = create(client, "拟合直线，temp 是自变量，height 是响应变量。")
    assert upload(client, tid).status_code == 200
    old = sheet(client, tid)
    assert old["tables"][0]["preview"][0] == ["1", "2"]
    assert upload(client, tid, body=b"temp,height\n1,1\n3,3\n").status_code == 200
    assert confirm(client, tid, old).status_code == 409
    assert client.put(sheet_url(tid), json={**token(old), "draft": old["draft"]}).status_code == 409
    assert confirm(client, tid, sheet(client, tid)).status_code == 200
    assert client.delete(url(tid) + "/datasets/a.csv").status_code == 409
    (Path(task_manager.get_task(tid)["work_dir"]) / "data/a.csv").write_bytes(b"temp,height\n2,1\n3,9\n")
    assert "失效" in run_task(client, tid)["data"]["error_message"]
    assert not client.get(url(tid)).json()["model_confirmed"] and not account


def test_local_guided_browser_lifecycle_no_key_remodel_reconnect_and_prior_solution(client, account, monkeypatch):
    _clear_flash_key(monkeypatch)
    tid = create(client)
    state = sheet(client, tid)
    assert confirm(client, tid, state).status_code == 200
    task_manager.cleanup(tid)
    for _ in range(2):
        assert run_task(client, tid)["data"]["status"] == "completed"
    assert client.get(sheet_url(tid)).status_code == 409
    original = client.get(url(tid) + "/delivery").json()
    assert original["question"] == INTEGER and not original["confirmation"]["edited"]
    assert "目标值 = 23" in original["answers"][0] and "confirmed" not in original["answers"][0]
    assert client.get(url(tid) + "/workspace.zip").status_code == 200
    child = client.post(url(tid) + "/remodel", json={}).json()
    assert child["modeling_mode"] == "guided"
    cid = child["task_id"]
    again = sheet(client, cid)
    assert again["source_digest"] != state["source_digest"] and not again["confirmed"]
    assert again["draft"] == state["draft"]
    again["draft"]["constraints"][-1] = "x <= 2"
    assert confirm(client, cid, again).status_code == 200
    assert run_task(client, cid)["data"]["status"] == "completed"
    revised = client.get(url(cid) + "/delivery").json()
    assert "目标值 = 22" in revised["answers"][0] and revised["confirmation"]["edited"]
    assert revised["parent_task_id"] == tid and revised["confirmation"]["draft"] == again["draft"]
    assert client.get(url(tid) + "/delivery").json() == original
    third = client.post(url(cid) + "/remodel", json={}).json()["task_id"]
    assert sheet(client, third)["draft"] == again["draft"]
    fresh = client.post(url(cid) + "/remodel", json={"question": INTEGER + "请复算。"}).json()["task_id"]
    assert sheet(client, fresh)["draft"] == state["draft"]
    assert all(r["modeling_mode"] == "guided" for r in client.get("/api/history").json()["tasks"])
    assert not account


def test_guided_workbook_requires_upload_then_publishes_selected_columns(client, account):
    tid = create(client, LINE, expected_uploads=[{"filename": WORKBOOK.name, "purpose": "supplementary_data"}])
    assert client.get(sheet_url(tid)).status_code == 409
    assert upload(client, tid, WORKBOOK.name, WORKBOOK.read_bytes()).status_code == 200
    state = sheet(client, tid)
    assert state["tables"][0]["count"] == 11
    assert confirm(client, tid, state).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    delivery = client.get(url(tid) + "/delivery")
    assert delivery.status_code == 200, delivery.text
    assert "ŷ =" in delivery.json()["answers"][0]
    assert delivery.json()["confirmation"]["draft"]["x"] == "x1" and not account


@pytest.mark.parametrize("name", ["cp_sat", "cars"])
@pytest.mark.parametrize("scenario", ["exact", "changed", "extra"])
def test_guided_public_verification_proves_published_math_and_exact_originals(client, account, tmp_path, name, scenario):
    from scripts.check_public_case import verify_public_archive
    from scripts.verify_workspace import verify_workspace
    from test_model_sheet import SAMPLES

    source = SAMPLES / name
    tid = create(client, "", expect_files=True)
    incoming = client.post(url(tid) + "/upload", data={"purpose": "question_source"},
                           files={"file": ("question.txt", (source / "question.txt").read_bytes())})
    assert incoming.status_code == 200
    if name == "cars":
        assert upload(client, tid, "cars.csv", (source / "cars.csv").read_bytes()).status_code == 200
    if scenario == "extra":
        assert upload(client, tid, "extra.txt", b"unrelated").status_code == 200
    state = sheet(client, tid)
    if scenario == "changed":
        if name == "cars":
            state["draft"].update(x="dist", y="speed")
        else:
            state["draft"]["constraints"].append("x <= 7")  # still optimal at (7, 3, 5), but fewer feasible points
    assert confirm(client, tid, state).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    response = client.get(url(tid) + "/workspace.zip")
    assert response.status_code == 200
    file = tmp_path / "guided.zip"
    file.write_bytes(response.content)
    digest = response.headers["X-Workspace-SHA256"]
    regular = verify_workspace(file, expected_sha256=digest)
    assert regular["passed"], regular
    public = verify_public_archive(name, file, expected_sha256=digest)
    assert public["passed"] is (scenario == "exact"), public
    if scenario == "exact":
        assert public["confirmed_model"]["proposal_origin"] == "local"
        proof = public["independent"]
        if name == "cp_sat":
            assert proof["feasible"] == 307 and proof["optimal_points"] == [[7, 3, 5]]
        else:
            assert proof["pairs"] == 50 and proof["sse"] == "194429048/17125"
    assert not account


def test_guided_catalog_is_reproduced_from_the_source_not_just_conditions(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from scripts.verify_workspace import _check_inputs
    from test_confirmed_model import input_task, confirm as accept, run

    task = accept(input_task(tmp_path, "integer"))
    assert run(task, monkeypatch)["status"] == "completed"
    catalog = tmp_path / "inputs/confirmed/original_catalog.json"
    names = [p.relative_to(tmp_path).as_posix() for p in (tmp_path / "inputs").rglob("*") if p.is_file()]
    manifest = SimpleNamespace(artifact_groups=SimpleNamespace(original_inputs=names))
    _check_inputs(tmp_path, manifest)
    data = json.loads(catalog.read_bytes())
    data["blocks"][0]["text"] = "伪造的原题"
    catalog.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="original"):
        _check_inputs(tmp_path, manifest)


def test_add_table_from_review_keeps_declared_source_checks_version_and_binds_new_receipt(client, account):
    source = {"filename": "origin.txt", "purpose": "question_source"}
    tid = create(client, "", expect_files=True, expected_uploads=[source])
    path = url(tid) + "/upload"
    question = "拟合直线，temp 为自变量，height 为响应变量。".encode()
    assert client.post(path, data={"purpose": "question_source"},
                       files={"file": ("origin.txt", question)}).status_code == 200
    before = sheet(client, tid)
    assert not before["tables"]
    assert upload(client, tid).status_code == 400  # undeclared ordinary uploads still forbidden
    saved = client.put(sheet_url(tid), json={**token(before), "draft": before["draft"]}).json()

    def add(state, filename="a.csv", body=b"temp,height\n1,2\n3,4\n", purpose="supplementary_data"):
        data = {"purpose": purpose, "sheet_revision": json.dumps(token(state))}
        return client.post(path, data=data, files={"file": (filename, body)})

    assert add(before).status_code == 409
    assert add(saved, "wrong.txt").status_code == 400
    assert add(saved, "new.txt", purpose="question_source").status_code == 400
    assert add(saved, "broken.xlsx", body=b"broken").status_code == 400
    assert add(saved, "bad#name.csv").status_code == 400
    assert task_manager.get_task(tid)["expected_uploads"] == [source]
    assert client.get(url(tid)).json()["pending_inputs"]["files"] == []
    assert add(saved).status_code == 200
    task_manager.cleanup(tid)
    task = task_manager.get_task(tid)
    assert task["expected_uploads"] == [source, {"filename": "a.csv", "purpose": "supplementary_data"}]
    assert set(task["upload_receipts"]) == {"origin.txt", "a.csv"}
    assert add(saved, "duplicate.csv").status_code == 409
    assert confirm(client, tid, saved).status_code == 409
    ready = sheet(client, tid)
    assert ready["source_digest"] != saved["source_digest"] and ready["version"] > saved["version"]
    assert ready["draft"]["x"] == "temp" and ready["draft"]["y"] == "height"
    assert confirm(client, tid, ready).status_code == 200
    assert add(ready, "more.csv").status_code == 409
    assert run_task(client, tid)["data"]["status"] == "completed" and not account
    assert "ŷ =" in client.get(url(tid) + "/delivery").json()["answers"][0]


def test_review_upload_cannot_displace_a_usable_table_with_a_bad_replacement(client, account):
    tid = create(client, "回归，temp 为自变量，height 为响应变量。")
    assert upload(client, tid).status_code == 200
    before = sheet(client, tid)
    data = {"purpose": "supplementary_data", "sheet_revision": json.dumps(token(before))}
    bad = client.post(url(tid) + "/upload", data=data, files={"file": ("a.csv", b"temp\nnot a table")})
    assert bad.status_code == 400 and "表" in bad.text
    assert sheet(client, tid) == before and not account


def test_start_rechecks_the_words_shown_when_the_model_was_confirmed(client, account):
    tid = create(client)
    assert confirm(client, tid, sheet(client, tid)).status_code == 200
    task_manager.update_task_fields(tid, question="条件有变化，请先核对")
    assert not sheet(client, tid)["confirmed"]
    event = run_task(client, tid)
    assert event["type"] == "error" and "失效" in event["message"]
    assert not account


@pytest.mark.parametrize("values", [
    ["1,0.000000000055", "2,0.000000000110", "3,0.000000000165"],
    ["1,0.000000000055", "2,0", "3,-0.000000000055"],
    ["1000000,1", "1000001,1.12345678901"],
])
def test_answer_card_retains_small_coefficients_and_fitted_values(client, account, values):
    from fractions import Fraction

    tid = create(client, "拟合直线，temp 为自变量，height 为响应变量。")
    assert upload(client, tid, body=("temp,height\n" + "\n".join(values)).encode()).status_code == 200
    assert confirm(client, tid, sheet(client, tid)).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    card = client.get(url(tid) + "/delivery").json()["answers"][0]
    intercept, sign, slope = card.split()[2:5]
    a = Fraction(intercept)
    b = Fraction(slope) * (-1 if sign == "−" else 1)
    rows = [tuple(map(Fraction, row.split(","))) for row in values]
    (x0, y0), (x1, y1) = rows[:2]
    expected = (y1 - y0) / (x1 - x0)
    assert abs(b - expected) <= abs(expected) / 10**8
    assert abs(a - (y0 - x0*expected)) <= abs(y0 - x0*expected) / 10**8
    for x, y in rows:
        assert abs(a + b*x - y) <= max(1, abs(y)) / 10**8
    assert not account


def test_infeasible_confirmation_explains_next_action_and_keeps_the_failed_conditions(client, account):
    tid = create(client, "x,y,z 为非负整数。最大化 x+y+z。2x + 2y + 2z = 3。")
    state = sheet(client, tid)
    assert confirm(client, tid, state).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "blocked"
    before = client.get(url(tid) + "/delivery").json()
    assert not before["answers"]
    reason = " ".join(before["missing"])
    assert "非负整数解" in reason and "调整条件重算" in reason and "confirmed" not in reason
    child = client.post(url(tid) + "/remodel", json={}).json()["task_id"]
    retry = sheet(client, child)
    assert retry["draft"] == state["draft"]
    retry["draft"]["constraints"] = ["2x + 2y + 2z = 4"]
    assert confirm(client, child, retry).status_code == 200
    assert run_task(client, child)["data"]["status"] == "completed"
    assert "目标值 = 2" in client.get(url(child) + "/delivery").json()["answers"][0]
    assert before == client.get(url(tid) + "/delivery").json() and not account


def test_small_integer_cost_remains_visible_in_answer_and_downloaded_certificate(client, account, tmp_path):
    from scripts.verify_workspace import verify_workspace

    tid = create(client, "x、y 均为非负整数。最大化 0.00000001x + 0.1y。x + y ≤ 8。y ≤ 2。")
    initial = sheet(client, tid)
    assert confirm(client, tid, initial).status_code == 200
    assert run_task(client, tid)["data"]["status"] == "completed"
    answer = client.get(url(tid) + "/delivery").json()["answers"][0]
    assert "x = 6，y = 2，目标值 = 0.20000006" in answer
    response = client.get(url(tid) + "/workspace.zip")
    path = tmp_path / "solution.zip"
    path.write_bytes(response.content)
    checked = verify_workspace(path, expected_sha256=response.headers["X-Workspace-SHA256"])
    assert checked["passed"] and checked["calculations"][0]["objective"] == "10000003/50000000"
    assert not account


@pytest.mark.parametrize("extra,keyword", [
    ("x < 3。", "x < 3"),
    ("x 不得为偶数。", "偶数"),
    ("还需要 2 ≤ x ≤ 3。", "2 <= x <= 3"),
    ("x≠3。", "x≠3"),
    ("费用上限为5元。", "费用上限"),
    ("x ≤ 3。" * 51, "容量"),
])
def test_review_highlights_limits_not_covered_by_the_proposed_integer_draft(client, account, extra, keyword):
    tid = create(client, INTEGER + "\n" + extra)
    before = sheet(client, tid)
    assert keyword in " ".join(before["review_notes"])
    assert not before["confirmed"] and not account
    if keyword == "x < 3":
        before["draft"]["constraints"][-1] = "x <= 2"
        assert confirm(client, tid, before).status_code == 200
        assert run_task(client, tid)["data"]["status"] == "completed"
        assert "目标值 = 22" in client.get(url(tid) + "/delivery").json()["answers"][0]


@pytest.mark.parametrize("text,expected", [
    ("最小二乘拟合，仅使用前两行。", True),
    ("请拟合无截距的直线。", True),
    ("回归计算，剔除异常记录。", True),
    ("请使用全部观测拟合直线，不要剔除异常记录。", False),
    (LINE, False),
    (INTEGER, False),
    ("u, v are non-negative integers. Minimize -0.2u + .5v. Subject to u + v = 9 and u >= 3.", False),
])
def test_review_distinguishes_supported_instructions_and_row_selection(client, account, text, expected):
    tid = create(client, text)
    notes = sheet(client, tid)["review_notes"]
    assert bool(notes) is expected
    if expected:
        assert "带截距" in notes[0] and "全部" in notes[0]
    assert not account
