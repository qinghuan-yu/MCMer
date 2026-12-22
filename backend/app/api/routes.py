"""REST API 路由"""
import os
import asyncio
import hashlib
import json
import re
from urllib.parse import urlsplit
from pathlib import Path
from typing import Annotated, Literal, Optional

import httpx
from starlette.background import BackgroundTask
from fastapi import APIRouter, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.api import model_sheet, result_review
from app.api.ws import REPLAY_ERROR, cancel_and_notify, replay_issues, replay_messages, workflow_failure
from app.services.task_service import task_manager
from app.services.config_manager import config_manager
from app.services.guidance_delivery import delivery_summary, preview_example, remodel
from app.guidance.offline_examples import QUESTIONS, WORKBOOK
from app.guidance.public_examples import RECEIPTS
from app.services.redis_manager import redis_manager
from app.core.workflow_budget import DEFAULT_WORKFLOW_MODE, SUPPORTED_WORKFLOW_MODES, normalize_workflow_mode
from app.core.llm.budget import FLASH, OFFICIAL, official_flash, reconcile_usage, review_model_settings
from app.services.source_ingest import (
    QUESTION_SOURCE_EXTENSIONS,
    SUPPLEMENTARY_EXTENSIONS,
    SourceIngestError,
    pending_inputs,
    save_question_upload,
    upload_path,
    validate_question_text,
)
from app.core.workflow import run_workflow
from app.artifacts.workspace_archive import (
    WorkspaceArchiveIncompleteError,
    build_workspace_archive,
    guidance_revision,
    is_document_archive,
    revision_bytes,
    unpublished_guidance,
    validate_publication,
)
from app.schemas.enums import TaskStatus
from app.schemas.response import PaperContent
from app.utils.log_util import logger

router = APIRouter()
router.include_router(model_sheet.router)
router.include_router(result_review.router)


class UploadIntent(BaseModel):
    filename: str
    purpose: Literal["question_source", "supplementary_data", "data"]


def _expected_uploads(items: list[UploadIntent], kind: str) -> list[dict]:
    names = set()
    sources = 0
    for item in items:
        try:
            path = upload_path(Path("."), item.filename, item.purpose)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        extensions = ALLOWED_EXTENSIONS
        if item.purpose == "question_source":
            sources += 1
            if kind == "remodel" or sources > 1:
                raise HTTPException(status_code=400, detail="请确认本任务的唯一主原件及其用途。")
            extensions = QUESTION_SOURCE_EXTENSIONS
        if path.suffix.lower() not in extensions or item.filename.casefold() in names:
            raise HTTPException(status_code=400, detail=f"文件类型不匹配或文件名重复：{item.filename}")
        names.add(item.filename.casefold())
    return [item.model_dump() for item in items]


class CreateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_requests: int | None = Field(default=None, strict=True, ge=1, le=4)
    modeling_mode: Literal["automatic", "guided"] = "automatic"
    offline_example: Literal["integer", "regression", "missing", "pails", "norris", "cutting", ""] = ""
    question: str = ""
    task_type: Literal["guidance"] = "guidance"
    workflow_mode: str = "standard"
    source_question: str = ""
    expect_files: bool = False
    expected_uploads: list[UploadIntent] = Field(default_factory=list)


class TaskResponse(BaseModel):
    modeling_mode: str = "automatic"
    model_confirmed: bool = False
    task_id: str
    status: str
    task_type: str = "guidance"
    read_only: bool = False
    workflow_mode: str = "standard"
    work_dir: str = ""
    auto_started: bool = False
    error_code: str = ""
    error_message: str = ""
    pending_inputs: dict | None = None
    model_budget: dict | None = None
    offline_example: str = ""
    guidance_origin: dict | None = None
    revision_sha256: str = ""


ALLOWED_EXTENSIONS = SUPPLEMENTARY_EXTENSIONS | QUESTION_SOURCE_EXTENSIONS


class ModelingCompatResponse(BaseModel):
    task_id: str
    status: str = "processing"
    message: str = "任务已创建，请通过 WebSocket 连接获取实时进度"


async def _run_workflow_background(task_id: str, question: str) -> None:
    """后台运行工作流并把消息发布到 Redis/日志。"""
    try:
        async for message in run_workflow(task_id, question):
            await redis_manager.publish_message(task_id, message)
    except asyncio.CancelledError:
        task_manager.update_status(task_id, TaskStatus.CANCELLED)
        raise
    except Exception as e:
        await redis_manager.publish_message(task_id, workflow_failure(task_id, e))
    finally:
        task_manager.cleanup(task_id)


# ============================================================
# 任务 CRUD
# ============================================================

@router.post("/tasks", response_model=TaskResponse)
async def create_task(req: CreateTaskRequest):
    """创建新的数学建模任务"""
    requested_workflow_mode = (req.workflow_mode or DEFAULT_WORKFLOW_MODE).strip().lower()
    if requested_workflow_mode not in SUPPORTED_WORKFLOW_MODES:
        raise HTTPException(status_code=400, detail="不支持的 workflow_mode")

    workflow_mode = normalize_workflow_mode(requested_workflow_mode)
    if req.review_requests is not None and req.modeling_mode != "guided":
        raise HTTPException(400, "方案请求次数仅用于确认建模。")
    if req.modeling_mode == "guided" and req.offline_example:
        raise HTTPException(400, "确认建模只适用于自行提交的题目。")
    if req.offline_example:
        if req.question.strip() or req.source_question.strip() or req.expect_files or req.expected_uploads:
            raise HTTPException(status_code=400, detail="离线示例只接受内置题面。")
        req.question = QUESTIONS.get(req.offline_example, "")

    if not req.question.strip() and not req.expect_files and not req.offline_example:
        raise HTTPException(status_code=400, detail="问题不能为空")

    source_question = req.source_question if req.source_question.strip() else req.question
    try:
        for text in (source_question, req.question):
            if text.strip():
                validate_question_text(text)
    except SourceIngestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    task_id = task_manager.create_task(
        question=req.question.strip(),
        workflow_mode=workflow_mode,
        source_question=source_question,
        expected_uploads=_expected_uploads(req.expected_uploads, req.task_type),
        **({"offline_example": req.offline_example} if req.offline_example else {}),
        **({"modeling_mode": "guided"} if req.modeling_mode == "guided" else {}),
        **({"review_requests": req.review_requests} if req.review_requests else {}),
    )
    task = task_manager.get_task(task_id)

    return TaskResponse(
        task_id=task_id,
        status=task["status"],
        task_type=task["task_type"],
        modeling_mode=task.get("modeling_mode", "automatic"),
        workflow_mode=task.get("workflow_mode", workflow_mode),
        work_dir=task["work_dir"],
        model_budget=task.get("model_budget"),
        offline_example=task.get("offline_example", ""),
    )


class UsageReconciliation(BaseModel):
    number: int = Field(strict=True, gt=0)
    total_tokens: int = Field(strict=True, ge=0, le=2**53 - 1)


@router.post("/tasks/{task_id}/usage/reconcile", response_model=TaskResponse)
async def reconcile_task_usage(task_id: str, req: UsageReconciliation):
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    try:
        summary = reconcile_usage(task, req.number, req.total_tokens)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return TaskResponse.model_validate(task_manager.update_task_fields(task_id, model_budget=summary))


def _require_settled_usage(task: dict):
    if (task.get("model_budget") or {}).get("unsettled"):
        raise HTTPException(status_code=409, detail="本次仍有未知用量，请先在原项目核对账单并补记。")


class RemodelRequest(BaseModel):
    question: str = ""
    expected_uploads: list[UploadIntent] = Field(default_factory=list)


@router.post("/tasks/{task_id}/remodel", response_model=TaskResponse)
async def remodel_task(task_id: str, req: RemodelRequest):
    parent = await _task_for_replay(task_id)
    if is_document_archive(parent) or parent["status"] not in {
        "completed", "partial", "blocked", "failed", "cancelled",
    }:
        raise HTTPException(status_code=409, detail="请等待建模任务结束后再补件。")
    _require_settled_usage(parent)
    if parent.get("model_plan") and parent["status"] == "completed":
        raise HTTPException(409, "请从结果复核中退回方案，保留本次复核决定。")
    if parent.get("offline_example") in RECEIPTS:
        raise HTTPException(status_code=400, detail="公开题回放固定原件。如需改题，请新建建模任务。")
    if parent.get("offline_example") and req.question.strip():
        raise HTTPException(status_code=400, detail="离线示例只能更换数据，不能修改题面。")
    try:
        if req.question.strip():
            validate_question_text(req.question)
        expected = _expected_uploads(req.expected_uploads, "remodel")
        if expected and parent.get("offline_example") and (
            parent["offline_example"] not in {"missing", "regression"} or [i["filename"] for i in expected] != [WORKBOOK.name]
        ):
            raise ValueError("离线示例只接受指定的工作簿。")
        return TaskResponse.model_validate(remodel(task_manager, parent, req.question.strip(), expected_uploads=expected))
    except (ValueError, SourceIngestError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/tasks/{task_id}/delivery")
async def get_delivery(task_id: str):
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if guidance_revision(task):
        raise HTTPException(status_code=409, detail="文字修订未产生新的数学结果，请查看原任务。")
    try:
        return await asyncio.to_thread(delivery_summary, task)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail="报告或发布证据已变化，请重新核验。") from exc


@router.get("/examples/observations.xlsx")
async def download_example():
    return FileResponse(WORKBOOK, filename=WORKBOOK.name)


async def _preview(data: bytes):
    try:
        return await asyncio.to_thread(preview_example, data)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请上传含 observations 工作表、x1 和 y1 两列及 11 对数值的 XLSX。") from exc


@router.post("/examples/preview")
async def preview_workbook(file: UploadFile = File(...)):
    return await _preview(await file.read(2_000_001))


@router.post("/modeling", response_model=ModelingCompatResponse)
async def modeling_compat(
    ques_all: str = Form(...),
    comp_template: Optional[str] = Form(default="CHINA"),
    format_output: Optional[str] = Form(default="Markdown"),
    auto_start: bool = Form(default=True),
    files: list[UploadFile] = File(default=[]),
):
    """兼容旧接口：一次性提交题目和数据集（工作流由 WS 触发）。"""
    if not ques_all.strip():
        raise HTTPException(status_code=400, detail="ques_all 不能为空")

    task_id = task_manager.create_task(ques_all)
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=500, detail="任务创建失败")

    # 预保存数据集
    data_dir = os.path.join(task["work_dir"], "data")
    os.makedirs(data_dir, exist_ok=True)
    for file in files or []:
        ext = os.path.splitext(file.filename or "")[1].lower()
        if ext and ext not in ALLOWED_EXTENSIONS:
            continue
        file_path = os.path.join(data_dir, file.filename or "dataset")
        content = await file.read()
        with open(file_path, "wb") as f:
            f.write(content)

    if auto_start:
        # 标记为后台运行任务
        task_manager.claim_start(task_id, task)
        workflow_task = asyncio.create_task(_run_workflow_background(task_id, ques_all))
        task_manager.register_workflow_task(task_id, workflow_task)

    return ModelingCompatResponse(task_id=task_id)


@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(task_id: str):
    """获取任务状态"""
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    response = TaskResponse.model_validate(task)
    response.read_only = is_document_archive(task)
    if not response.read_only and response.status == "pending" and not response.auto_started:
        response.pending_inputs = pending_inputs(task)
        response.model_confirmed = model_sheet.confirmed(task)
        if not task.get("offline_example"):
            response.pending_inputs.update(review_model_settings(task))
    return response


async def _task_for_replay(task_id: str) -> dict:
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    issues = await replay_issues(task_id, task)
    if issues:
        raise HTTPException(status_code=409, detail={
            "message": REPLAY_ERROR, "missing_required_groups": issues,
        })
    return task


@router.get("/tasks/{task_id}/messages")
async def get_task_messages(task_id: str):
    """获取任务的消息日志，用于运行中和历史项目回放。"""
    task = await _task_for_replay(task_id)
    messages = replay_messages(task_id, task)

    return {
        "task_id": task_id,
        "messages": messages,
        "total": len(messages),
        "model_budget": task.get("model_budget"),
    }


@router.get("/tasks")
async def list_active_tasks():
    """列出所有活跃任务"""
    tasks = []
    for tid, info in task_manager._active_tasks.items():
        tasks.append(
            {
                "task_id": tid,
                "status": info["status"],
                "task_type": info.get("task_type", "writing"),
                "workflow_mode": info.get("workflow_mode", "standard"),
                "question": info.get("question", "")[:100],
                "created_at": info.get("created_at", ""),
            }
        )
    return {"tasks": tasks, "total": len(tasks)}


def _editable_task(task_id: str) -> dict:
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    if is_document_archive(task):
        raise HTTPException(409, "历史文稿只读。")
    return task


@router.delete("/tasks/{task_id}")
async def cancel_task(task_id: str):
    """停止运行中的任务"""
    _editable_task(task_id)

    if not await cancel_and_notify(task_id):
        raise HTTPException(status_code=400, detail="任务当前不在运行中")
    return {"message": "任务已停止", "task_id": task_id}


# ============================================================
# 历史任务浏览
# ============================================================

@router.get("/history")
async def list_history():
    """列出所有历史任务（包括已完成和进行中的）"""
    tasks = task_manager.list_historical_tasks()
    return {"tasks": tasks, "total": len(tasks)}


@router.delete("/history/{task_id}")
async def delete_history_task(task_id: str):
    """删除历史项目及其工作目录。"""
    task = _editable_task(task_id)

    if task_manager.is_task_executing(task_id, task):
        raise HTTPException(status_code=400, detail="运行中的任务请先停止")

    _require_settled_usage(task)
    work_dir = task_manager.delete_task_files(task_id)
    await redis_manager.delete_task(task_id)
    return {"message": "历史项目已删除", "task_id": task_id, "work_dir": work_dir or ""}


@router.get("/history/{task_id}", response_model=PaperContent)
async def get_task_context(task_id: str):
    """获取任务的完整上下文（题目 + 论文 + 元信息）"""
    task = await _task_for_replay(task_id)
    if unpublished_guidance(task):
        return PaperContent(task_id=task_id, question=task.get("question", ""), status=task["status"],
                            primary_artifact_type="guidance", created_at=task.get("created_at", ""))
    if guidance_revision(task):
        result = PaperContent(
            task_id=task_id, question=task.get("question", ""), status=task["status"],
            created_at=task.get("created_at", ""), guidance_origin=task.get("guidance_origin"),
        )
        if task["status"] == "completed":
            root = Path(task["work_dir"])
            try:
                document = await asyncio.to_thread(revision_bytes, root, task)
            except WorkspaceArchiveIncompleteError as exc:
                raise HTTPException(status_code=409, detail=REPLAY_ERROR) from exc
            result.paper = result.latest_paper = document.decode("utf-8").replace("\r\n", "\n")
            result.markdown_path = str(root / "res.md")
            result.paper_version = 1
            result.revision_sha256 = task["revision_sha256"]
        return result
    ctx = task_manager.load_task_context(task_id)
    if not ctx:
        raise HTTPException(status_code=404, detail="任务不存在")

    # Only guidance.md is bound to this publication.
    if task.get("task_type") == "guidance":
        ctx["paper"] = ctx["latest_paper"] = ctx["latest_guidance"] = ctx["guidance"]
        ctx["paper_version"] = 1 if ctx["guidance"] else 0

    return PaperContent(
        task_id=ctx["task_id"],
        question=ctx["question"],
        primary_artifact_type=ctx["primary_artifact_type"],
        markdown_path=ctx["markdown_path"],
        paper=ctx["paper"],
        guidance=ctx["guidance"],
        latest_paper=ctx["latest_paper"],
        latest_guidance=ctx["latest_guidance"],
        paper_version=ctx["paper_version"],
        status=ctx["status"],
        created_at=ctx["created_at"],
        audit_status=ctx["audit_status"],
        audit_summary=ctx["audit_summary"],
        audit_blocks=ctx["audit_blocks"],
        verification_layers=ctx["verification_layers"],
        capability_coverage=ctx["capability_coverage"],
    )


@router.get("/history/{task_id}/paper")
async def get_paper(task_id: str, version: int = 0):
    """获取指定版本的论文内容"""
    task = await _task_for_replay(task_id)
    if unpublished_guidance(task):
        raise HTTPException(status_code=409, detail="任务尚无已发布的指导报告。")
    if guidance_revision(task) and task["status"] != "completed":
        raise HTTPException(status_code=409, detail="任务尚无已发布的修订稿。")
    if task.get("task_type") == "guidance" and version > 0:
        raise HTTPException(status_code=404, detail="指导报告没有独立的论文修订版本")
    paper = task_manager.load_paper(task_id, version)
    if not paper:
        raise HTTPException(status_code=404, detail="论文不存在")

    return {
        "task_id": task_id,
        "version": version,
        "content": paper,
    }


@router.get("/tasks/{task_id}/guidance.md")
async def download_guidance(task_id: str):
    """Download the task's primary guidance artifact as Markdown."""
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    if guidance_revision(task):
        raise HTTPException(status_code=409, detail="修订文稿只提供 Markdown，请到原任务下载指导报告。")
    guidance_path = Path(task.get("work_dir", "")) / "guidance.md"
    if not guidance_path.is_file():
        raise HTTPException(status_code=404, detail="指导方案不存在")
    try:
        await asyncio.to_thread(
            validate_publication, guidance_path.parent, task_id=task_id, task_status=task.get("status"),
        )
    except WorkspaceArchiveIncompleteError as exc:
        raise HTTPException(status_code=409, detail={
            "message": "报告或发布证据已变化，请重新核验后下载。",
            "missing_required_groups": list(exc.missing_required_groups),
        }) from exc

    return FileResponse(
        path=guidance_path,
        media_type="text/markdown",
        filename="guidance.md",
    )


@router.get("/tasks/{task_id}/workspace.zip")
async def download_workspace(task_id: str):
    """Download the complete task workspace as a zip archive."""
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    if guidance_revision(task):
        raise HTTPException(status_code=409, detail="文字修订沿用原任务的复算包。")
    work_dir = Path(str(task.get("work_dir") or ""))
    if not work_dir.is_dir():
        raise HTTPException(status_code=404, detail="项目工作区不存在")

    try:
        archive_path = await asyncio.to_thread(
            build_workspace_archive, task_id, work_dir, task_status=task.get("status"),
        )
    except WorkspaceArchiveIncompleteError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": str(exc),
                "missing_required_groups": list(exc.missing_required_groups),
            },
        ) from exc
    with archive_path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return FileResponse(
        path=archive_path,
        headers={"X-Workspace-SHA256": digest},
        media_type="application/zip",
        filename=f"{task_id}-workspace.zip",
        background=BackgroundTask(lambda: archive_path.unlink(missing_ok=True)),
    )

# ============================================================
# 数据集上传
# ============================================================

@router.post("/tasks/{task_id}/upload")
async def upload_dataset(
    task_id: str,
    file: UploadFile = File(...),
    purpose: str = Form(default="auto"),
    sheet_revision: Annotated[str | None, Form()] = None,
):
    """上传题面或计算所需的数据。"""
    task = _editable_task(task_id)

    if task.get("status") != "pending" or task.get("auto_started"):
        raise HTTPException(status_code=409, detail="任务已启动，请通过补件重新建模。")
    upload_purpose = "supplementary_data" if purpose == "auto" else purpose
    try:
        target = upload_path(Path(task["work_dir"]), file.filename or "", upload_purpose)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if (sheet_revision is None and task.get("expected_uploads")
            and {"filename": file.filename, "purpose": upload_purpose} not in task["expected_uploads"]):
        raise HTTPException(status_code=400, detail="附件名称或用途与本次提交的清单不一致。")
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型: {ext}。支持: {', '.join(ALLOWED_EXTENSIONS)}",
        )

    if task.get("offline_example"):
        if (task["offline_example"] not in {"missing", "regression"} or file.filename != WORKBOOK.name
                or upload_purpose not in {"data", "supplementary_data"}):
            raise HTTPException(status_code=400, detail="该示例只接受指定的示例工作簿。")
        content = await file.read(2_000_001)
        await _preview(content)
    else:
        content = await file.read()
    # An upload may have yielded to a simultaneous WebSocket start, cancellation or deletion.
    task = _editable_task(task_id)
    if task.get("status") != "pending" or task.get("auto_started"):
        raise HTTPException(status_code=409, detail="该任务已不再接收附件，请通过补件重新建模。")
    if task.get("model_confirmation") or task.get("suggestion_status") == "running":
        raise HTTPException(409, "模型已确认或正在生成建议，当前无法替换附件。")
    filepath = str(target)
    task_updates = {}
    try:
        if sheet_revision is not None:
            task_updates = model_sheet.save_review_table(task_id, sheet_revision, target, upload_purpose, content)
        elif upload_purpose == "question_source":
            task_updates = save_question_upload(filepath, content, task)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        file_size_kb = len(content) / 1024
        logger.info(f"数据集已保存: {filepath} ({file_size_kb:.1f} KB)")
    except HTTPException:
        raise
    except SourceIngestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"文件保存失败: {e}")

    if task_updates.get("expected_uploads") or task.get("expected_uploads"):
        task_updates["upload_receipts"] = {**task.get("upload_receipts", {}), file.filename: hashlib.sha256(content).hexdigest()}
    if task_updates:
        task = task_manager.update_task_fields(task_id, **task_updates) or task

    # 列出当前所有数据文件
    data_dir = os.path.join(task["work_dir"], "data")
    files = os.listdir(data_dir) if os.path.exists(data_dir) else []
    return {
        "message": f"文件 {file.filename} 上传成功",
        "filename": file.filename,
        "path": filepath,
        "size_kb": round(file_size_kb, 1),
        "purpose": upload_purpose,
        "task_updates": task_updates,
        "data_files": files,
    }


@router.get("/tasks/{task_id}/datasets")
async def list_datasets(task_id: str):
    """列出任务的数据文件"""
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    data_dir = os.path.join(task["work_dir"], "data")
    files = []
    if os.path.exists(data_dir):
        for f in sorted(os.listdir(data_dir)):
            fpath = os.path.join(data_dir, f)
            if os.path.isfile(fpath):
                size_kb = os.path.getsize(fpath) / 1024
                files.append({
                    "filename": f,
                    "size_kb": round(size_kb, 1),
                    "path": fpath,
                })

    # 读取小文件的前几行作为预览
    previews = {}
    for fi in files[:3]:  # 最多预览3个文件
        try:
            fpath = fi["path"]
            if fi["filename"].endswith((".csv", ".txt", ".tsv", ".dat")):
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    previews[fi["filename"]] = "".join(f.readline() for _ in range(5))
            elif fi["filename"].endswith(".json"):
                with open(fpath, "r", encoding="utf-8") as f:
                    content = f.read()
                    previews[fi["filename"]] = content[:500]
        except Exception:
            pass

    return {"files": files, "total": len(files), "previews": previews}


@router.delete("/tasks/{task_id}/datasets/{filename}")
async def delete_dataset(task_id: str, filename: str):
    """删除指定数据文件"""
    task = _editable_task(task_id)

    if task.get("status") != "pending" or task.get("auto_started"):
        raise HTTPException(status_code=409, detail="任务已启动，请通过补件重新建模。")
    if task.get("model_confirmation") or task.get("suggestion_status") == "running":
        raise HTTPException(409, "模型已确认或正在生成建议，当前无法删除附件。")
    filepath = os.path.join(task["work_dir"], "data", filename)
    if not os.path.exists(filepath):
        raise HTTPException(status_code=404, detail="文件不存在")

    os.remove(filepath)
    return {"message": f"文件 {filename} 已删除"}


# ============================================================
# 配置管理 (API Keys)
# ============================================================


class ConnectionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    base_url: str
    api_key: SecretStr = SecretStr("")

    def resolve(self) -> tuple[str, str]:
        value = self.base_url.strip().rstrip("/")
        try:
            parsed = urlsplit(value)
            host = parsed.hostname
            local = host in {"localhost", "127.0.0.1", "::1"}
            if (not host or len(value) > 1024 or parsed.port == 0 or parsed.username is not None
                    or not (parsed.scheme == "https" or (local and parsed.scheme == "http"))
                    or any(ch in value for ch in "\\?#%") or not value.isascii()
                    or any(ch.isspace() or not ch.isprintable() for ch in value)
                    or not re.fullmatch(r"[A-Za-z0-9._~/-]*", parsed.path)
                    or any(part in {".", ".."} for part in parsed.path.split("/"))
                    or parsed.path.endswith(("/chat/completions", "/models"))):
                raise ValueError
            base = str(httpx.URL(value)).rstrip("/")
        except (ValueError, httpx.InvalidURL):
            raise HTTPException(400, "请填写有效的 HTTPS Base URL，不含凭据、请求参数或接口名。") from None
        key = self.api_key.get_secret_value().strip()
        if not key:
            previous, stored_key = _connection()
            if base != previous:
                raise HTTPException(400, "地址已更改，请重新填写 API Key。")
            key = stored_key
        if not key or len(key) > 4096 or "****" in key or not re.fullmatch(r"[!-~]+", key):
            raise HTTPException(400, "请填写有效的 API Key。")
        return base, key


def _connection() -> tuple[str, str]:
    pair = config_manager.guidance_connection()
    if pair:
        return pair
    # 旧网页的 DeepSeek 密钥只能在原官方地址复用，不能带到手填网关。
    legacy = config_manager.get_effective_key("OPENAI_BASE_URL") or os.environ.get("DEEPSEEK_API_BASE") or OFFICIAL
    base = legacy.rstrip("/")
    if official_flash(FLASH, base):
        return base, config_manager.get_effective_key("DEEPSEEK_API_KEY") or ""
    return OFFICIAL, ""


def _connection_info(base: str, key: str) -> dict:
    from app.config.setting import settings

    return {"base_url": base, "has_key": bool(key),
            "needs_rate": not official_flash(FLASH, base) and settings.MODEL_RATE_CNY_PER_MILLION is None}


@router.get("/config/connection")
async def read_connection():
    return _connection_info(*_connection())


@router.put("/config/connection")
async def save_connection(draft: ConnectionDraft):
    base, key = draft.resolve()
    try:
        config_manager.save_guidance_connection(base, key)
    except OSError:
        raise HTTPException(500, "保存失败，请检查本机配置目录的写入权限。") from None
    return _connection_info(base, key)


@router.post("/config/connection/test")
async def test_connection(draft: ConnectionDraft):
    """仅查询模型列表。禁止重定向，不回显远端正文、凭据和底层异常。"""
    from app.core.llm.llm import _get_llm_proxy_url

    base, key = draft.resolve()
    messages = {
        401: "密钥无效，请检查 API Key。", 403: "密钥没有访问权限。",
        404: "未找到模型列表，请检查 Base URL 地址和版本路径。",
        429: "请求频率过高，请稍后再试。",
    }
    try:
        async with asyncio.timeout(8), httpx.AsyncClient(
            timeout=6, trust_env=False, follow_redirects=False, proxy=_get_llm_proxy_url() or None,
        ) as client:
            async with client.stream("GET", base + "/models", headers={
                "Authorization": "Bearer " + key, "Accept": "application/json", "Accept-Encoding": "identity",
            }) as response:
                if response.is_redirect:
                    return {"ok": False, "message": "服务要求重定向，请直接填写最终地址。"}
                if response.status_code != 200:
                    return {"ok": False, "message": messages.get(response.status_code, "服务未能响应，请检查地址或稍后重试。")}
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > 1_048_576:
                        return {"ok": False, "message": "模型列表过大，无法确认连接。"}
                    body.extend(chunk)
        payload = json.loads(body)
        models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            raise ValueError
    except (TimeoutError, httpx.TimeoutException):
        return {"ok": False, "message": "连接超时，请检查地址和网络。"}
    except httpx.HTTPError:
        return {"ok": False, "message": "无法连接服务，请检查地址、证书和网络。"}
    except (ValueError, RecursionError):
        return {"ok": False, "message": "服务未返回有效的模型列表，请检查 Base URL。"}
    if not any(isinstance(row, dict) and row.get("id") == "deepseek-flash" for row in models):
        return {"ok": False, "message": "已连接，但模型列表中没有 deepseek-flash。"}
    return {"ok": True, "message": "连接成功，已找到 deepseek-flash。"}


@router.get("/config/keys")
async def get_api_keys():
    """获取当前 API Key 配置（脱敏显示）"""
    return config_manager.get_all_keys()


@router.post("/config/keys")
async def update_api_keys(keys: dict[str, str | None]):
    """更新 API Key 配置"""
    try:
        config_manager.update_keys(keys)
    except OSError as exc:
        raise HTTPException(status_code=500, detail="保存设置失败，请检查配置目录的写入权限。") from exc
    return {
        "message": "配置已更新",
        "keys": config_manager.get_all_keys(),
    }


@router.get("/config/models")
async def get_supported_models():
    """列出常用模型及各阶段生效配置。构造客户端仅解析兼容端点，不请求模型。"""
    from app.core.llm.llm import LLM

    def resolve(key: str) -> dict[str, str]:
        selection = config_manager.model_selection(key)
        configured = selection["configured_model"]
        return {**selection, "model": LLM(model=configured).model if configured else ""}

    modeling = resolve("MODELER_MODEL")
    return {
        "effective_models": {
            "breakdown": resolve("COORDINATOR_MODEL"),
            "modeling": modeling,
            "review": modeling,
        },
        "models": [
            {"id": "openai/gpt-4.1", "name": "GPT-4.1", "provider": "OpenAI"},
            {"id": "openai/gpt-4.1-mini", "name": "GPT-4.1 Mini", "provider": "OpenAI"},
            {"id": "openai/o3", "name": "o3", "provider": "OpenAI"},
            {"id": "openai/o3-mini", "name": "o3 Mini", "provider": "OpenAI"},
            {"id": "anthropic/claude-sonnet-4-20250514", "name": "Claude Sonnet 4", "provider": "Anthropic"},
            {"id": "anthropic/claude-opus-4-20250514", "name": "Claude Opus 4", "provider": "Anthropic"},
            {"id": "anthropic/claude-3-7-sonnet-20250219", "name": "Claude 3.7 Sonnet", "provider": "Anthropic"},
            {"id": "deepseek/deepseek-flash", "name": "DeepSeek Flash", "provider": "DeepSeek"},
            {"id": "deepseek/deepseek-chat", "name": "DeepSeek Chat", "provider": "DeepSeek"},
            {"id": "deepseek/deepseek-reasoner", "name": "DeepSeek Reasoner", "provider": "DeepSeek"},
            {"id": "deepseek/deepseek-v4-flash", "name": "DeepSeek V4 Flash（兼容端点）", "provider": "DeepSeek"},
            {"id": "deepseek/deepseek-v4-pro", "name": "DeepSeek V4 Pro（兼容端点）", "provider": "DeepSeek"},
            {"id": "mimo/mimo-v2.5-pro", "name": "MiMo V2.5 Pro", "provider": "MiMo"},
            {"id": "mimo/mimo-v2.5", "name": "MiMo V2.5", "provider": "MiMo"},
            {"id": "gemini/gemini-2.5-flash", "name": "Gemini 2.5 Flash", "provider": "Google"},
            {"id": "gemini/gemini-2.5-pro", "name": "Gemini 2.5 Pro", "provider": "Google"},
            {"id": "gemini/gemini-2.0-flash-lite", "name": "Gemini 2.0 Flash-Lite", "provider": "Google"},
            {"id": "ollama/llama3.1", "name": "Llama 3.1 (Ollama)", "provider": "Ollama"},
            {"id": "ollama/qwen2.5", "name": "Qwen 2.5 (Ollama)", "provider": "Ollama"},
        ]
    }


@router.get("/messages")
async def get_messages(task_id: str):
    """兼容接口：读取任务消息日志。"""
    await _task_for_replay(task_id)
    return {
        "task_id": task_id,
        "messages": redis_manager.get_task_messages(task_id),
    }


@router.get("/status")
async def get_status(task_id: str):
    """兼容接口：查询任务状态。"""
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {
        "task_id": task_id,
        "status": task.get("status", "unknown"),
        "work_dir": task.get("work_dir", ""),
    }

