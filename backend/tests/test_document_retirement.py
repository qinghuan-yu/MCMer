"""Retired document workflows are archives, never jobs or editable plans."""
import json
from pathlib import Path

import pytest

from app.api import routes, ws
from app.config.setting import settings
from test_guidance_text_entry import client, run_task
from test_task_model_budget import account


def archived_task(kind, status="pending", **fields):
    """Load a historical record from disk, without a creation bypass in the service."""
    tid = fields.pop("task_id", "archive-" + kind)
    root = Path(settings.WORK_DIR) / tid
    (root / "data").mkdir(parents=True)
    (root / "data" / "old.csv").write_bytes(b"a,b")
    info = dict(task_id=tid, work_dir=str(root), task_type=kind, status=status,
                question="历史题面", paper_content="历史正文", **fields)
    (root / "task_info.json").write_bytes(json.dumps(info, ensure_ascii=False).encode())
    return info


@pytest.mark.parametrize("fields", [
    {"task_type": "writing"}, {"task_type": "polish", "paper_content": "已有文稿"},
    {"paper_content": "隐含文稿"}, {"polishing_requirements": "润色文稿"},
    {"expected_uploads": [{"filename": "old.md", "purpose": "paper_source"}]},
])
def test_retired_requests_do_not_create_or_bill(client, account, fields):
    root = Path(settings.WORK_DIR)
    before = set(root.iterdir())
    response = client.post("/api/tasks", json={"question": "题面", **fields})
    assert response.status_code in {400, 422}
    assert set(root.iterdir()) == before
    assert not account and not routes.task_manager._active_tasks


def test_revision_endpoint_is_absent_even_for_a_published_report(client, account):
    tid = client.post("/api/tasks", json={"offline_example": "integer"}).json()["task_id"]
    assert run_task(client, tid)["data"]["status"] == "completed"
    response = client.post(f"/api/tasks/{tid}/revise", json={"task_id": tid, "feedback": "只改标题"})
    assert response.status_code == 404
    assert len(client.get("/api/history").json()["tasks"]) == 1
    assert not account
    assert client.get(f"/api/tasks/{tid}/workspace.zip").status_code == 200


@pytest.mark.parametrize("kind", ["polish", "writing"])
@pytest.mark.parametrize("revision", [True, False])
def test_old_pending_tasks_cannot_restart_or_dispatch(client, account, monkeypatch, kind, revision):
    old = archived_task(kind, is_revision=revision)
    tid = old["task_id"]
    original = Path(old["work_dir"]) / "task_info.json"
    saved = original.read_bytes()
    entered = []

    async def trap(*args):
        entered.append(True)
        yield {"type": "result", "data": {"status": "failed"}}

    monkeypatch.setattr(ws, "run_workflow", trap)
    monkeypatch.setattr(ws, "run_revision_workflow", trap, raising=False)
    outcome = run_task(client, tid)
    assert not entered and not account
    assert outcome["type"] == "error" and "只读" in outcome["message"]
    detail = client.get(f"/api/tasks/{tid}").json()
    assert detail["read_only"] and not detail["pending_inputs"]
    assert original.read_bytes() == saved
    row, = client.get("/api/history").json()["tasks"]
    assert row["read_only"] and not row["can_delete"] and not row["can_stop"]


@pytest.mark.parametrize("kind", ["polish", "writing"])
def test_archive_cannot_be_edited_or_deleted(client, kind):
    old = archived_task(kind)
    root = Path(old["work_dir"])
    tid = old["task_id"]
    url = "/api/tasks/" + tid
    assert client.post(url + "/upload", files={"file": ("new.csv", b"new")}).status_code == 409
    assert client.delete(url + "/datasets/old.csv").status_code == 409
    assert client.delete(url).status_code == 409
    assert client.delete("/api/history/" + tid).status_code == 409
    assert (root / "data/old.csv").read_bytes() == b"a,b"
    assert not (root / "data/new.csv").exists()


@pytest.mark.parametrize("kind", ["writing", "polish"])
def test_existing_document_is_read_only_and_versions_survive(client, kind):
    old = archived_task(kind, "completed")
    root = Path(old["work_dir"])
    (root / "res.md").write_bytes(b"source")
    (root / "res_v2.md").write_bytes(b"revision")
    tid = old["task_id"]
    history = "/api/history/" + tid
    assert client.get(history + "/paper").json()["content"] == "source"
    assert client.get(history + "/paper?version=2").json()["content"] == "revision"
    assert client.get(history).json()["latest_paper"] == "revision"
    assert run_task(client, tid)["data"]["status"] == "completed"
    assert client.get(f"/api/tasks/{tid}").json()["read_only"]


def test_implicit_tasks_are_guidance_and_no_paper_uploads(client):
    task = client.post("/api/tasks", json={"question": "仅建模"}).json()
    tid = task["task_id"]
    assert task["task_type"] == "guidance"
    response = client.post("/api/tasks/" + tid + "/upload", data={"purpose": "paper_source"},
                           files={"file": ("old.md", b"paper")})
    assert response.status_code == 400
    assert not (Path(task["work_dir"]) / "inputs/paper").exists()
    assert not hasattr(routes.task_manager, "save_revision")
    assert not hasattr(ws, "run_revision_workflow")


@pytest.mark.parametrize("kind", ["writing", "polish"])
def test_archives_cannot_resolve_model_routes(client, account, kind):
    from app.core.llm.budget import model_policy

    old = archived_task(kind)
    with pytest.raises(ValueError, match="只读"):
        model_policy(old)
    assert not account


@pytest.mark.parametrize("kind", ["writing", "polish"])
def test_archives_cannot_be_removed_by_the_service(client, kind, monkeypatch):
    old = archived_task(kind)
    monkeypatch.setattr("app.services.task_service.shutil.rmtree", lambda path: pytest.fail("unexpected removal"))
    with pytest.raises(ValueError, match="只读"):
        routes.task_manager.delete_task_files(old["task_id"])
    assert (Path(old["work_dir"]) / "task_info.json").is_file()


def test_no_document_model_factory_or_path_writer():
    from app.core import workflow_runtime

    assert not hasattr(workflow_runtime, "_build_models")
    assert not hasattr(routes.task_manager, "update_paper_path")
