"""Exercise the mounted output route against temporary, local workspaces."""
import json
from contextlib import closing
from pathlib import Path
from runpy import run_path

import pytest
from fastapi.testclient import TestClient

from app.artifacts.workspace_archive import publication_files_sha256
from app.config.setting import settings
from test_workbench_delivery import client, create, offline, run_task


def _output_client(monkeypatch):
    # Use the actual mount, bound to the fixture's work directory. Skip Redis startup.
    monkeypatch.setenv("IGNORE_SYSTEM_PROXY", "false")
    app = run_path(str(Path(__file__).parents[1] / "app/main.py"))["app"]
    return closing(TestClient(app))


@pytest.fixture
def output(offline, monkeypatch):
    with _output_client(monkeypatch) as http:
        yield http


def test_static_result_and_notebook_recheck_the_same_publication(offline, output):
    task_id = create(offline, "integer")
    assert run_task(offline, task_id)["data"]["status"] == "completed"
    api = f"/api/tasks/{task_id}"
    root = Path(offline.get(api).json()["work_dir"])
    base = f"/output/{task_id}/"
    names = ("guidance.md", "res.md", "notebook.ipynb")
    for name in names:
        reply = output.get(base + name)
        assert reply.status_code == 200 and reply.content == (root / name).read_bytes()
        assert "no-cache" in reply.headers.get("cache-control", "")
    etag = reply.headers["etag"]
    (root / "guidance.md").write_bytes(b"changed report")
    assert offline.get(api + "/guidance.md").status_code == 409
    replies = [output.get(base + name) for name in names]
    replies += [output.head(base + "notebook.ipynb"),
                output.get(base + "notebook.ipynb", headers={"If-None-Match": etag})]
    assert [r.status_code for r in replies] == [409] * len(replies)
    assert "重新核验" in replies[0].text and "changed report" not in replies[0].text


def test_static_results_only_use_the_registered_files(offline, output):
    task_id = create(offline, "integer")
    assert run_task(offline, task_id)["data"]["status"] == "completed"
    root = Path(offline.get(f"/api/tasks/{task_id}").json()["work_dir"])
    base = f"/output/{task_id}/"
    (root / "res.md").write_bytes(b"unverified duplicate")
    (root / "res_v2.md").write_bytes(b"unverified revision")
    assert output.get(base + "res.md").content == (root / "guidance.md").read_bytes()
    assert output.get(base + "res_v2.md").status_code == 404
    (root / "figures").mkdir(exist_ok=True)
    (root / "figures" / "extra.svg").write_bytes(b"unregistered figure")
    assert output.get(base + "figures/extra.svg").status_code == 409
    assert output.get(base + "guidance.md").status_code == 409


def test_static_figure_and_diagnostic_follow_publication_checks(offline, output):
    task_id = create(offline, "missing")
    assert run_task(offline, task_id)["data"]["status"] == "blocked"
    root = Path(offline.get(f"/api/tasks/{task_id}").json()["work_dir"])
    # This example has no chart. Record a chart as part of the fixture's publication.
    chart = root / "figures" / "diagnostic.svg"
    chart.parent.mkdir(exist_ok=True)
    chart.write_bytes(b"<svg/>")
    audit = root / "guidance_audit_report.json"
    receipt = json.loads(audit.read_bytes())
    receipt["published_files_sha256"] = publication_files_sha256(root)
    audit.write_text(json.dumps(receipt), encoding="utf-8")
    base = f"/output/{task_id}/"
    assert output.get(base + "figures/diagnostic.svg").content == chart.read_bytes()
    assert output.get(base + "guidance.md").status_code == 200
    chart.write_bytes(b"changed figure")
    assert output.get(base + "figures/diagnostic.svg").status_code == 409
    assert output.get(base + "guidance.md").status_code == 409


@pytest.mark.parametrize("kind", ["writing", "polish", "guidance"])
def test_old_projects_and_polish_keep_their_files(output, tmp_path, kind):
    root = tmp_path / kind
    root.mkdir()
    info = {"task_id": kind, "task_type": kind, "status": "completed", "work_dir": str(root)}
    (root / "task_info.json").write_text(json.dumps(info), encoding="utf-8")
    name = "guidance.md" if kind == "guidance" else "res_v2.md"
    (root / name).write_bytes(b"historical document")
    assert output.get(f"/output/{kind}/{name}").content == b"historical document"


def test_static_mount_exists_when_startup_creates_the_workspace(tmp_path, monkeypatch):
    work = tmp_path / "first-run"
    monkeypatch.setattr(settings, "WORK_DIR", str(work))
    with _output_client(monkeypatch) as http:
        # The real lifespan creates WORK_DIR after the module has been imported.
        document = work / "paper" / "res.md"
        document.parent.mkdir(parents=True)
        document.write_bytes(b"first document")
        assert http.get("/output/paper/res.md").content == b"first document"


@pytest.mark.parametrize("status", ["cancelled", "failed", "pending"])
def test_an_orphaned_report_is_not_offered_after_interruption(offline, output, status):
    from app.api.routes import task_manager

    task_id = create(offline, "integer")
    assert run_task(offline, task_id)["data"]["status"] == "completed"
    task_manager.update_task_fields(task_id, status=status, auto_started=status != "pending")
    api = f"/api/tasks/{task_id}"
    history = f"/api/history/{task_id}"
    assert not offline.get(api + "/delivery").json()["answers"]
    assert all(not row["has_paper"] and not row["has_guidance"] and not row["has_notebook"]
               for row in offline.get("/api/history").json()["tasks"] if row["task_id"] == task_id)
    context = offline.get(history).json()
    assert not any(context.get(key) for key in ("guidance", "latest_guidance", "paper", "latest_paper",
                                               "markdown_path", "audit_status", "verification_layers"))
    assert all(offline.get(url).status_code == 409
               for url in (api + "/workspace.zip", api + "/guidance.md", history + "/paper"))
    assert offline.post(api + "/revise", json={"task_id": task_id, "feedback": "润色"}).status_code == 409
    assert output.get(f"/output/{task_id}/guidance.md").status_code == 409
    assert output.head(f"/output/{task_id}/notebook.ipynb").status_code == 409
    assert not any(event.get("data", {}).get("status") == "completed"
                   for event in offline.get(api + "/messages").json()["messages"])


def test_new_task_does_not_turn_into_an_unaudited_historical_file_when_receipts_disappear(offline, output):
    task_id = create(offline, "integer")
    assert run_task(offline, task_id)["data"]["status"] == "completed"
    api = f"/api/tasks/{task_id}"
    root = Path(offline.get(api).json()["work_dir"])
    for name in ("guidance_audit_report.json", "workspace_runtime.json"):
        (root / name).unlink()
    assert offline.get(api + "/guidance.md").status_code == 409
    assert offline.get(api + "/delivery").status_code == 409
    assert offline.get(f"/api/history/{task_id}").status_code == 409
    assert output.get(f"/output/{task_id}/guidance.md").status_code == 409
    assert offline.post(api + "/revise", json={"task_id": task_id, "feedback": "润色"}).status_code == 409


def test_static_download_never_serves_task_metadata_or_an_unpublished_upload(offline, output):
    task_id = create(offline, "integer")
    root = Path(offline.get(f"/api/tasks/{task_id}").json()["work_dir"])
    (root / "data/notes.csv").write_bytes(b"private observations")
    for name in ("task_info.json", "data/notes.csv", "inputs/form/question.txt"):
        assert output.get(f"/output/{task_id}/{name}").status_code in {404, 409}
