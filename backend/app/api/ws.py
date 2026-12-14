"""
WebSocket 路由 - 支持普通任务和修订任务
"""
import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.artifacts.workspace_archive import (
    WorkspaceArchiveIncompleteError, guidance_revision, revision_bytes, validate_publication,
)
from app.config.setting import settings
from app.core.workflow import run_workflow, run_revision_workflow
from app.services.task_service import task_manager
from app.services.redis_manager import redis_manager
from app.schemas.enums import TaskStatus
from app.utils.log_util import logger

router = APIRouter()

TERMINAL_STATUSES = {"blocked", "partial", "completed", "failed", "cancelled"}
REPLAY_ERROR = "报告或发布证据已变化，请重新核验。"


async def replay_issues(task_id: str, task: dict) -> tuple[str, ...]:
    """Verify the workspace read by history before replaying its published result."""
    if task.get("status") not in {"completed", "partial", "blocked"}:
        return ()
    try:
        if guidance_revision(task):
            await asyncio.to_thread(revision_bytes, Path(settings.WORK_DIR) / task_id, task)
            return ()
        if task.get("task_type") == "polish":
            return ()
        await asyncio.to_thread(
            validate_publication, Path(settings.WORK_DIR) / task_id,
            task_id=task_id, task_status=task["status"],
        )
    except WorkspaceArchiveIncompleteError as exc:
        return exc.missing_required_groups
    except OSError:
        return ("verification_reports",)
    return ()


def _cancel_payload(task_id: str, is_revision: bool = False) -> dict:
    return {
        "type": "cancelled",
        "message": "修订任务已停止" if is_revision else "任务已停止",
        "data": {
            "task_id": task_id,
            "status": TaskStatus.CANCELLED.value,
            "stage": "done",
            "progress": 1,
            "message": "修订任务已停止" if is_revision else "任务已停止",
        },
    }


def replay_messages(task_id: str, task: dict) -> list[dict]:
    """History and WebSocket reconnect use the same terminal status. Keep raw logs intact."""
    status = task.get("status")
    messages = []
    terminal = None
    for row in redis_manager.get_task_messages(task_id):
        if not isinstance(row, dict):
            continue
        payload = row.get("payload", row)
        if not isinstance(payload, dict):
            continue
        data = payload.get("data")
        data = data if isinstance(data, dict) else {}
        if data.get("task_id", task_id) != task_id:
            continue
        if data.get("status") in TERMINAL_STATUSES and data["status"] != status:
            continue
        if payload.get("type") not in {"result", "cancelled", "error"}:
            messages.append(payload)
        elif payload.get("type") == "result" and status in TERMINAL_STATUSES and data.get("status") == status:
            terminal = payload
    if status == "cancelled":
        terminal = _cancel_payload(task_id, bool(task.get("is_revision") and task.get("task_type") == "polish"))
    if status == "failed" and (terminal is None or task.get("error_code") == "TASK_INTERRUPTED"):
        terminal = {"type": "result", "data": {
            "task_id": task_id, "task_type": task.get("task_type", "guidance"), "status": status,
            "error_code": task.get("error_code", ""),
            "error_message": task.get("error_message") or "任务执行失败，请检查过程日志。",
        }}
    if terminal:
        messages.append(terminal)
    return messages


def workflow_failure(task_id: str, error: Exception) -> dict:
    """Never expose raw provider exceptions or invalidate a persisted terminal result."""
    logger.error(f"任务 {task_id} 后台工作流发生异常 {type(error).__name__}")
    task = task_manager.get_task(task_id) or {}
    if task.get("status") in TERMINAL_STATUSES:
        events = replay_messages(task_id, task)
        if events and events[-1].get("type") in {"result", "cancelled"}:
            return events[-1]
        return {"type": "result", "data": {"task_id": task_id, "status": task["status"]}}
    fields = {"status": "failed", "error_code": "WORKFLOW_FAILED",
              "error_message": "工作流异常中断，未自动重试。请检查执行记录与已发生的用量。"}
    task_manager.update_task_fields(task_id, **fields)
    return {"type": "result", "data": {"task_id": task_id, "task_type": task.get("task_type", "guidance"), **fields}}


async def cancel_and_notify(task_id: str) -> bool:
    if not await task_manager.cancel_running_task(task_id):
        return False
    entries = redis_manager.get_task_messages(task_id)
    if not entries or entries[-1].get("payload", {}).get("type") != "cancelled":
        await redis_manager.publish_message(task_id, _cancel_payload(task_id))
    return True


async def _safe_send_json(websocket: WebSocket, message: dict) -> bool:
    """尽力发送消息；客户端断开时返回 False，但不打断后台工作流。"""
    try:
        await websocket.send_json(message)
        return True
    except Exception:
        return False


@router.websocket("/{task_id}")
@router.websocket("/ws/{task_id}")
async def websocket_endpoint(websocket: WebSocket, task_id: str):
    """WebSocket 连接 - 实时推送任务进度"""
    await websocket.accept()
    logger.info(f"WebSocket 连接: task_id={task_id}")

    task = task_manager.get_task(task_id)
    if not task:
        await websocket.send_json({"error": "任务不存在"})
        await websocket.close()
        return

    if task.get("status") in TERMINAL_STATUSES:
        # A reconnect must never start another paid run.
        if await replay_issues(task_id, task):
            await _safe_send_json(websocket, {
                "type": "error", "message": REPLAY_ERROR,
                "data": {"task_id": task_id, "status": "failed", "error_code": "publication_invalid",
                         "error_message": REPLAY_ERROR},
            })
            await websocket.close()
            return
        terminal = next((event for event in reversed(replay_messages(task_id, task))
                         if event.get("type") in {"result", "error", "cancelled"}), None)
        await _safe_send_json(websocket, terminal or {
            "type": "result", "data": {"task_id": task_id, "status": task["status"],
                                        "task_type": task.get("task_type", "guidance")},
        })
        await websocket.close()
        return

    is_revision = task.get("is_revision", False) and task.get("task_type") == "polish"
    relay_only = task_manager.is_task_executing(task_id, task) and task.get("suggestion_status") != "running"

    # 在后台启动工作流（普通 or 修订）
    if relay_only:
        workflow_task = asyncio.create_task(
            _relay_existing_task_stream(websocket, task_id)
        )
    else:
        try:
            task_manager.claim_start(task_id, task)
        except (ValueError, OSError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "无法保存执行记录，任务未启动。请检查工作目录后重试。"
            await _safe_send_json(websocket, {
                "type": "error", "message": reason,
                "data": {"task_id": task_id, "status": "failed", "error_message": reason, "error_code": "START_FAILED"},
            })
            await websocket.close()
            return
        worker = (_run_revision_and_stream(websocket, task_id, task) if is_revision
                  else _run_and_stream(websocket, task_id, task["question"]))
        workflow_task = asyncio.create_task(worker)
        task_manager.register_workflow_task(task_id, workflow_task)

    try:
        while not workflow_task.done():
            try:
                data = await asyncio.wait_for(
                    websocket.receive_text(), timeout=1.0
                )
                msg = json.loads(data)
                if msg.get("action") == "cancel":
                    if await cancel_and_notify(task_id) and relay_only:
                        await _safe_send_json(websocket, _cancel_payload(task_id, is_revision))
                    break
            except asyncio.TimeoutError:
                pass
            except WebSocketDisconnect:
                logger.info(f"WebSocket 断开: task_id={task_id}")
                break

    except Exception as e:
        logger.error(f"WebSocket 错误: {e}")
    finally:
        if relay_only and not workflow_task.done():
            workflow_task.cancel()
        try:
            await websocket.close()
        except Exception:
            pass


@router.websocket("/task/{task_id}")
async def websocket_compat_endpoint(websocket: WebSocket, task_id: str):
    """兼容旧接口：/task/{task_id}"""
    await websocket_endpoint(websocket, task_id)


async def _run_and_stream(websocket: WebSocket, task_id: str, question: str):
    """运行普通建模工作流"""
    client_connected = True
    try:
        async for message in run_workflow(task_id, question):
            await redis_manager.publish_message(task_id, message)
            if client_connected:
                client_connected = await _safe_send_json(websocket, message)
    except asyncio.CancelledError:
        task_manager.update_status(task_id, TaskStatus.CANCELLED)
        payload = _cancel_payload(task_id)
        await redis_manager.publish_message(task_id, payload)
        if client_connected:
            await _safe_send_json(websocket, payload)
    except Exception as e:
        error_payload = workflow_failure(task_id, e)
        await redis_manager.publish_message(task_id, error_payload)
        if client_connected:
            await _safe_send_json(websocket, error_payload)
    finally:
        task_manager.cleanup(task_id)


async def _run_revision_and_stream(
    websocket: WebSocket, task_id: str, task: dict
):
    """运行论文修订工作流"""
    client_connected = True
    try:
        async for message in run_revision_workflow(task_id, task):
            await redis_manager.publish_message(task_id, message)
            if client_connected:
                client_connected = await _safe_send_json(websocket, message)
    except asyncio.CancelledError:
        task_manager.update_status(task_id, TaskStatus.CANCELLED)
        payload = _cancel_payload(task_id, is_revision=True)
        await redis_manager.publish_message(task_id, payload)
        if client_connected:
            await _safe_send_json(websocket, payload)
    except Exception as e:
        error_payload = workflow_failure(task_id, e)
        await redis_manager.publish_message(task_id, error_payload)
        if client_connected:
            await _safe_send_json(websocket, error_payload)
    finally:
        task_manager.cleanup(task_id)


async def _relay_existing_task_stream(websocket: WebSocket, task_id: str):
    """转发已在后台运行的任务消息。"""
    try:
        async for payload in redis_manager.subscribe(task_id):
            if isinstance(payload, str):
                try:
                    msg = json.loads(payload)
                except Exception:
                    msg = {"type": "message", "data": payload}
            else:
                msg = payload

            await websocket.send_json(msg)

            # 遇到终态时退出转发
            msg_type = msg.get("type") if isinstance(msg, dict) else None
            if msg_type in {"result", "error", "cancelled"}:
                break
    except Exception as e:
        logger.error(f"任务流转发失败: {e}")
