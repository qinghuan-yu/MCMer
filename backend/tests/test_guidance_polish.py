"""Previously published edits still depend on the original mathematical evidence."""
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api import routes
from app.utils import document_export
from test_document_retirement import archived_task
from test_guidance_text_entry import client, run_task


@pytest.fixture
def draft(client):
    source = client.post("/api/tasks", json={"offline_example": "integer"}).json()
    owner = source["task_id"]
    assert run_task(client, owner)["data"]["status"] == "completed"
    report = client.get(f"/api/history/{owner}/paper").json()["content"]
    return SimpleNamespace(owner=owner, root=Path(source["work_dir"]), original=report,
                           output=report.replace("# 建模指导方案", "# 建模指导", 1))


@pytest.mark.parametrize("old,new", [
    ("| objective_value | 23.0 |", "| objective_value | 823.0 |"),
    ("| x | 3.0 |", "| y | 3.0 |"),
    ("result_registry.json#optimum", "result_registry.json#invented"),
    ("最大化目标函数", "最小化目标函数"),
    ("决策变量取非负整数", "决策变量可以为负"),
    ("仍需人工确认题设假设", "已确认题设假设"),
    ("模拟审核", "真实审核"),
    ("唯一最优解 (x, y)", "唯一最优解 (y, x)"),
    ("# 建模指导方案", "# 建模指导方案\n\n各项结论对所有工况完全成立。"),
])
def test_archived_wording_cannot_replace_a_verified_fact(client, published, draft, old, new):
    # Even an updated document digest is insufficient when the verified body changed.
    assert old in draft.original
    data = draft.original.replace(old, new, 1).encode()
    (published.root / "res.md").write_bytes(data)
    routes.task_manager.update_task_fields(published.task_id, revision_sha256=sha256(data).hexdigest())
    assert client.get(published.history + "/paper").status_code == 409
    assert published.static.get(published.base + "res.md").status_code == 409
    assert (draft.root / "guidance.md").read_text(encoding="utf-8") == draft.original


@pytest.mark.parametrize("sync", [False, True])
def test_document_finalization_checks_normalized_bound_text_before_writing(tmp_path, monkeypatch, sync):
    import asyncio
    from app.artifacts.document_validation import FinalizationValidationError
    from app.artifacts import exporters

    original = "# 建模指导方案\n\n| x | 3 |\n"
    monkeypatch.setattr(exporters, "normalize_math_markdown", lambda text: text.replace("| 3 |", "| 7 |"))
    monkeypatch.setattr(document_export, "md_to_docx", lambda *a, **k: False)
    payload = {"paper_content": original, "guidance_origin": {"task_id": "published"}}
    args = (str(tmp_path), "child", "polish", original, [], [], payload)
    with pytest.raises(FinalizationValidationError, match="重新建模"):
        if sync:
            exporters.DocumentFinalizer.finalize(*args)
        else:
            asyncio.run(exporters.DocumentFinalizer.finalize_async(*args))
    assert not (tmp_path / "res.md").exists() and not (tmp_path / "res.json").exists()


@pytest.fixture
def published(client, draft, monkeypatch):
    from test_output_publication import _output_client

    origin = {
        "task_id": draft.owner, "status": "completed",
        "guidance_sha256": sha256((draft.root / "guidance.md").read_bytes()).hexdigest(),
        "audit_sha256": sha256((draft.root / "guidance_audit_report.json").read_bytes()).hexdigest(),
    }
    payload = draft.output.encode()
    archived = archived_task("polish", "completed", guidance_origin=origin, requires_guidance_receipt=True,
                             revision_sha256=sha256(payload).hexdigest(), parent_task_id=draft.owner, is_revision=True)
    task_id, root = archived["task_id"], Path(archived["work_dir"])
    (root / "source_paper.md").write_bytes(draft.original.encode())
    (root / "res.md").write_bytes(payload)
    routes.task_manager.cleanup(draft.owner)
    with _output_client(monkeypatch) as static:
        yield SimpleNamespace(task_id=task_id, root=root, static=static, api=f"/api/tasks/{task_id}",
                              history=f"/api/history/{task_id}", base=f"/output/{task_id}/")


def history_row(client, task_id):
    return next(row for row in client.get("/api/history").json()["tasks"] if row["task_id"] == task_id)


@pytest.mark.parametrize("target", [
    "new_title", "new_number", "original", "evidence", "source", "audit", "gone", "origin_status", "missing_hash",
])
def test_changed_report_or_source_withdraws_every_wording_copy(client, published, draft, target):
    p = published
    if target in {"new_title", "new_number"}:
        old, new = ("# 建模指导", "# 数学建模指导报告") if target == "new_title" else ("23.0", "823.0")
        (p.root / "res.md").write_text(draft.output.replace(old, new, 1), encoding="utf-8")
    elif target == "missing_hash":
        routes.task_manager.update_task_fields(p.task_id, revision_sha256="")
    elif target == "origin_status":
        routes.task_manager.update_task_fields(draft.owner, status="cancelled")
    else:
        changed = {"original": "guidance.md", "evidence": "result_registry.json", "source": "inputs/form/question.txt",
                   "audit": "guidance_audit_report.json", "gone": "task_info.json"}[target]
        path = draft.root / changed
        assert path.is_file()
        if target == "gone":
            path.rename(path.with_suffix(".bak"))
        elif target == "audit":
            receipt = json.loads(path.read_bytes())
            receipt["summary"] = "错误地改写了审核依据"
            path.write_text(json.dumps(receipt), encoding="utf-8")
        else:
            path.write_bytes(b"replaced")
    replies = [client.get(path) for path in (p.history, p.history + "/paper", p.api + "/messages",
                                            f"/api/messages?task_id={p.task_id}")]
    replies += [p.static.get(p.base + "res.md"), p.static.head(p.base + "res.md")]
    assert [r.status_code for r in replies] == [409] * len(replies)
    assert not history_row(client, p.task_id)["has_paper"]
    assert run_task(client, p.task_id)["data"]["error_code"] == "publication_invalid"


def test_revision_history_exposes_one_published_file_and_the_original_receipt(client, published, draft):
    import hashlib

    p = published
    for filename in ("res_v2.md", "guidance.md", "notebook.ipynb", "res.docx", "guidance_audit_report.json"):
        (p.root / filename).write_text("{}", encoding="utf-8")
    response = p.static.get(p.base + "res.md")
    assert response.status_code == 200
    assert response.content == (p.root / "res.md").read_bytes()
    for name in ("res_v2.md", "guidance.md", "notebook.ipynb", "res.docx", "source_paper.md", "res.json",
                 "guidance_audit_report.json", "writer_context.json", "verified_output_bundle.json"):
        assert p.static.get(p.base + name).status_code == 404, name
    ctx = client.get(p.history).json()
    info = client.get(p.api).json()
    for record in (ctx, info):
        assert record["guidance_origin"]["task_id"] == draft.owner
        assert record["revision_sha256"] == hashlib.sha256(response.content).hexdigest()
    assert ctx["primary_artifact_type"] == "paper" and ctx["paper_version"] == 1
    assert ctx["latest_paper"] == ctx["paper"] == draft.output
    assert not ctx.get("latest_guidance") and not ctx.get("guidance") and not ctx.get("verification_layers")
    assert client.get(p.history + "/paper?version=2").status_code == 404
    assert client.get(p.api + "/guidance.md").status_code in {404, 409}
    assert client.get(p.api + "/workspace.zip").status_code == 409
    row = history_row(client, p.task_id)
    assert row["has_paper"] and not row["has_guidance"] and not row["has_notebook"] and not row["revision_count"]
    assert client.get(f"/api/tasks/{draft.owner}/workspace.zip").status_code == 200


@pytest.mark.parametrize("status", ["pending", "cancelled", "failed"])
def test_unfinished_revision_never_serves_a_leftover_document(client, published, status):
    p = published
    routes.task_manager.update_task_fields(p.task_id, status=status, auto_started=status != "pending")
    assert not history_row(client, p.task_id)["has_paper"]
    assert not client.get(p.history).json().get("latest_paper")
    assert not routes.task_manager.load_paper(p.task_id)
    assert client.get(p.history + "/paper").status_code == 409
    assert p.static.get(p.base + "res.md").status_code == 409
    assert client.post(p.api + "/revise", json={"task_id": p.task_id, "feedback": "改标题"}).status_code == 404


def test_missing_revision_metadata_cannot_turn_into_a_legacy_download(client, published):
    p = published
    (p.root / "task_info.json").rename(p.root / "metadata.bak")
    assert p.static.get(p.base + "res.md").status_code in {404, 409}
    assert p.static.get(p.base + "source_paper.md").status_code in {404, 409}
