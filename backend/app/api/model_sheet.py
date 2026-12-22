"""Pending guided tasks. Every edit targets a specific revision and source set."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from app.artifacts.workspace_archive import is_document_archive
from app.core.llm.budget import BudgetStop
from app.guidance import review_ai, sheet_suggestion
from app.guidance.confirmation import confirm_sheet, pending_confirmation, source_digest
from app.guidance.model_sheet import DraftModel, table_options
from app.guidance.review_plan import current_plan, make_plan, revise_route
from app.guidance.sheet_review import Resolution, compare_plan, compare_sheet, validate_choices
from app.services.source_ingest import guidance_question_text
from app.services.task_service import task_manager

router = APIRouter(prefix="/tasks/{task_id}/model-sheet")


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_digest: str = Field(pattern="^[a-f0-9]{64}$")
    version: int = Field(ge=0)


class Save(Revision):
    draft: DraftModel
    resolutions: list[Resolution] = Field(default_factory=list)

    def saved(self):
        return self.model_dump(exclude={"version", "confirm", "plan_key"})


class Consent(Revision):
    confirm: StrictBool

    @field_validator("confirm")
    @classmethod
    def explicit(cls, value):
        if not value:
            raise ValueError("请先确认本次操作。")
        return value


class Confirm(Consent, Save):
    plan_key: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class EditPlan(Revision):
    feedback: str = Field(min_length=1, max_length=1500)


def confirmed(task):
    if not task.get("model_confirmation"):
        return False
    try:
        pending_confirmation(task)
        return True
    except (ValueError, OSError):
        return False


def _current(task_id, revision=None, *, unlock=False):
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在。")
    if (is_document_archive(task) or task.get("modeling_mode") != "guided"
            or task["status"] != "pending" or task.get("auto_started")):
        raise HTTPException(409, "只能编辑尚未启动的确认建模任务。")
    try:
        digest = source_digest(task)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, "请检查题面和附件是否完整，再打开模型。") from exc
    if revision:
        if task.get("suggestion_status") == "running":
            raise HTTPException(409, "正在生成建议，请稍后再编辑。")
        if revision.source_digest != digest or revision.version != task.get("sheet_version", 0):
            raise HTTPException(409, "原件或草稿已改变，请刷新后重新核对。")
        if bool(task.get("model_confirmation")) != unlock:
            raise HTTPException(409, "确认状态已改变，请先返回编辑或刷新草稿。")
    return task, digest


def save_review_table(task_id: str, revision: str, target: Path, purpose: str, content: bytes) -> dict:
    """Accept an explicit addition to a complete, unlocked review, after the upload has finished."""
    try:
        token = Revision.model_validate_json(revision)
    except ValueError as exc:
        raise HTTPException(400, "缺少有效草稿版本，请重新读取。") from exc
    task, _ = _current(task_id, token)
    root = Path(task["work_dir"])
    if (purpose != "supplementary_data" or target.parent != root / "data"
            or target.suffix.lower() not in {".csv", ".xlsx"} or "#" in target.name):
        raise HTTPException(400, "核对页只接收 CSV 或 XLSX 数据表，文件名不能含井号。")
    expected = list(task.get("expected_uploads", []))
    intent = {"filename": target.name, "purpose": purpose}
    if intent not in expected:
        if any(item["filename"].casefold() == target.name.casefold() for item in expected):
            raise HTTPException(400, "已有同名附件，请核对文件名和用途。")
        expected.append(intent)
    with TemporaryDirectory(dir=root) as temp:
        staged = Path(temp) / "data" / target.name
        staged.parent.mkdir()
        staged.write_bytes(content)
        if not table_options(Path(temp)):
            raise HTTPException(400, "未找到可用的数据表。请检查文件、首行列名和观测行数。")
        target.parent.mkdir(exist_ok=True)
        staged.replace(target)
    return {"expected_uploads": expected, "sheet_version": token.version + 1}


def _comparison(task):
    return compare_plan if task.get("review_requests") or task.get("model_plan") else compare_sheet


def _state(task, digest):
    tables = table_options(Path(task["work_dir"]))
    ai = task.get("model_suggestion") or {}
    use_ai = ai.get("source_digest") == digest
    saved = task.get("model_draft") or {}
    if saved.get("source_digest") != digest:
        saved = {}
    decision = task.get("model_confirmation")
    draft = (decision or saved).get("draft") or task.get("previous_draft") or (ai["draft"] if use_ai else None)
    question = guidance_question_text(task)
    local, notes, review = _comparison(task)(question, tables, digest, draft, ai=use_ai)
    proposal = ai["draft"] if use_ai else local
    return {
        "version": task.get("sheet_version", 0), "source_digest": digest,
        "question": question, "tables": tables, "review_notes": notes, "review": review,
        "plan": current_plan(task, digest, draft or proposal, question),
        "return_feedback": task.get("return_feedback", ""),
        "resolutions": (decision or saved).get("resolutions", []), "draft": draft or proposal,
        "suggestion": proposal, "origin": "ai" if use_ai else "local",
        "locked": bool(decision), "confirmed": confirmed(task),
        "agent_execution": (decision or {}).get("version") == "4",
        "ai": sheet_suggestion.preview(task, sheet_suggestion.messages(task, tables)),
    }


def _save(task, digest, **fields):
    saved = task_manager.update_task_fields(task["task_id"], sheet_version=task.get("sheet_version", 0) + 1, **fields)
    return _state(saved, digest)


@router.get("")
async def get_sheet(task_id: str):
    return _state(*_current(task_id))


class PlanRequest(Revision):
    feedback: str = Field(default="", max_length=1500)


class PlanConsent(Consent, PlanRequest):
    request_key: str = Field(pattern="^[a-f0-9]{64}$")


def _disclosed_plan(task_id, req):
    task, digest = _current(task_id, req)
    state = _state(task, digest)
    include_plan = req.feedback.strip() or task.get("model_plan") or state["draft"]["kind"] in {"formula", "numpy"}
    previous = state["plan"] if include_plan else None
    content = review_ai.proposal_input(state["question"], state["tables"], previous, req.feedback)
    return task, digest, review_ai.preflight(task, review_ai.PLAN_PROMPT, content)


@router.post("/plan/preview")
async def preview_plan(task_id: str, req: PlanRequest):
    return _disclosed_plan(task_id, req)[2]


@router.post("/plan")
async def request_plan(task_id: str, req: PlanConsent):
    task, digest, preview = _disclosed_plan(task_id, req)
    if not preview["available"] or preview["request_key"] != req.request_key:
        raise HTTPException(409, preview["reason"] or "发送内容已变化，请重新预览。")
    try:
        task_manager.claim_suggestion(task_id, task)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    worker = asyncio.create_task(review_ai.request_review(
        task, task_manager, review_ai.PLAN_PROMPT, preview["input"], review_ai.Proposal,
    ))
    task_manager.register_workflow_task(task_id, worker)
    try:
        suggested = await worker
        if source_digest(task) != digest:
            raise ValueError("原件已变更。")
    except review_ai.InvalidReview as exc:
        task_manager.update_task_fields(task_id, suggestion_status="invalid", review_issues=exc.history(task, "plan"))
        raise HTTPException(422, f"AI 方案未通过检查。{exc}本次已记账，未覆盖原方案。") from exc
    except asyncio.CancelledError as exc:
        task_manager.update_task_fields(task_id, suggestion_status="interrupted", status="cancelled")
        raise HTTPException(409, "方案请求已取消，请查看用量记录。") from exc
    except Exception as exc:
        code, message = ("SUGGESTION_FAILED", "方案请求已中断，请核对原件和用量。")
        if isinstance(exc, BudgetStop):
            code, message = exc.code, str(exc)
        task_manager.update_task_fields(task_id, suggestion_status="failed", status="failed",
                                        error_code=code, error_message=message)
        raise HTTPException(409, message) from exc
    draft = suggested.draft.model_dump() if suggested.draft else None
    plan = make_plan(Path(task["work_dir"]), digest, draft, preview["input"]["question"],
                     ai=suggested, feedback=req.feedback)
    proposal = {"source_digest": digest, "draft": draft} if draft else None
    # A discussion without an executable draft must not erase the team's
    # formula. It remains editable, with no decisions or authority to run.
    previous = task.get("model_draft") or {}
    retained = previous.get("draft") if previous.get("source_digest") == digest else None
    saved = proposal
    if not proposal and retained and retained["kind"] in {"formula", "numpy"}:
        saved = {"source_digest": digest, "draft": retained}
    return _save(task, digest, model_plan=plan.model_dump(), model_suggestion=proposal,
                 model_draft={**saved, "resolutions": []} if saved else None, suggestion_status="returned")


@router.post("/plan/edit")
async def edit_plan(task_id: str, req: EditPlan):
    task, digest = _current(task_id, req)
    state = _state(task, digest)
    try:
        draft = revise_route(state["draft"], req.feedback, state["tables"])
        plan = make_plan(Path(task["work_dir"]), digest, draft, state["question"], feedback=req.feedback)
        if not plan.ready:
            raise ValueError(plan.reason)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _save(task, digest, model_draft={"source_digest": digest, "draft": draft, "resolutions": []},
                 model_plan=plan.model_dump(), model_suggestion=None)


def _preview(task, digest, draft):
    ai = (task.get("model_suggestion") or {}).get("source_digest") == digest
    return _comparison(task)(guidance_question_text(task), table_options(Path(task["work_dir"])),
                             digest, draft.model_dump(), ai=ai)[2]


@router.post("/review")
async def review_sheet(task_id: str, req: Save):
    task, digest = _current(task_id, req)
    review = _preview(task, digest, req.draft)
    if req.draft.kind in {"formula", "numpy"}:
        # Only the saved plan can be approved. A typing preview has no plan key.
        plan = make_plan(Path(task["work_dir"]), digest, req.draft.model_dump(), guidance_question_text(task))
        key = "science_preview" if req.draft.kind == "numpy" else "formula_preview"
        return {**review.model_dump(), key: plan.model_dump(include={"ready", "reason", "scope"})}
    return review


@router.put("")
async def save_sheet(task_id: str, req: Save):
    task, digest = _current(task_id, req)
    if req.resolutions:
        review = _preview(task, digest, req.draft)
        try:
            validate_choices(review, req.resolutions, complete=False)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    previous = (task.get("model_plan") or {}).get("draft")
    return _save(task, digest, model_draft=req.saved(),
                 model_plan=task.get("model_plan") if previous == req.draft.model_dump() else None)


@router.post("/edit")
async def edit_sheet(task_id: str, req: Revision):
    task, digest = _current(task_id, req, unlock=True)
    return _save(task, digest, model_confirmation=None)


class ToolPreview(Save):
    plan_key: str = Field(pattern="^[a-f0-9]{64}$")


class ToolConsent(Consent, ToolPreview):
    request_key: str = Field(pattern="^[a-f0-9]{64}$")


def _decision(task_id, req):
    task, digest = _current(task_id, req)
    draft = req.draft.model_dump()
    plan = None
    if req.plan_key or task.get("model_plan") or task.get("review_requests"):
        plan = _state(task, digest)["plan"]
        if plan.key != req.plan_key:
            raise HTTPException(409, "方案已改变，请刷新后重新确认。")
        if not plan.ready:
            raise HTTPException(400, plan.reason)
        if plan.draft.model_dump() != draft:
            raise HTTPException(409, "请先保存修改并查看更新后的方案。")
    try:
        record = confirm_sheet(task, draft, digest, req.resolutions, plan=plan)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return task, digest, record


def _lock(task, digest, record):
    saved = {"source_digest": digest, "draft": record["draft"], "resolutions": record["resolutions"]}
    return _save(task, digest, model_confirmation=record, model_draft=saved, model_plan=record.get("plan"))


@router.post("/confirm")
async def confirm_model(task_id: str, req: Confirm):
    return _lock(*_decision(task_id, req))


@router.post("/execute/preview")
async def preview_execution(task_id: str, req: ToolPreview):
    from app.guidance.calculation_tools import prepare_request
    task, _, decision = _decision(task_id, req)
    return prepare_request(task, decision)[0]


@router.post("/execute")
async def authorize_execution(task_id: str, req: ToolConsent):
    from app.guidance.calculation_tools import prepare_request
    task, digest, decision = _decision(task_id, req)
    preview, record = prepare_request(task, decision)
    if not preview["available"] or req.request_key != preview["request_key"]:
        raise HTTPException(409, preview["reason"] or "计算授权已变化，请重新核对发送内容。")
    return _lock(task, digest, record)


@router.post("/suggest")
async def suggest(task_id: str, req: Consent):
    task, digest = _current(task_id, req)
    tables = table_options(Path(task["work_dir"]))
    payload = sheet_suggestion.messages(task, tables)
    preview = sheet_suggestion.preview(task, payload)
    if not preview["available"]:
        raise HTTPException(409, preview["reason"])
    task_manager.claim_suggestion(task_id, task)
    worker = asyncio.create_task(sheet_suggestion.request_suggestion(task, payload, task_manager))
    task_manager.register_workflow_task(task_id, worker)
    try:
        proposed = await worker
        if source_digest(task) != digest:
            raise ValueError("原件已变更。")
    except asyncio.CancelledError as exc:
        task_manager.update_task_fields(task_id, suggestion_status="interrupted", status="cancelled")
        raise HTTPException(409, "建议已取消，请查看用量记录。") from exc
    except Exception as exc:
        code, message = ("SUGGESTION_FAILED", "建议已中断，未自动重试。请核对原件和用量。")
        if isinstance(exc, BudgetStop):
            code, message = exc.code, str(exc)
        task_manager.update_task_fields(task_id, suggestion_status="failed", status="failed",
                                        error_code=code, error_message=message)
        raise HTTPException(409, message) from exc
    if proposed is None:
        return _save(task, digest, suggestion_status="invalid")
    return _save(task, digest, suggestion_status="returned", model_suggestion={"source_digest": digest, "draft": proposed})
