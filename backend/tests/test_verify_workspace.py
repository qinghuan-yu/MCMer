"""Audit the bytes delivered by the public workspace route, without runner artifacts."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.api import routes
from test_guidance_text_entry import client, run_task
from test_verify_ortools_simple_mip import publish_offline_example


def _download(root, monkeypatch, filename="workspace.zip"):
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    task = {"task_id": root.name, "work_dir": str(root), "status": "completed"}
    monkeypatch.setattr(routes.task_manager, "get_task", lambda _: task)
    with TestClient(app) as client:
        return client.get(f"/api/tasks/{root.name}/{filename}")


def _integer_workspace(root, monkeypatch):
    publish_offline_example(root, monkeypatch, ("optimum",))
    return _download(root, monkeypatch)


def _run_archive(path, *args):
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "scripts.verify_workspace", str(path), *args],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, encoding="utf-8",
        timeout=60, check=False,
    )
    assert result.stdout, result.stderr
    receipt = json.loads(result.stdout)
    assert result.returncode == (0 if receipt["passed"] else 1), result.stderr
    return receipt


def test_download_has_external_digest_terminal_state_and_no_private_runtime_files(tmp_path, monkeypatch):
    root = tmp_path / "integer"
    publish_offline_example(root, monkeypatch, ("optimum",))
    for name in ("task_info.json", ".env", "config.json", "api/001_request.json", "logs/task.log",
                 "settings.json", ".recovery/foo.json", "workspace_manifest.json"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("private-canary", encoding="utf-8")
    response = _download(root, monkeypatch)
    assert response.status_code == 200, response.text
    assert response.headers.get("X-Workspace-SHA256") == sha256(response.content).hexdigest()
    path = tmp_path / "user.zip"
    path.write_bytes(response.content)
    with ZipFile(path) as z:
        assert not any(b"private-canary" in z.read(k) for k in z.namelist())
        assert z.namelist().count("workspace_manifest.json") == 1
        manifest = json.loads(z.read("workspace_manifest.json"))
        assert manifest["task_status"] == "completed"
        assert manifest["runtime_versions"]["python"]
        assert manifest["runtime_versions"]["scipy"]
        assert manifest["runtime_versions"] == json.loads(z.read("workspace_runtime.json"))
        execution = json.loads(z.read("execution_manifest.json"))
        assert execution["output_files_sha256"]["workspace_runtime.json"] == sha256(z.read("workspace_runtime.json")).hexdigest()
        assert manifest["guidance_sha256"] == sha256(z.read("guidance.md")).hexdigest()
        assert manifest["artifact_groups"]["execution_manifest"] == ["execution_manifest.json"]


def _example_download(client, example):
    created = client.post("/api/tasks", json={"task_type": "guidance", "offline_example": example})
    assert created.status_code == 200, created.text
    task_id = created.json()["task_id"]
    result = run_task(client, task_id)
    assert result["data"]["status"] == "completed", result
    response = client.get(f"/api/tasks/{task_id}/workspace.zip")
    assert response.status_code == 200, response.text
    assert response.headers["X-Workspace-SHA256"] == sha256(response.content).hexdigest()
    return task_id, response


def test_same_publication_has_the_same_digest_on_later_downloads(client, monkeypatch):
    import time
    import zipfile
    from types import SimpleNamespace

    task_id, first = _example_download(client, "integer")
    # Change only the ZIP writer's clock, without sleeping or touching the signed files.
    later = time.time() + 86_400
    monkeypatch.setattr(zipfile, "time", SimpleNamespace(
        localtime=lambda *args: time.localtime(later), time=lambda: later,
    ))
    second = client.get(f"/api/tasks/{task_id}/workspace.zip")
    assert second.status_code == 200
    with ZipFile(BytesIO(first.content)) as original, ZipFile(BytesIO(second.content)) as next_day:
        assert original.namelist() == next_day.namelist()
        assert all(original.read(k) == next_day.read(k) for k in original.namelist())
    assert second.headers["X-Workspace-SHA256"] == first.headers["X-Workspace-SHA256"]
    assert first.content == second.content


def test_original_integer_zip_recalculates_without_runner_files(tmp_path, client):
    task_id, response = _example_download(client, "integer")
    path = tmp_path / "integer.zip"
    path.write_bytes(response.content)
    receipt = _run_archive(path)
    assert receipt["passed"], receipt.get("reason")
    assert receipt["task_id"] == task_id and receipt["task_status"] == "completed"
    assert receipt["archive_sha256"] == sha256(response.content).hexdigest()
    assert not receipt["external_digest_checked"]
    proof, = receipt["calculations"]
    assert proof["decisions"] == {"x": 3, "y": 2}
    assert proof["objective"] == "23" and proof["feasible_count"] == 12 and proof["optimal_count"] == 1


def test_workbook_zip_recalculates_exact_coefficients(tmp_path, client):
    from openpyxl import load_workbook
    from scripts.verify_workspace import verify_workspace

    task_id, response = _example_download(client, "regression")
    path = tmp_path / "linear fit.zip"
    path.write_bytes(response.content)
    digest = response.headers["X-Workspace-SHA256"]
    receipt = _run_archive(path, "--sha256", digest)
    assert receipt["passed"] and receipt["external_digest_checked"], receipt.get("reason")
    assert receipt["task_id"] == task_id
    calculation, = receipt["calculations"]
    assert calculation["coefficients"] == {"intercept": "33001/11000", "slope": "5501/11000"}
    assert calculation["observations"] == 11
    assert not _run_archive(path, "--sha256", "0" * 64)["passed"]

    def change_observations(files, manifest):
        original = "data/observations.xlsx"
        book = load_workbook(BytesIO(files[original]))
        book["observations"]["B2"].value += 1
        changed = BytesIO()
        book.save(changed)
        book.close()
        files[original] = changed.getvalue()

    _repack(response.content, path, change_observations)
    edited = verify_workspace(path)
    assert not edited["passed"] and "original_inputs" in edited["reason"]


@pytest.mark.parametrize(("name", "group"), [
    ("guidance.md", "guidance"),
    ("model_ir.json", "model_ir"),
    ("model_review.json", "model_reviews"),
    ("verification_report.json", "verification_reports"),
])
def test_changed_evidence_is_not_repackaged_as_completed(tmp_path, monkeypatch, name, group):
    root = tmp_path / "integer"
    publish_offline_example(root, monkeypatch, ("optimum",))
    (root / name).write_text("changed", encoding="utf-8")
    response = _download(root, monkeypatch)
    assert response.status_code == 409
    assert group in response.json()["detail"]["missing_required_groups"]


def test_markdown_download_checks_published_digest(tmp_path, monkeypatch):
    root = tmp_path / "integer"
    publish_offline_example(root, monkeypatch, ("optimum",))
    assert _download(root, monkeypatch, "guidance.md").status_code == 200
    (root / "guidance.md").write_text("changed", encoding="utf-8")
    assert _download(root, monkeypatch, "guidance.md").status_code == 409


def _repack(content, path, mutate, *, refresh=True):
    with ZipFile(BytesIO(content)) as original:
        files = {name: original.read(name) for name in original.namelist()}
    manifest = json.loads(files.pop("workspace_manifest.json"))
    mutate(files, manifest)
    if refresh:
        manifest["files"] = [
            {"path": name, "size_bytes": len(value), "sha256": sha256(value).hexdigest()}
            for name, value in files.items()
        ]
    with ZipFile(path, "w") as z:
        for name, value in files.items():
            z.writestr(name, value)
        z.writestr("workspace_manifest.json", json.dumps(manifest))


def test_rewriting_inventory_cannot_hide_inconsistent_publication(tmp_path, monkeypatch):
    from scripts.verify_workspace import verify_workspace

    response = _integer_workspace(tmp_path / "integer", monkeypatch)
    assert response.status_code == 200
    path = tmp_path / "changed.zip"
    path.write_bytes(response.content)
    original = verify_workspace(path)
    assert original["passed"], original.get("reason")

    def rewrite_report(files, manifest):
        text = files["guidance.md"]
        assert b"| x | 3.0 |" in text
        files["guidance.md"] = text.replace(b"| x | 3.0 |", b"| x | 9.0 |")
        manifest["guidance_sha256"] = sha256(files["guidance.md"]).hexdigest()
        audit = json.loads(files["guidance_audit_report.json"])
        audit["guidance_sha256"] = manifest["guidance_sha256"]
        files["guidance_audit_report.json"] = json.dumps(audit).encode()

    def change_model(files, manifest):
        model = json.loads(files["model_ir.json"])
        model["model_id"] = "some-other-task"
        files["model_ir.json"] = json.dumps(model).encode()

    for edit in (
        rewrite_report, change_model,
        lambda f, m: f.pop("model_review.json"),
        lambda f, m: f.update({"inputs/question/question.txt": b"different question"}),
        lambda f, m: f.update({"result_registry.json": b"{}"}),
        lambda f, m: m.update(task_status="blocked"),
        lambda f, m: f.update({"../escaped": b"untrusted"}),
    ):
        _repack(response.content, path, edit)
        receipt = verify_workspace(path)
        assert not receipt["passed"] and receipt["reason"], (edit, receipt)

    _repack(response.content, path, lambda f, m: f.update({"notebook.ipynb": b"changed"}), refresh=False)
    assert not verify_workspace(path)["passed"]
    assert not (tmp_path / "escaped").exists()


def test_diagnostic_zip_does_not_export_an_altered_report(client):
    task = client.post("/api/tasks", json={"offline_example": "missing"}).json()
    url = f"/api/tasks/{task['task_id']}/workspace.zip"
    assert run_task(client, task["task_id"])["data"]["status"] == "blocked"
    assert client.get(url).status_code == 200
    (Path(task["work_dir"]) / "guidance.md").write_text("unreviewed answer", encoding="utf-8")
    assert client.get(url).status_code == 409


def test_new_data_cannot_be_added_to_a_published_archive(tmp_path, monkeypatch):
    root = tmp_path / "integer"
    publish_offline_example(root, monkeypatch, ("optimum",))
    (root / "data").mkdir(exist_ok=True)
    (root / "data" / "unregistered.txt").write_bytes(b"not part of the original problem")
    response = _download(root, monkeypatch)
    assert response.status_code == 409
    assert "original_inputs" in response.json()["detail"]["missing_required_groups"]
