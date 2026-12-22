"""Public examples use the same HTTP, WebSocket, export and offline verification as user tasks."""
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile

import pytest

from app.api import routes
from scripts.public_trials import CASES
from test_guidance_text_entry import client, run_task
from test_workbench_delivery import offline, create


@pytest.mark.parametrize(("name", "mode", "answer"), [
    ("pails", "recorded_actions", "861"),
    ("norris", "recorded_actions", "1.0021168180"),
    ("cutting", "scripted_repair", "445"),
])
def test_public_case_delivery_and_frozen_cli(offline, tmp_path, name, mode, answer, monkeypatch, capsys):
    task = create(offline, name)
    url = f"/api/tasks/{task}"
    root = Path(offline.get(url).json()["work_dir"])
    case = json.loads((CASES / name / "case.json").read_bytes())
    assert hashlib.sha256((root / "inputs/question/question.txt").read_bytes()).hexdigest() == case["task_sha256"]
    assert not (root / "inputs/form/question.txt").exists()
    assert offline.post(url + "/upload", files={"file": ("observations.xlsx", b"test")}).status_code == 400
    event = run_task(offline, task)
    assert event["data"]["status"] == "completed", (event, (root / "guidance.md").read_text(encoding="utf8")[:800])
    summary = offline.get(url + "/delivery").json()
    assert summary["offline_example"] == name and summary["example_mode"] == mode
    row = next(t for t in offline.get("/api/history").json()["tasks"] if t["task_id"] == task)
    assert row["offline_example"] == name and not row["needs_reconciliation"]
    messages = offline.get(url + "/messages").json()["messages"]
    review = next(msg["data"] for msg in messages if msg.get("data", {}).get("stage") == "model_review")
    assert "独立审核模型" not in review["message"]
    assert ("模拟审核" if mode == "scripted_repair" else "回放") in review["message"]
    assert summary["live_status"] == "blocked" and summary["source_url"] == case["source_url"]
    assert "离线" in summary["example_note"] and "阻断" in summary["example_note"]
    assert answer in str(summary["answers"]), summary["answers"]
    assert offline.post(url + "/remodel", json={}).status_code == 400
    download = offline.get(url + "/workspace.zip")
    assert download.status_code == 200, download.text[:200]
    package = tmp_path / f"{name}.zip"
    package.write_bytes(download.content)
    digest = download.headers["X-Workspace-SHA256"]
    assert digest == hashlib.sha256(download.content).hexdigest()
    with ZipFile(package) as archive:
        assert json.loads(archive.read("offline_example.json"))["example_mode"] == mode
        report = archive.read("guidance.md").decode("utf-8")
        assert summary["example_note"] in report[:280]
        assert not any("actions.json" in s or "request.json" in s or "response.json" in s for s in archive.namelist())
        if name == "cutting":
            assert "脚本" in summary["example_note"]
            assert "原文解释与推导" in next(line for line in report.splitlines() if line.startswith("| F029 |"))
            assert "U001" in report and "720" in report and "原文直接给定" in report
            assert "模拟审核" in report and report.count("切割方式 | 六个面均需加工") == 1
            assert "independent reviewer accepted" not in report
            assert "independent reviewer accepted" not in archive.read("verification_report.json").decode("utf-8")
        else:
            assert "原模型动作" in summary["example_note"]
            receipt = json.loads((CASES / name / "live_receipt.json").read_bytes())
            for artifact in ["input_catalog.json", "problem_spec.json", "approved_model_ir.json"]:
                assert hashlib.sha256(archive.read(artifact)).hexdigest() == receipt["digests"][artifact]
    assert run_task(offline, task) == event
    from scripts import check_public_case
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["check_public_case", name, str(package), "--sha256", digest])
    assert check_public_case.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] and payload["external_digest_checked"]
    assert payload["case_id"] == name and payload["independent"] and payload["example_mode"] == mode
    for other, checksum in [("cutting" if name != "cutting" else "pails", digest), (name, "0" * 64)]:
        monkeypatch.setattr(sys, "argv", ["check_public_case", other, str(package), "--sha256", checksum])
        assert check_public_case.main() == 1
        rejected = json.loads(capsys.readouterr().out)
        assert not rejected["passed"] and rejected["reason"] and "independent" not in rejected


@pytest.mark.parametrize("filename", ["inputs/question/question.txt", "data/Norris.csv", "data/other.csv"])
def test_changed_public_inputs_never_get_a_scripted_approval(offline, filename):
    task = create(offline, "norris")
    root = Path(routes.task_manager.get_task(task)["work_dir"])
    (root / filename).write_bytes(b"replacement")
    event = run_task(offline, task)
    assert event["data"]["status"] in {"failed", "blocked"}
    assert not (root / "model_review.json").exists()
    assert not (root / "execution_manifest.json").exists()


def test_offline_replay_is_not_a_way_to_send_custom_material(offline):
    for invalid in ({"expect_files": True}, {"question": "new question"}, {"source_question": "new source"}):
        resp = offline.post("/api/tasks", json={"task_type": "guidance", "offline_example": "pails", **invalid})
        assert resp.status_code == 400
    for field in ("paper_content", "polishing_requirements"):
        resp = offline.post("/api/tasks", json={"task_type": "guidance", "offline_example": "pails", field: "private"})
        assert resp.status_code == 422
        error, = resp.json()["detail"]
        assert error["type"] == "extra_forbidden" and error["loc"] == ["body", field]
