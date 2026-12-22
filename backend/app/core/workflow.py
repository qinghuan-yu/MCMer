"""Run the single modeling workflow with the existing per-task budget."""

from typing import AsyncGenerator

from app.artifacts.workspace_archive import is_document_archive
from app.core.llm.budget import BudgetStop, TaskBudget
from app.guidance.workflow import run_guidance_workflow
from app.services.task_service import task_manager


async def run_workflow(task_id: str, question: str) -> AsyncGenerator[dict, None]:
    task = task_manager.get_task(task_id)
    if not task:
        yield {"error": "任务不存在"}
        return

    if is_document_archive(task):
        raise ValueError("历史文稿只读，不能启动新计算。")
    stream = run_guidance_workflow(task_id, task)
    try:
        async for payload in TaskBudget(task, task_manager).run(stream):
            yield payload
    except BudgetStop as exc:
        fields = {"status": "failed", "error_code": exc.code, "error_message": str(exc)}
        task_manager.update_task_fields(task_id, **fields)
        yield {"type": "result", "data": {"task_id": task_id, "task_type": task["task_type"], **fields}}
