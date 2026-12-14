"""A saved but unstarted submission may be inspected and completed without outgoing calls."""
import json
from pathlib import Path

import pytest

from app.api import routes
from test_guidance_text_entry import QUESTION, client, run_task


SOURCE = {"filename": "question.txt", "purpose": "question_source"}
DATA = {"filename": "limit.csv", "purpose": "supplementary_data"}


def upload(client, url, entry, contents):
    return client.post(url + "/upload", data={"purpose": entry["purpose"]},
                       files={"file": (entry["filename"], contents)})


def test_full_pending_question_includes_tail_and_supplement_as_used_by_decomposer(client):
    from app.services.source_ingest import guidance_question_text

    main = "题面说明。" * 300 + "最后一个约束 x ≤ 2。"
    note = "答案中不得省略成本单位。"
    task = client.post("/api/tasks", json={"question": note, "expect_files": True,
                                           "expected_uploads": [SOURCE]}).json()
    url = "/api/tasks/" + task["task_id"]
    assert upload(client, url, SOURCE, main.encode()).status_code == 200
    routes.task_manager.cleanup(task["task_id"])
    pending = client.get(url).json()["pending_inputs"]
    assert main in pending["question"] and note in pending["question"]
    assert pending["question"] == guidance_question_text(routes.task_manager.get_task(task["task_id"]))
    assert pending["ready"] and client.get(url + "/messages").json()["messages"] == []


def test_changed_supplement_has_a_readable_failure_before_claim_or_usage(client):
    task = client.post("/api/tasks", json={"question": "请保留三个有效数字。"}).json()
    url = "/api/tasks/" + task["task_id"]
    (Path(task["work_dir"]) / "inputs/form/question.txt").write_bytes(b"changed")
    pending = client.get(url).json()["pending_inputs"]
    assert not pending["ready"] and "原件" in pending["input_error"]
    event = run_task(client, task["task_id"])
    assert event["type"] == "error" and "原件" in event["message"]
    detail = client.get(url).json()
    assert detail["status"] == "pending" and not detail["auto_started"]
    assert detail["model_budget"]["calls_total"] == 0


def test_polish_preflight_includes_paper_and_requested_changes(client):
    text = "正文" * 700 + "拟合线只描述原始观测。"
    request = "仅修订段落文字。"
    created = client.post("/api/tasks", json={"task_type": "polish", "paper_content": text,
                                              "source_question": "求直线。", "polishing_requirements": request}).json()
    pending = client.get("/api/tasks/" + created["task_id"]).json()["pending_inputs"]
    assert pending["question"] == "求直线。"
    assert pending["paper_content"] == text and pending["polishing_requirements"] == request
    assert pending["ready"]


@pytest.mark.parametrize("target", ["catalog", "original"])
def test_unreviewed_changes_to_an_uploaded_question_block_start(client, target):
    task = client.post("/api/tasks", json={"expect_files": True}).json()
    url = "/api/tasks/" + task["task_id"]
    assert upload(client, url, SOURCE, QUESTION.read_bytes()).status_code == 200
    root = Path(task["work_dir"])
    if target == "original":
        (root / "inputs/question/question.txt").write_bytes(b"replaced")
    else:
        file = root / "input_catalog.json"
        catalog = json.loads(file.read_bytes())
        catalog["blocks"][0]["text"] = "unreviewed"
        file.write_text(json.dumps(catalog), encoding="utf-8")
    pending = client.get(url).json()["pending_inputs"]
    assert not pending["ready"] and "摘要" in pending["input_error"]
    event = run_task(client, task["task_id"])
    assert event["type"] == "error" and "摘要" in event["message"]


def test_interrupted_submission_recovers_missing_file_before_start(client):
    created = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True,
                                              "expected_uploads": [SOURCE, DATA]}).json()
    task_id = created["task_id"]
    url = f"/api/tasks/{task_id}"
    assert upload(client, url, SOURCE, QUESTION.read_bytes()).status_code == 200
    routes.task_manager.cleanup(task_id)
    pending = client.get(url).json()["pending_inputs"]
    assert pending["primary"] == "question.txt" and "非负整数" in pending["question"]
    assert pending["missing_uploads"] == [DATA] and not pending["ready"]
    assert client.get(url + "/messages").json()["messages"] == []
    blocked = run_task(client, task_id)
    assert blocked["type"] == "error" and "limit.csv" in blocked["message"]
    assert not client.get(url).json()["auto_started"]
    assert not (Path(created["work_dir"]) / "workspace_runtime.json").exists()
    assert upload(client, url, {**DATA, "purpose": "paper_source"}, b"bad").status_code == 400
    assert upload(client, url, {**DATA, "filename": "another.csv"}, b"bad").status_code == 400
    assert upload(client, url, DATA, b"x,y\n1,2").status_code == 200
    routes.task_manager.cleanup(task_id)
    pending = client.get(url).json()["pending_inputs"]
    assert pending["ready"] and "limit.csv" in pending["files"]
    (Path(created["work_dir"]) / "data/limit.csv").write_bytes(b"modified")
    assert client.get(url).json()["pending_inputs"]["missing_uploads"] == [DATA]
    assert "limit.csv" in run_task(client, task_id)["message"]
    assert upload(client, url, DATA, b"x,y\n1,2").status_code == 200
    assert run_task(client, task_id)["data"]["status"] == "completed"
    assert client.get(url).json().get("pending_inputs") is None


def test_legacy_empty_upload_task_cannot_run_without_a_source(client):
    task_id = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True}).json()["task_id"]
    url = f"/api/tasks/{task_id}"
    first = run_task(client, task_id)
    assert first["type"] == "error" and "题面" in first["message"]
    task = client.get(url).json()
    assert not task["auto_started"] and task["status"] == "pending" and task["pending_inputs"]["needs_source"]
    assert upload(client, url, SOURCE, QUESTION.read_bytes()).status_code == 200
    assert run_task(client, task_id)["data"]["status"] == "completed"


def test_remodel_replacement_requires_a_new_upload_even_when_old_workbook_is_present(client):
    parent = client.post("/api/tasks", json={"task_type": "guidance", "offline_example": "regression"}).json()
    assert run_task(client, parent["task_id"])["data"]["status"] == "completed"
    new = {"filename": "observations.xlsx", "purpose": "data"}
    response = client.post(f"/api/tasks/{parent['task_id']}/remodel", json={"expected_uploads": [new]})
    child_id = response.json()["task_id"]
    url = f"/api/tasks/{child_id}"
    pending = client.get(url).json()["pending_inputs"]
    assert pending["offline_example"] and not pending["ready"] and pending["missing_uploads"] == [new]
    assert run_task(client, child_id)["type"] == "error"
    book = client.get("/api/examples/observations.xlsx").content
    assert upload(client, url, new, book).status_code == 200
    assert run_task(client, child_id)["data"]["status"] == "completed"
    assert client.get(url + "/delivery").json()["parent_task_id"] == parent["task_id"]


@pytest.mark.parametrize("expected", [
    [SOURCE, {**SOURCE, "filename": "other.txt"}], [DATA, {**DATA, "filename": "LIMIT.csv"}],
    [{**DATA, "filename": "../other.csv"}], [{**SOURCE, "filename": "q.csv"}],
    [{**SOURCE, "filename": "n:1.txt"}], [{**SOURCE, "filename": "nul.txt"}],
    [{**DATA, "purpose": "unknown"}], [{**DATA, "purpose": "paper_source"}],
])
def test_invalid_upload_plan_does_not_leave_an_unstartable_task(client, expected):
    response = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True,
                                               "expected_uploads": expected})
    assert response.status_code in {400, 422}
    assert client.get("/api/history").json()["tasks"] == []


def test_upload_inventory_is_kept_out_of_the_published_archive(client):
    from io import BytesIO
    from zipfile import ZipFile

    created = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True,
                                              "expected_uploads": [SOURCE]}).json()
    url = f"/api/tasks/{created['task_id']}"
    assert upload(client, url, SOURCE, QUESTION.read_bytes()).status_code == 200
    assert run_task(client, created["task_id"])["data"]["status"] == "completed"
    with ZipFile(BytesIO(client.get(url + "/workspace.zip").content)) as archive:
        assert "task_info.json" not in archive.namelist()
        assert archive.read("inputs/question/question.txt") == QUESTION.read_bytes()
        assert "expected_uploads" not in json.loads(archive.read("workspace_manifest.json"))
