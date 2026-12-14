import hashlib
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes, ws
from app.config.setting import settings
from app.guidance import workflow
from test_scipy_milp_guidance import QUESTION, ScriptedIntegerExample


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(workflow, "LLM", ScriptedIntegerExample)
    monkeypatch.setattr(routes.task_manager, "_active_tasks", {})
    monkeypatch.setattr(routes.task_manager, "_workflow_tasks", {})
    message_dir = tmp_path / "messages"
    message_dir.mkdir()
    monkeypatch.setattr(ws.redis_manager, "_message_log_dir", str(message_dir))
    monkeypatch.setattr(ws.redis_manager, "_use_memory", True)
    monkeypatch.setattr(ws.redis_manager, "_memory_channels", {})
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.include_router(ws.router, prefix="/ws")
    with TestClient(app) as client:
        yield client


def run_task(client, task_id):
    with client.websocket_connect(f"/ws/{task_id}") as socket:
        while True:
            event = socket.receive_json()
            if event.get("type") in {"result", "error", "cancelled"}:
                return event


@pytest.mark.parametrize("with_data", [False, True])
def test_pasted_question_through_api_and_background_guidance(client, with_data):
    question = QUESTION.read_text(encoding="utf-8").strip()
    response = client.post("/api/tasks", json={"task_type": "guidance", "question": question, "expect_files": with_data})
    assert response.status_code == 200
    task = response.json()
    root = Path(task["work_dir"])
    if with_data:
        uploaded = client.post(f"/api/tasks/{task['task_id']}/upload", data={"purpose": "supplementary_data"},
                               files={"file": ("观测.csv", "编号,值\n甲,3".encode())})
        assert uploaded.status_code == 200
    result = run_task(client, task["task_id"])
    assert result["data"]["status"] == "completed", result["data"].get("error_message")
    original = json.loads((root / "input_catalog.json").read_bytes())
    assert (root / original["source_file"]).read_bytes() == question.encode("utf-8")
    assert original["source_sha256"] == hashlib.sha256(question.encode("utf-8")).hexdigest()
    assert any("非负整数" in b["text"] for b in original["blocks"])
    assert all(b["source_ref"].startswith(original["source_file"] + "#") for b in original["blocks"])
    facts = json.loads((root / "problem_spec.json").read_bytes())["locked_facts"]
    assert all(ref.startswith(original["source_file"] + "#") for fact in facts for ref in fact["source_refs"])
    if with_data:
        assert "data/观测.csv" in [item["source_ref"] for item in json.loads(
            (root / "evidence_profile.json").read_bytes())["evidence"]]


def test_uploaded_original_keeps_priority_and_distinct_pasted_request(client):
    note = "请在最终报告中核对每条约束。"
    response = client.post("/api/tasks", json={"task_type": "guidance", "question": note, "expect_files": True})
    task = response.json()
    root = Path(task["work_dir"])
    original = QUESTION.read_bytes()
    for _ in range(2):
        uploaded = client.post(f"/api/tasks/{task['task_id']}/upload", data={"purpose": "question_source"},
                               files={"file": ("question.txt", original)})
        assert uploaded.status_code == 200
    result = run_task(client, task["task_id"])
    assert result["data"]["status"] == "completed", result["data"].get("error_message")
    catalog = json.loads((root / "input_catalog.json").read_bytes())
    assert catalog["source_file"] == "inputs/question/question.txt"
    assert (root / catalog["source_file"]).read_bytes() == original
    trace = [p for p in (root / "inputs").rglob("*.txt") if p.read_bytes() == note.encode("utf-8")]
    assert len(trace) == 1
    assert all(note not in block["text"] for block in catalog["blocks"])
    summary = json.loads((root / "problem_spec.json").read_bytes())["task_summary"]
    assert note in summary and "补充" in summary and "-x + y" in summary
    manifest = json.loads((root / "execution_manifest.json").read_bytes())
    assert manifest["source_files_sha256"].get("inputs/form/question.txt") == hashlib.sha256(note.encode()).hexdigest()
    assert note in client.get(f"/api/tasks/{task['task_id']}/delivery").json()["question"]


def test_empty_question_still_requires_a_source(client):
    assert client.post("/api/tasks", json={"task_type": "guidance", "question": "  "}).status_code == 400
    task = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True}).json()
    assert not (Path(task["work_dir"]) / "input_catalog.json").exists()


@pytest.mark.parametrize("project", [False, True])
def test_all_requested_optimal_points_are_visible_in_report_and_card(client, monkeypatch, project):
    import test_scipy_milp_guidance as example

    proposal = example._proposal

    def fields(facts):
        model = proposal(facts)
        sub = model["subproblems"][0]
        base, = sub["final_answers"]
        sub["final_answers"] = [
            {**base, "id": field, "value_ref": "solution." + field}
            for field in ["objective_value", "decision_values"]
        ]
        return model

    if project:
        monkeypatch.setattr(example, "_proposal", fields)
    question = QUESTION.read_text("utf-8") + "\n请另列出全部最优解，并判断最优解是否唯一。"
    task = client.post("/api/tasks", json={"task_type": "guidance", "question": question}).json()
    url = f"/api/tasks/{task['task_id']}"
    assert run_task(client, task["task_id"])["data"]["status"] == "completed"
    markdown = client.get(url + "/guidance.md").text
    card = str(client.get(url + "/delivery").json()["answers"])
    for text in (markdown, card):
        assert text.count("(1, 2)、(2, 2)") == 1, text[-800:]
        assert "最优解共 2 个" in text
    if project:
        assert "#/supporting_outputs/integer_optimum/solution" in markdown


def test_catalog_publication_failure_restores_primary_and_catalog(client, monkeypatch):
    task = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True}).json()
    url = f"/api/tasks/{task['task_id']}/upload"
    root = Path(task["work_dir"])
    assert client.post(url, data={"purpose": "question_source"},
                       files={"file": ("question.txt", QUESTION.read_bytes())}).status_code == 200
    original = (root / "input_catalog.json").read_bytes()
    replace = Path.replace

    def fail_catalog(self, target):
        if target == root / "input_catalog.json":
            raise PermissionError("test busy file")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_catalog)
    response = client.post(url, data={"purpose": "question_source"}, files={"file": ("question.txt", b"changed")})
    assert response.status_code == 500
    assert (root / "inputs/question/question.txt").read_bytes() == QUESTION.read_bytes()
    assert (root / "input_catalog.json").read_bytes() == original


@pytest.mark.parametrize("change", ["same-value-source", "delete", "duplicate"])
def test_parameter_table_requires_each_approved_reference_even_when_values_coincide(client, monkeypatch, change):
    from app.guidance import guidance_stage

    original = guidance_stage.render_verified_guidance

    def altered(**kwargs):
        text = original(**kwargs)
        row = next((line for line in text.splitlines() if line.startswith("| resource_a | — |")), None)
        if not row:
            return text
        assert "12.0" in row and "#locked_facts/resource_a" in row
        wrong = {"same-value-source": row.replace("#locked_facts/resource_a", "#locked_facts/resource_b"),
                 "delete": "", "duplicate": row + "\n" + row}[change]
        return text.replace(row, wrong)

    monkeypatch.setattr(guidance_stage, "render_verified_guidance", altered)
    task = client.post("/api/tasks", json={"task_type": "guidance", "question": QUESTION.read_text("utf-8")}).json()
    assert run_task(client, task["task_id"])["data"]["status"] == "blocked"
    audit = json.loads((Path(task["work_dir"]) / "guidance_audit_report.json").read_bytes())
    assert "parameter_table_mismatch" in {block["type"] for block in audit["blocks"]}
    assert not client.get(f"/api/tasks/{task['task_id']}/delivery").json()["answers"]


@pytest.mark.parametrize(("name", "bad"), [
    ("question.txt", b"x <= 1\xff2"), ("question.txt", b"   \n"), ("question.txt", b"x <= 1\x002"),
    ("question.md", "x <= 1\ufffd2".encode()), ("question.pdf", b"oops"), ("question.docx", b"oops"),
])
def test_unreadable_upload_does_not_change_the_registered_source(client, name, bad):
    task = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True}).json()
    url = f"/api/tasks/{task['task_id']}/upload"
    root = Path(task["work_dir"])
    original = QUESTION.read_bytes()
    assert client.post(url, data={"purpose": "question_source"},
                       files={"file": ("question.txt", original)}).status_code == 200
    catalog = (root / "input_catalog.json").read_bytes()
    response = client.post(url, data={"purpose": "question_source"}, files={"file": (name, bad)})
    assert response.status_code == 400 and "detail" in response.json()
    assert list((root / "inputs/question").iterdir()) == [root / "inputs/question/question.txt"]
    assert (root / "inputs/question/question.txt").read_bytes() == original
    assert (root / "input_catalog.json").read_bytes() == catalog


def test_replacing_primary_upload_with_utf8_bom_keeps_exact_bytes_and_updates_the_catalog(client):
    task = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True}).json()
    root = Path(task["work_dir"])
    url = f"/api/tasks/{task['task_id']}/upload"
    new = b"\xef\xbb\xbf" + "原文的修订版本。".encode()
    for content in ("题目背景。".encode(), new):
        response = client.post(url, data={"purpose": "question_source"}, files={"file": ("question.txt", content)})
        assert response.status_code == 200
    catalog = json.loads((root / "input_catalog.json").read_bytes())
    assert (root / catalog["source_file"]).read_bytes() == new
    assert catalog["blocks"][0]["text"] == "原文的修订版本。"
    assert catalog["source_sha256"] == hashlib.sha256(new).hexdigest()


@pytest.mark.parametrize("bad", ["x <= 1\x002", "x <= 1\ufffd2", "\ufeff"])
def test_unreadable_pasted_question_returns_a_clear_client_error(client, bad):
    response = client.post("/api/tasks", json={"task_type": "guidance", "question": bad})
    assert response.status_code == 400 and "题面" in response.json()["detail"]


def test_uploaded_integer_question_cannot_hide_a_conflicting_user_limit(client):
    extra = "请额外要求 y 不超过 1。"
    task = client.post("/api/tasks", json={"task_type": "guidance", "question": extra, "expect_files": True}).json()
    url = f"/api/tasks/{task['task_id']}"
    assert client.post(url + "/upload", data={"purpose": "question_source"},
                       files={"file": ("question.txt", QUESTION.read_bytes())}).status_code == 200
    event = run_task(client, task["task_id"])
    assert event["data"]["status"] == "blocked"
    rejected = client.get(url + "/delivery").json()
    assert not rejected["answers"] and extra in rejected["question"]
    assert any("重新建模" in line for line in rejected["missing"])
    assert "## 最终答案与应填表格" not in client.get(url + "/guidance.md").text


def test_unconfirmed_condition_is_explained_and_reformulating_keeps_the_old_task(client):
    original = QUESTION.read_text(encoding="utf-8")
    unclear = original + "\n另有约束，第一种产品的数量必须满足工艺要求。"
    task = client.post("/api/tasks", json={"task_type": "guidance", "question": unclear}).json()
    url = f"/api/tasks/{task['task_id']}"
    assert run_task(client, task["task_id"])["data"]["status"] == "blocked"
    before = client.get(url + "/delivery").json()
    assert not before["answers"] and "题面" in str(before["missing"]) and "工艺要求" in str(before["missing"])
    amended = original + "\n约束：x >= 0。"
    child = client.post(url + "/remodel", json={"question": amended}).json()
    assert run_task(client, child["task_id"])["data"]["status"] == "completed"
    after = client.get(f"/api/tasks/{child['task_id']}/delivery").json()
    assert after["parent_task_id"] == task["task_id"] and "目标值 = 2" in str(after["answers"])
    assert client.get(url + "/delivery").json() == before


def test_upload_only_pipeline_uses_selected_original_after_an_appendix(client):
    task = client.post("/api/tasks", json={"task_type": "guidance", "expect_files": True}).json()
    root = Path(task["work_dir"])
    appendix = "附录：符号表。".encode("utf-8")
    for name, content in [("附录.txt", appendix), ("原题.txt", QUESTION.read_bytes()), ("附录.txt", appendix)]:
        reply = client.post(f"/api/tasks/{task['task_id']}/upload", data={"purpose": "question_source"},
                            files={"file": (name, content)})
        assert reply.status_code == 200
    result = run_task(client, task["task_id"])
    assert result["data"]["status"] == "completed", result["data"].get("error_message")
    catalog = json.loads((root / "input_catalog.json").read_bytes())
    assert catalog["source_file"] == "inputs/question/原题.txt"
    assert not (root / "inputs/form").exists()
    assert json.loads((root / "problem_spec.json").read_bytes())["task_summary"] == QUESTION.read_text(encoding="utf-8").strip()


def test_pasted_source_keeps_request_bytes_including_line_endings(client):
    question = "\r\n  变量甲为非负整数。\r\n请报告甲的上界。  \r\n"
    task = client.post("/api/tasks", json={"task_type": "guidance", "question": question}).json()
    root = Path(task["work_dir"])
    catalog = json.loads((root / "input_catalog.json").read_bytes())
    assert (root / catalog["source_file"]).read_bytes() == question.encode("utf-8")
    restored = json.loads((root / "task_info.json").read_bytes())
    assert restored["pasted_question_sha256"] == catalog["source_sha256"]
    assert restored["input_catalog_ref"] == "input_catalog.json"


def test_old_unstarted_text_task_recovers_from_its_saved_question(client, tmp_path):
    root = tmp_path / "legacy-pasted"
    root.mkdir()
    question = QUESTION.read_text(encoding="utf-8")
    saved = {"task_id": root.name, "task_type": "guidance", "status": "pending", "question": question,
             "work_dir": str(root), "source_question": "", "source_question_file": ""}
    (root / "task_info.json").write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    assert run_task(client, root.name)["data"]["status"] == "completed"
    catalog = json.loads((root / "input_catalog.json").read_bytes())
    assert (root / catalog["source_file"]).read_bytes() == question.encode("utf-8")
    restored = json.loads((root / "task_info.json").read_bytes())
    assert restored["pasted_question_sha256"] == catalog["source_sha256"]
    assert restored["input_catalog_ref"] == "input_catalog.json"


def test_changed_registered_source_is_not_replaced_by_task_summary(client):
    task = client.post("/api/tasks", json={"task_type": "guidance", "question": "这是原文。"}).json()
    root = Path(task["work_dir"])
    catalog = json.loads((root / "input_catalog.json").read_bytes())
    (root / catalog["source_file"]).write_bytes("被替换的文字。".encode("utf-8"))
    result = run_task(client, task["task_id"])
    assert result["data"]["status"] == "failed" and "摘要" in result["data"]["error_message"]
    assert (root / catalog["source_file"]).read_bytes() == "被替换的文字。".encode("utf-8")


def test_publishing_a_pasted_source_never_overwrites_an_existing_original(tmp_path):
    from app.services.source_ingest import ingest_pasted_question, SourceIngestError, PASTED_QUESTION_PATH

    path = tmp_path / PASTED_QUESTION_PATH
    path.parent.mkdir(parents=True)
    path.write_bytes(b"original")
    task = {"work_dir": str(tmp_path), "source_question": "changed"}
    with pytest.raises(SourceIngestError, match="不一致"):
        ingest_pasted_question(task)
    assert path.read_bytes() == b"original"
    restored = ingest_pasted_question({**task, "source_question": "original"})
    assert restored["pasted_question_sha256"] == hashlib.sha256(b"original").hexdigest()
