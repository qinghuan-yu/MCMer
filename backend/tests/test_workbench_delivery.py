"""Exercise user-facing tasks without a real model client, using the normal HTTP/WS entry."""
import json
from io import BytesIO
from pathlib import Path

import openpyxl
import pytest

from app.api import routes
from app.guidance import workflow
from test_guidance_text_entry import client, run_task


@pytest.fixture
def offline(client, monkeypatch):
    def forbid(**kwargs):
        raise AssertionError("offline example constructed a real model transport")

    monkeypatch.setattr(workflow, "LLM", forbid)
    return client


def create(client, name):
    response = client.post("/api/tasks", json={"task_type": "guidance", "offline_example": name})
    assert response.status_code == 200, response.text
    return response.json()["task_id"]


def test_offline_integer_delivery_and_reconnect(offline):
    task = create(offline, "integer")
    url = f"/api/tasks/{task}"
    terminal = run_task(offline, task)
    assert terminal["data"]["status"] == "completed", terminal
    summary = offline.get(url + "/delivery").json()
    assert summary["offline_example"] == "integer"
    answers = " ".join(summary["answers"])
    assert all(s in answers for s in ("x = 3", "y = 2", "23", "0.5", "12"))
    assert offline.get(url + "/workspace.zip").status_code == 200
    messages = offline.get(url + "/messages").json()
    assert run_task(offline, task) == terminal
    assert offline.get(url + "/messages").json() == messages
    root = Path(offline.get(url).json()["work_dir"])
    report = (root / "guidance.md").read_text(encoding="utf-8")
    assert "离线示例" in report[:250] and "模拟审核" in report[:250]
    assert "independent reviewer accepted" not in report
    (root / "guidance.md").write_bytes(b"changed")
    assert offline.get(url + "/delivery").status_code == 409


@pytest.mark.parametrize("example, status, filename", [
    ("integer", "completed", "guidance.md"),
    ("regression", "completed", "data/observations.xlsx"),
    ("missing", "blocked", "guidance.md"),
])
def test_replay_requires_the_original_publication(offline, example, status, filename):
    task_id = create(offline, example)
    terminal = run_task(offline, task_id)
    assert terminal["data"]["status"] == status
    assert terminal["data"]["audit_status"] == "PASS"
    url = f"/api/tasks/{task_id}"
    history = f"/api/history/{task_id}"
    urls = [history, history + "/paper", url + "/messages", f"/api/messages?task_id={task_id}"]
    assert all(offline.get(path).status_code == 200 for path in urls)
    assert run_task(offline, task_id) == terminal
    original_log = routes.redis_manager.get_task_messages(task_id)
    root = Path(offline.get(url).json()["work_dir"])
    (root / filename).write_bytes(b"modified_after_publication")

    replies = [offline.get(path) for path in urls]
    replay = run_task(offline, task_id)
    assert [reply.status_code for reply in replies] == [409] * len(urls)
    assert all("重新核验" in reply.text and "modified_after_publication" not in reply.text for reply in replies)
    assert replay["type"] == "error" and "重新核验" in replay["message"]
    assert "audit_status" not in replay["data"] and "guidance_path" not in replay["data"]
    assert routes.redis_manager.get_task_messages(task_id) == original_log
    assert offline.get(url).json()["status"] == status
    assert (root / filename).read_bytes() == b"modified_after_publication"


def test_guidance_history_cannot_substitute_a_paper_revision(offline):
    task_id = create(offline, "integer")
    assert run_task(offline, task_id)["data"]["status"] == "completed"
    history = f"/api/history/{task_id}"
    root = Path(offline.get(f"/api/tasks/{task_id}").json()["work_dir"])
    (root / "res_v2.md").write_bytes(b"unverified_revision")
    context = offline.get(history).json()
    assert context["paper_version"] == 1
    assert context["latest_paper"] == context["guidance"] == offline.get(history + "/paper").json()["content"]
    assert offline.get(history + "/paper?version=2").status_code == 404


def test_polish_versions_and_cancelled_replay_do_not_require_guidance(offline):
    from app.schemas.enums import TaskStatus

    task = offline.post("/api/tasks", json={"task_type": "polish", "paper_content": "draft"}).json()
    task_id = task["task_id"]
    root = Path(task["work_dir"])
    (root / "res.md").write_bytes(b"paper")
    (root / "res_v2.md").write_bytes(b"revision")
    (root / "workspace_runtime.json").write_bytes(b"{}")
    routes.task_manager.update_status(task_id, TaskStatus.COMPLETED)
    history = f"/api/history/{task_id}"
    assert offline.get(history).json()["latest_paper"] == "revision"
    assert offline.get(history + "/paper?version=2").json()["content"] == "revision"
    assert run_task(offline, task_id)["data"]["status"] == "completed"

    cancelled = create(offline, "integer")
    assert offline.delete(f"/api/tasks/{cancelled}").status_code == 200
    assert run_task(offline, cancelled)["type"] == "cancelled"
    assert offline.get(f"/api/tasks/{cancelled}/messages").json()["messages"][-1]["type"] == "cancelled"


def test_blocked_example_can_be_remodeled_with_new_data(offline):
    parent = create(offline, "missing")
    url = f"/api/tasks/{parent}"
    terminal = run_task(offline, parent)
    assert terminal["data"]["status"] == "blocked", terminal
    before = offline.get(url + "/delivery").json()
    assert not before["answers"] and "observations.xlsx" in str(before["missing"])
    book = offline.get("/api/examples/observations.xlsx")
    assert book.status_code == 200
    file = {"file": ("observations.xlsx", book.content)}
    preview = offline.post("/api/examples/preview", files=file).json()
    assert preview["row_count"] == 11 and preview["rows"][0] == [10, 8.04]
    assert offline.post(url + "/upload", files=file).status_code == 409
    assert offline.post(url + "/remodel", json={"question": "different"}).status_code == 400
    child = offline.post(url + "/remodel", json={}).json()["task_id"]
    child_url = f"/api/tasks/{child}"
    assert offline.post(child_url + "/upload", files=file, data={"purpose": "data"}).status_code == 200
    event = run_task(offline, child)
    assert event["data"]["status"] == "completed", event
    summary = offline.get(child_url + "/delivery").json()
    assert summary["parent_task_id"] == parent and summary["offline_example"]
    assert "3.0000909091" in str(summary["answers"]) and "0.5000909091" in str(summary["answers"])
    assert offline.get(child_url + "/workspace.zip").status_code == 200
    assert offline.get(url + "/delivery").json() == before

    # The offline provider submits the model, not an answer memorized from the example.
    workbook = openpyxl.load_workbook(BytesIO(book.content))
    for row in list(workbook.active.rows)[1:]:
        row[1].value += 1
    changed = BytesIO()
    workbook.save(changed)
    grandchild = offline.post(child_url + "/remodel", json={}).json()["task_id"]
    new_url = f"/api/tasks/{grandchild}"
    assert offline.post(new_url + "/upload", files={"file": ("observations.xlsx", changed.getvalue())}).status_code == 200
    assert run_task(offline, grandchild)["data"]["status"] == "completed"
    answers = str(offline.get(new_url + "/delivery").json()["answers"])
    assert "4.0000909091" in answers and "0.5000909091" in answers
    assert offline.get(child_url + "/delivery").json() == summary


def test_offline_example_invalid_source_never_switches_to_live(offline):
    assert offline.post("/api/tasks", json={"offline_example": "other", "question": "text"}).status_code == 422
    task = create(offline, "regression")
    url = f"/api/tasks/{task}"
    assert offline.post(url + "/remodel", json={}).status_code == 409
    assert offline.post(url + "/upload", files={"file": ("other.xlsx", b"not data")}).status_code == 400
    assert offline.post("/api/examples/preview", files={"file": ("observations.xlsx", b"not data")}).status_code == 400
    assert offline.post(url + "/upload", files={"file": ("observations.xlsx", b"not data")}).status_code == 400
    assert run_task(offline, task)["data"]["status"] == "completed"


def test_remodel_does_not_silently_inherit_changed_inputs(offline):
    task = create(offline, "regression")
    assert run_task(offline, task)["data"]["status"] == "completed"
    url = f"/api/tasks/{task}"
    root = Path(offline.get(url).json()["work_dir"])
    (root / "data/observations.xlsx").write_bytes(b"unexpected replacement")
    assert offline.post(url + "/remodel", json={}).status_code == 409


def test_regular_guidance_remodel_preserves_original_and_is_not_polish(client):
    from test_scipy_milp_guidance import QUESTION
    task = client.post("/api/tasks", json={"task_type": "guidance", "question": QUESTION.read_text(encoding="utf-8")}).json()
    task_id = task["task_id"]
    assert run_task(client, task_id)["data"]["status"] == "completed"
    child = client.post(f"/api/tasks/{task_id}/remodel", json={})
    assert child.status_code == 200, child.text
    new = child.json()
    assert new["task_type"] == "guidance"
    assert run_task(client, new["task_id"])["data"]["status"] == "completed"
    source = Path(new["work_dir"]) / "inputs/form/question.txt"
    assert source.read_bytes() == (Path(task["work_dir"]) / "inputs/form/question.txt").read_bytes()
