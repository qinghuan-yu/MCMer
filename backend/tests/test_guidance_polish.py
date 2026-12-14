"""A wording revision cannot change the mathematics or publish a rejected draft."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api import routes
from app.core.llm import llm
from app.polish import workflow as polish
from app.utils import document_export
from test_guidance_text_entry import client, run_task
from test_task_model_budget import account


@pytest.fixture
def draft(client, account, monkeypatch):
    """Real application and publication, with a local text provider and no code interpreter."""
    source = client.post("/api/tasks", json={"offline_example": "integer"}).json()
    owner = source["task_id"]
    assert run_task(client, owner)["data"]["status"] == "completed"
    report = client.get(f"/api/history/{owner}/paper").json()["content"]
    parent = Path(source["work_dir"])
    assert report == (parent / "guidance.md").read_text(encoding="utf-8")
    state = SimpleNamespace(owner=owner, root=parent, original=report, output=report, prompts=[], interpreters=[])

    async def respond(**kwargs):
        state.prompts.append(kwargs)
        content = state.output if len(state.prompts) > 1 else "保持原有数学依据和条件。"
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=[]))],
                               usage={"total_tokens": 123, "prompt_tokens": 93, "completion_tokens": 30})

    class NoCode:
        async def save_notebook(self, path):
            pass

        async def close(self):
            pass

    def interpreter(*args, **kwargs):
        state.interpreters.append(True)
        return NoCode()

    async def reject_code(*args, **kwargs):
        raise AssertionError("A text-only request must not enter a code-writing agent")

    monkeypatch.setattr(polish, "_build_code_interpreter", interpreter)
    monkeypatch.setattr(polish.CoderAgent, "run", reject_code)
    monkeypatch.setattr(llm, "acompletion", respond)
    monkeypatch.setattr(document_export, "md_to_docx", lambda *a, **k: False)
    return state


def revise(client, parent, mode="fast", **overrides):
    request = {"task_id": parent, "feedback": "只简化主标题，保留数学结论。", "workflow_mode": mode, **overrides}
    result = client.post(f"/api/tasks/{parent}/revise", json=request)
    assert result.status_code == 200, result.text
    task_id = result.json()["revision_task_id"]
    return task_id, Path(routes.task_manager.get_task(task_id)["work_dir"])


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
def test_guidance_edit_never_exposes_changed_mathematics_or_evidence(client, draft, old, new):
    assert old in draft.original
    draft.output = draft.original.replace(old, new, 1)
    task_id, root = revise(client, draft.owner)
    event = run_task(client, task_id)
    api = f"/api/tasks/{task_id}"
    history = client.get(f"/api/history/{task_id}/paper")
    messages = client.get(api + "/messages").json()["messages"]
    assert event["data"]["status"] == "failed", (history.status_code, (root / "res.md").is_file(),
                                                 new in json.dumps(messages, ensure_ascii=False))
    assert event["data"]["error_code"] == "POLISH_EVIDENCE_CHANGED"
    assert "重新建模" in event["data"]["error_message"]
    assert history.status_code in {404, 409}
    assert not any((root / file).exists() for file in ("res.md", "res.json", "res.docx"))
    assert new not in json.dumps(messages, ensure_ascii=False)
    assert (draft.root / "guidance.md").read_text(encoding="utf-8") == draft.original
    assert client.get(api).json()["model_budget"]["known_tokens"] == 123 * len(draft.prompts)


@pytest.mark.parametrize("mode", ["fast", "standard", "strict"])
def test_text_only_guidance_revision_keeps_verified_body_without_code_or_tool_calls(client, draft, mode):
    draft.output = draft.original.replace("# 建模指导方案", "# 建模指导", 1)
    task_id, root = revise(client, draft.owner, mode)
    event = run_task(client, task_id)
    assert event["data"]["status"] == "completed", event
    assert not draft.interpreters
    assert draft.prompts and not any(r.get("tools") for r in draft.prompts)
    paper = client.get(f"/api/history/{task_id}/paper").json()["content"]
    assert "# 建模指导\n" in paper and "| objective_value | 23.0 |" in paper
    assert paper == draft.output
    assert not (root / "res.docx").exists()
    assert not event["data"].get("notebook_path")
    assert "模拟审核" in paper
    assert (draft.root / "guidance.md").read_text(encoding="utf-8") == draft.original


def test_guidance_revision_refuses_code_execution_or_replacing_the_verified_source(client, draft):
    url = f"/api/tasks/{draft.owner}/revise"
    request = {"task_id": draft.owner, "feedback": "检查格式", "revise_code": True}
    assert client.post(url, json=request).status_code == 400
    task_id, _ = revise(client, draft.owner)
    incoming = client.post(f"/api/tasks/{task_id}/upload", data={"purpose": "paper_source"},
                           files={"file": ("other.md", b"replacement")})
    assert incoming.status_code == 409 and not draft.prompts


@pytest.mark.parametrize("reason", ["input", "parent"])
def test_invalid_guidance_source_stops_before_model_dispatch(client, draft, reason):
    task_id, root = revise(client, draft.owner)
    if reason == "input":
        routes.task_manager.update_task_fields(task_id, paper_content="篡改后的报告")
    else:
        (draft.root / "guidance.md").write_bytes(b"changed")
    event = run_task(client, task_id)
    assert not draft.prompts and not draft.interpreters
    assert event["data"]["status"] == "failed" and "原报告" in event["data"]["error_message"]
    assert not (root / "res.md").exists()


def test_intermediate_model_suggestions_are_not_published_as_verified_results(client, draft, monkeypatch):
    async def suggestion(*a, **k):
        return "可以改成 823。"
    monkeypatch.setattr(polish, "_run_text_agent", suggestion)
    draft.output = draft.original
    task_id, _ = revise(client, draft.owner)
    run_task(client, task_id)
    assert "可以改成 823。" not in client.get(f"/api/tasks/{task_id}/messages").text


def test_no_wording_change_is_not_a_new_revision(client, draft):
    task_id, root = revise(client, draft.owner)
    event = run_task(client, task_id)
    assert event["data"]["error_code"] == "POLISH_NO_CHANGE"
    assert "未修改" in event["data"]["error_message"]
    assert not (root / "res.md").exists()


def test_wording_timeout_never_retries_as_a_six_section_paper(client, draft, monkeypatch):
    requests = []

    async def timeout(self, **kwargs):
        requests.append(kwargs["sub_title"])
        raise RuntimeError("writer timeout")

    monkeypatch.setattr(polish.WriterAgent, "run", timeout)
    task_id, root = revise(client, draft.owner, "strict")
    event = run_task(client, task_id)
    assert event["data"]["status"] == "failed"
    assert len(requests) == 1
    assert not (root / "res.md").exists()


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

    draft.output = draft.original.replace("# 建模指导方案", "# 建模指导", 1)
    task_id, root = revise(client, draft.owner)
    assert run_task(client, task_id)["data"]["status"] == "completed"
    routes.task_manager.cleanup(task_id)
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
    count = len(draft.prompts)
    replies = [client.get(path) for path in (p.history, p.history + "/paper", p.api + "/messages",
                                            f"/api/messages?task_id={p.task_id}")]
    replies += [p.static.get(p.base + "res.md"), p.static.head(p.base + "res.md"),
                client.post(p.api + "/revise", json={"task_id": p.task_id, "feedback": "调整标题"})]
    assert [r.status_code for r in replies] == [409] * len(replies)
    assert not history_row(client, p.task_id)["has_paper"]
    assert run_task(client, p.task_id)["data"]["error_code"] == "publication_invalid"
    assert len(draft.prompts) == count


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
    assert client.post(p.api + "/revise", json={"task_id": p.task_id, "feedback": "改标题"}).status_code == 409


def test_second_wording_revision_still_depends_on_the_first_guidance(client, published, draft):
    p = published
    assert client.post(p.api + "/revise", json={
        "task_id": p.task_id, "feedback": "生成代码", "revise_code": True,
    }).status_code == 400
    second, root = revise(client, p.task_id)
    info = client.get(f"/api/tasks/{second}").json()
    assert info["pending_inputs"]["paper_content"] == draft.output
    draft.output = draft.output.replace("## 可信度摘要", "## 验证摘要", 1)
    assert run_task(client, second)["data"]["status"] == "completed"
    context = client.get(f"/api/history/{second}").json()
    assert context["guidance_origin"]["task_id"] == draft.owner
    assert context["paper"] == draft.output
    assert (p.root / "res.md").read_bytes() != (root / "res.md").read_bytes()
    (draft.root / "approved_model_ir.json").write_bytes(b"changed")
    assert client.get(f"/api/history/{second}").status_code == 409


@pytest.mark.parametrize("target", ["revision", "owner"])
def test_revision_checks_actual_export_before_declaring_completion(client, draft, monkeypatch, target):
    draft.output = draft.original.replace("# 建模指导方案", "# 建模指导", 1)
    task_id, root = revise(client, draft.owner)
    export = polish.FinalizerStage.finalize_success

    async def change(**kwargs):
        result = await export(**kwargs)
        if target == "owner":
            (draft.root / "result_registry.json").write_bytes(b"changed")
        else:
            (root / "res.md").write_text(draft.output.replace("23.0", "823.0", 1), encoding="utf-8")
        return result

    monkeypatch.setattr(polish.FinalizerStage, "finalize_success", change)
    event = run_task(client, task_id)
    assert event["data"]["status"] == "failed"
    assert client.get(f"/api/history/{task_id}/paper").status_code == 409
    assert not history_row(client, task_id)["has_paper"]


@pytest.mark.parametrize("mode", ["standard", "strict"])
def test_review_only_requires_the_destinations_used_by_wording(client, draft, monkeypatch, mode):
    from app.services.config_manager import config_manager

    monkeypatch.setitem(config_manager._config, "CODER_MODEL", "openai/unneeded")
    if mode == "standard":
        monkeypatch.setitem(config_manager._config, "MODELER_MODEL", "anthropic/not-used")
    draft.output = draft.original.replace("# 建模指导方案", "# 建模指导", 1)
    task_id, _ = revise(client, draft.owner, mode)
    info = client.get(f"/api/tasks/{task_id}").json()
    assert info["model_budget"]["models"] == ["deepseek/deepseek-flash"]
    assert info["pending_inputs"]["destinations"] == ["api.deepseek.com"]
    assert not info["pending_inputs"]["missing_credentials"]
    assert run_task(client, task_id)["data"]["status"] == "completed"


@pytest.mark.parametrize("damage", ["input", "source", "approval", "origin", "raw"])
def test_pending_revision_is_rechecked_before_display_and_start(client, draft, damage):
    task_id, root = revise(client, draft.owner)
    api = f"/api/tasks/{task_id}"
    assert client.get(api).json()["pending_inputs"]["ready"]
    if damage == "input":
        # Even an allowed title is not the document selected for this revision.
        routes.task_manager.update_task_fields(task_id, paper_content=draft.original.replace("# 建模指导方案", "# 建模指导"))
    elif damage == "source":
        (draft.root / "inputs/form/question.txt").write_bytes(b"changed")
    elif damage == "approval":
        (draft.root / "guidance_audit_report.json").write_bytes(b"{}")
    elif damage == "origin":
        routes.task_manager.update_task_fields(task_id, guidance_origin={})
    else:
        routes.task_manager.update_task_fields(task_id, paper_content="不应显示的错稿")
    pending = client.get(api).json()["pending_inputs"]
    assert not pending["ready"] and "原报告" in pending["input_error"]
    assert not pending["paper_content"]
    event = run_task(client, task_id)
    assert event["data"]["error_code"] == "START_FAILED"
    assert client.get(api).json()["status"] == "pending"
    assert not draft.prompts and not draft.interpreters and not (root / "res.md").exists()


def test_prepared_second_revision_rechecks_the_selected_version(client, published, draft):
    second, _ = revise(client, published.task_id)
    prior = len(draft.prompts)
    (published.root / "res.md").write_bytes(b"changed")
    assert run_task(client, second)["data"]["error_code"] == "START_FAILED"
    assert len(draft.prompts) == prior


def test_missing_revision_metadata_cannot_turn_into_a_legacy_download(client, published):
    p = published
    (p.root / "task_info.json").rename(p.root / "metadata.bak")
    assert p.static.get(p.base + "res.md").status_code in {404, 409}
    assert p.static.get(p.base + "source_paper.md").status_code in {404, 409}


def test_workbench_rejects_mismatch_between_route_and_selected_document(client, draft):
    url = f"/api/tasks/{draft.owner}/revise"
    assert client.post(url, json={"task_id": "different", "feedback": "改标题"}).status_code == 400
    assert client.post(url, json={"task_id": draft.owner, "feedback": "   "}).status_code == 400
    assert not draft.prompts


def test_original_report_without_modern_receipt_cannot_become_an_unbound_revision(client, draft):
    routes.task_manager.update_task_fields(draft.owner, requires_guidance_receipt=False)
    (draft.root / "guidance_audit_report.json").write_bytes(b"{}")
    (draft.root / "workspace_runtime.json").rename(draft.root / "runtime.bak")
    result = client.post(f"/api/tasks/{draft.owner}/revise", json={"task_id": draft.owner, "feedback": "简化标题"})
    assert result.status_code == 409


def test_blocked_guidance_keeps_its_status_even_after_a_successful_edit(client, draft):
    task = client.post("/api/tasks", json={"offline_example": "missing"}).json()
    parent = task["task_id"]
    assert run_task(client, parent)["data"]["status"] == "blocked"
    original = client.get(f"/api/history/{parent}/paper").json()["content"]
    assert "# 建模链路阻断诊断" in original
    draft.output = original.replace("## 可信度摘要", "## 验证摘要", 1)
    assert draft.output != original
    child, _ = revise(client, parent)
    assert run_task(client, child)["data"]["status"] == "completed"
    context = client.get(f"/api/history/{child}").json()
    assert context["guidance_origin"]["status"] == "blocked"
    assert not client.get(f"/api/tasks/{parent}/delivery").json()["answers"]
    assert client.get(f"/api/tasks/{child}/delivery").status_code == 409


def test_only_matching_editorial_choices_are_offered_for_this_document(client, draft, published):
    for task, source, alternative in [
        (draft.owner, "# 建模指导方案", "# 建模指导"), (published.task_id, "# 建模指导", "# 建模指导方案")
    ]:
        ctx = client.get(f"/api/history/{task}").json()
        options = ctx["wording_options"]
        assert alternative in options[source]
        assert all(line in ctx["paper"].splitlines() and line not in choices and choices
                   for line, choices in options.items())
        assert all("23.0" not in line and "模拟审核" not in line for line in options)
        assert "## 验证摘要" in options["## 可信度摘要"]
