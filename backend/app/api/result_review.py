"""Terminal review of the existing Guidance publication. No second numerical result store."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.artifacts.workspace_archive import is_document_archive
from app.core.llm.budget import BudgetStop
from app.guidance import review_ai
from app.guidance.result_review import Decision, EXPLAIN_PROMPT, Explanation, review_markdown
from app.services.guidance_delivery import delivery_summary, remodel
from app.services.task_service import task_manager


router = APIRouter(prefix="/tasks/{task_id}")


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str = Field(pattern="^[a-f0-9]{64}$")
    feedback: str = Field(default="", max_length=1500)


class Consent(Version):
    confirm: bool

    @field_validator("confirm")
    @classmethod
    def explicit(cls, value):
        if not value:
            raise ValueError("请明确确认本次操作。")
        return value


class ReviewChoice(Consent):
    action: Literal["accept", "return"]

    @model_validator(mode="after")
    def with_reason(self):
        if self.action == "return" and not self.feedback.strip():
            raise ValueError("退回时请写明要修改的条件。")
        return self


class ExplainConsent(Consent):
    request_key: str = Field(pattern="^[a-f0-9]{64}$")


def _review(task_id, req=None):
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(404, "没有找到项目。")
    if is_document_archive(task) or task["status"] != "completed" or not task.get("model_plan"):
        raise HTTPException(409, "本项目没有可供人工复核的已核验结果。")
    try:
        result = delivery_summary(task)
        review = result["result_review"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "原件、结果或核验依据已变化，不能继续复核。") from exc
    if req and (review["key"] != req.key or review["status"] != "pending"
                or task.get("explanation_status") == "running"):
        raise HTTPException(409, "本版正在生成解读或复核状态已改变，请刷新。")
    return task, result


@router.post("/result-review")
async def decide(task_id: str, req: ReviewChoice):
    task, _ = _review(task_id, req)
    child = ""
    if req.action == "return":
        if task["model_budget"]["unsettled"]:
            raise HTTPException(409, "请先核对待补记的用量。")
        try:
            revision = remodel(task_manager, task, "", feedback=req.feedback.strip())
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "原件未能复制，保留当前结果。") from exc
        child = revision["task_id"]
    decision = Decision(key=req.key, status="returned" if child else "accepted", feedback=req.feedback.strip(),
                        next_task_id=child, recorded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    task_manager.update_task_fields(task_id, result_decision=decision.model_dump())
    return decision


def _preview(task_id, req):
    task, result = _review(task_id, req)
    review = result["result_review"]
    content = {"facts": review["facts"], "feedback": req.feedback}
    return task, review, review_ai.preflight(task, EXPLAIN_PROMPT, content)


@router.post("/result-review/explain/preview")
async def preview_explanation(task_id: str, req: Version):
    return _preview(task_id, req)[2]


@router.post("/result-review/explain")
async def explain(task_id: str, req: ExplainConsent):
    task, review, preview = _preview(task_id, req)
    if not preview["available"] or preview["request_key"] != req.request_key:
        raise HTTPException(409, preview["reason"] or "发送内容已改变，请重新预览。")
    task_manager.claim_explanation(task_id, task)
    worker = asyncio.create_task(review_ai.request_review(
        task, task_manager, EXPLAIN_PROMPT, preview["input"], Explanation,
    ))
    task_manager.register_workflow_task(task_id, worker)
    try:
        content = await worker
        _, latest = _review(task_id)
        if latest["result_review"]["key"] != req.key:
            raise HTTPException(409, "依据已变化，请重新核对。")
        interpretation = {"anchor": review["anchor"], "content": content.model_dump(),
                          "request": task["model_budget"]["calls_total"]}
        task_manager.update_task_fields(task_id, explanation_status="returned", result_explanation=interpretation)
        return {"updated": True}
    except review_ai.InvalidReview as exc:
        task_manager.update_task_fields(task_id, explanation_status="invalid",
                                        review_issues=exc.history(task, "explanation"))
        raise HTTPException(422, f"AI 解读未通过检查。{exc}本次已记账，原解答保留。") from exc
    except (BudgetStop, asyncio.CancelledError) as exc:
        raise HTTPException(409, str(exc) or "解读中断，请核对用量。") from exc
    finally:
        if task.get("explanation_status") == "running":
            task_manager.update_task_fields(task_id, explanation_status="interrupted")
        task_manager.cleanup(task_id)


@router.get("/calculation.md")
async def download_calculation(task_id: str, key: str | None = None):
    _, result = _review(task_id)
    if key is not None and key != result["result_review"]["key"]:
        raise HTTPException(409, "复核版本已变化，请刷新后重新下载。")
    return Response(content=review_markdown(task_id, result, calculation_report=True), media_type="text/markdown",
                    headers={"Content-Disposition": 'attachment; filename="calculation.md"', "Cache-Control": "no-store"})


@router.get("/review.md")
async def download_review(task_id: str):
    _, result = _review(task_id)
    try:
        document = review_markdown(task_id, result)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(content=document, media_type="text/markdown",
                    headers={"Content-Disposition": 'attachment; filename="review.md"', "Cache-Control": "no-store"})
