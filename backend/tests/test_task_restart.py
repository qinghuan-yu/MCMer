"""Task lifecycle and reconnect contracts. No external model client is used."""
import asyncio
import json
from pathlib import Path
import threading

import pytest

from app.api import routes, ws
from app.guidance import workflow
from app.schemas.enums import TaskStatus
from test_guidance_text_entry import client, run_task


def create(client):
    response = client.post("/api/tasks", json={"task_type": "guidance", "offline_example": "integer"})
    assert response.status_code == 200
    return response.json()["task_id"]


def saved(task_id):
    return Path(routes.task_manager._task_work_dir(task_id)) / "task_info.json"


def suspend(monkeypatch):
    original = workflow.build_default_guidance_pipeline
    release = threading.Event()
    calls = []

    class Slow:
        async def run(self, task_id, task):
            calls.append(task_id)
            yield {"type": "progress", "data": {"task_id": task_id, "stage": "decomposition", "progress": 0.01}}
            assert await asyncio.to_thread(release.wait, 10)
            async for event in original(example_task=task).run(task_id, task):
                yield event

    monkeypatch.setattr(workflow, "build_default_guidance_pipeline", lambda *a, **kw: Slow())
    return release, calls


def receive_terminal(stream):
    while True:
        event = stream.receive_json()
        if event["type"] in {"result", "error", "cancelled"}:
            return event


def test_reopened_unstarted_task_is_claimed_in_memory_and_relayed_once(client, monkeypatch):
    task_id = create(client)
    routes.task_manager.cleanup(task_id)
    url = f"/api/tasks/{task_id}"
    release, calls = suspend(monkeypatch)
    try:
        with client.websocket_connect(f"/ws/{task_id}") as first:
            assert first.receive_json()["type"] == "progress"
            info = client.get(url).json()
            assert info["status"] == "running" and info["auto_started"] is True
            assert client.get("/api/history").json()["tasks"][0]["status"] == "running"
            with client.websocket_connect(f"/ws/{task_id}") as second:
                assert second.receive_json()["type"] == "progress"
                assert calls == [task_id]
                release.set()
                result = receive_terminal(first)
                assert receive_terminal(second) == result
        assert result["data"]["status"] == "completed"
        assert json.loads(saved(task_id).read_bytes())["status"] == "completed"
        assert run_task(client, task_id) == result and calls == [task_id]
    finally:
        release.set()


@pytest.mark.parametrize("status", ["completed", "blocked", "partial", "failed", "cancelled"])
def test_status_is_durable_before_the_terminal_event_is_observed(client, monkeypatch, status):
    task_id = create(client)

    class Pipeline:
        async def run(self, task_id, task):
            yield {"type": "result", "data": {"task_id": task_id, "status": status, "task_type": "guidance"}}

    monkeypatch.setattr(workflow, "build_default_guidance_pipeline", lambda *a, **kw: Pipeline())

    async def receive():
        stream = workflow.run_guidance_workflow(task_id, routes.task_manager.get_task(task_id))
        try:
            event = await anext(stream)
            assert event["data"]["status"] == status
            assert json.loads(saved(task_id).read_bytes())["status"] == status
        finally:
            await stream.aclose()

    asyncio.run(receive())


@pytest.mark.parametrize("terminal", [None, {}, {"status": "running"}, {"status": "made_up"}])
def test_missing_or_unrecognized_result_never_defaults_to_completed(client, monkeypatch, terminal):
    task_id = create(client)

    class Pipeline:
        async def run(self, task_id, task):
            yield {"type": "progress", "data": {"progress": 0.1}}
            if terminal is not None:
                yield {"type": "result", "data": terminal}

    monkeypatch.setattr(workflow, "build_default_guidance_pipeline", lambda *a, **kw: Pipeline())

    async def collect():
        return [event async for event in workflow.run_guidance_workflow(task_id, routes.task_manager.get_task(task_id))]

    events = asyncio.run(collect())
    assert json.loads(saved(task_id).read_bytes())["status"] == "failed"
    assert events[-1]["type"] == "result" and events[-1]["data"]["status"] == "failed"
    assert events[-1]["data"]["error_message"]


@pytest.mark.parametrize("status,started", [("pending", True), ("running", True), ("running", False)])
def test_interrupted_task_never_reuses_stale_completion_or_starts_again(client, monkeypatch, status, started):
    task_id = create(client)
    routes.task_manager.update_task_fields(task_id, status=status, auto_started=started)
    routes.task_manager.cleanup(task_id)
    stale = {"type": "result", "data": {"task_id": task_id, "status": "completed", "paper_path": "stale.md"}}
    asyncio.run(ws.redis_manager.publish_message(task_id, stale))
    monkeypatch.setattr(ws, "run_workflow", lambda *a: pytest.fail("interrupted task restarted"))
    url = f"/api/tasks/{task_id}"
    info = client.get(url).json()
    assert info["status"] == "failed" and info["error_code"] == "TASK_INTERRUPTED"
    assert "中断" in info["error_message"]
    messages = client.get(url + "/messages").json()["messages"]
    assert stale not in messages
    terminal = run_task(client, task_id)
    assert terminal == messages[-1]
    assert terminal["data"]["status"] == "failed" and "中断" in terminal["data"]["error_message"]
    assert ws.redis_manager.get_task_messages(task_id)[0]["payload"] == stale


def test_late_cancel_does_not_replace_a_finished_task_before_worker_cleanup(client):
    task_id = create(client)
    routes.task_manager.update_status(task_id, TaskStatus.COMPLETED)
    routes.task_manager._workflow_tasks[task_id] = None
    assert client.delete(f"/api/tasks/{task_id}").status_code == 400
    assert json.loads(saved(task_id).read_bytes())["status"] == "completed"
    assert ws.redis_manager.get_task_messages(task_id) == []


def test_cancellation_while_working_records_exactly_one_terminal_receipt(client, monkeypatch):
    task_id = create(client)
    release, calls = suspend(monkeypatch)
    url = f"/api/tasks/{task_id}"
    try:
        with client.websocket_connect(f"/ws/{task_id}") as stream:
            assert stream.receive_json()["type"] == "progress"
            assert client.delete(url).status_code == 200
            assert receive_terminal(stream)["type"] == "cancelled"
    finally:
        release.set()
    log = [row["payload"] for row in ws.redis_manager.get_task_messages(task_id)]
    assert [e["type"] for e in log] == ["progress", "cancelled"]
    assert run_task(client, task_id)["type"] == "cancelled" and calls == [task_id]


def test_unwritable_start_receipt_stops_before_any_workflow_or_overwrite(client, monkeypatch):
    import os

    task_id = create(client)
    target = saved(task_id)
    before = target.read_bytes()
    calls = []
    original = os.replace

    def fail(source, destination, *a, **kw):
        if Path(destination).resolve() == target.resolve():
            raise PermissionError("locked task record")
        return original(source, destination, *a, **kw)

    async def should_not_start(*args, **kwargs):
        calls.append(args)
        yield {"type": "result", "data": {"status": "failed"}}

    monkeypatch.setattr(os, "replace", fail)
    monkeypatch.setattr(ws, "run_workflow", should_not_start)
    terminal = run_task(client, task_id)
    assert calls == [] and terminal["type"] == "error"
    assert "保存" in terminal["message"] and "未启动" in terminal["message"]
    assert not routes.task_manager.get_task(task_id).get("auto_started")
    assert target.read_bytes() == before


def test_an_upload_cannot_commit_after_a_task_started_during_async_read(client):
    task_id = client.post("/api/tasks", json={"task_type": "guidance", "question": "题面"}).json()["task_id"]

    class SlowFile:
        filename = "late.csv"

        async def read(self, *args):
            routes.task_manager.update_task_fields(task_id, auto_started=True, status="running")
            return b"not part of initial inputs"

    with pytest.raises(routes.HTTPException) as error:
        asyncio.run(routes.upload_dataset(task_id, SlowFile(), purpose="supplementary_data"))
    assert error.value.status_code == 409
    assert not (saved(task_id).parent / "data/late.csv").exists()


def test_unhandled_worker_error_reports_the_same_failure_to_reconnect_without_retry(client, monkeypatch):
    task_id = create(client)
    calls = []

    async def crashing(*args, **kwargs):
        calls.append(args)
        yield {"type": "progress", "data": {"progress": 0.05}}
        raise RuntimeError("private transport details")

    monkeypatch.setattr(ws, "run_workflow", crashing)
    event = run_task(client, task_id)
    assert event["data"]["status"] == "failed" and event["data"]["error_message"]
    assert "private transport details" not in str(event)
    assert run_task(client, task_id) == event and len(calls) == 1
    assert client.get(f"/api/tasks/{task_id}").json()["error_code"] == event["data"]["error_code"]
