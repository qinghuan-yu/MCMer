"""
任务管理服务
"""
import asyncio
import os
import json
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Optional

from app.config.setting import settings
from app.artifacts.exporters import DocumentFinalizer
from app.artifacts.workspace_archive import (
    WorkspaceArchiveIncompleteError, guidance_revision, revision_bytes, unpublished_guidance,
)
from app.core.workflow_budget import normalize_workflow_mode
from app.core.llm.budget import model_policy, usage_summary
from app.schemas.enums import TaskStatus
from app.schemas.response import (
    TaskProgress,
    extract_capability_coverage,
    extract_verification_layers,
)
from app.services.redis_manager import redis_manager
from app.services.source_ingest import ingest_pasted_question, pending_inputs
from app.utils.document_export import finalize_markdown_export
from app.utils.markdown import normalize_math_markdown
from app.utils.log_util import logger


def _history_actions(task: dict, can_stop: bool) -> dict:
    unsettled = bool((task.get("model_budget") or {}).get("unsettled"))
    return {
        "offline_example": task.get("offline_example", ""),
        "modeling_mode": task.get("modeling_mode", "automatic"),
        "needs_reconciliation": unsettled and (task.get("status") in {"failed", "cancelled"}
                                               or task.get("explanation_status") == "interrupted"),
        "review_status": (task.get("result_decision") or {}).get("status", "pending")
        if task.get("model_plan") and task.get("status") == "completed" else "",
        "can_stop": can_stop,
        "can_delete": not (can_stop or unsettled),
    }


def _resolve_revision_allowed_images(stages: dict | None) -> list[str] | None:
    """Resolve revision whitelist with writer-facing semantics first.

    Priority:
    1) writer_context_round_N.allowed_image_paths / writer_context.allowed_image_paths
    2) writer_available_images_round_N / writer_available_images
    3) figure_bundle_round_N.available_figures / figure_bundle.available_figures
    4) legacy paper_ready_images_round_N / paper_ready_images (backward compatibility)
    """
    if not isinstance(stages, dict):
        return None

    def _pick_latest_prefix(prefix: str):
        for key in sorted(stages.keys(), reverse=True):
            if key.startswith(prefix):
                return stages.get(key)
        return None

    def _to_path_list(value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    def _bundle_paths(value: object) -> list[str]:
        if not isinstance(value, dict):
            return []
        available = value.get("available_figures", [])
        if not isinstance(available, list):
            return []
        paths: list[str] = []
        for item in available:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").strip()
            if path:
                paths.append(path)
        return paths

    def _writer_context_paths(value: object) -> list[str]:
        if not isinstance(value, dict):
            return []
        return _to_path_list(value.get("allowed_image_paths"))

    writer_context_latest = _writer_context_paths(_pick_latest_prefix("writer_context_round_"))
    if writer_context_latest:
        return writer_context_latest
    writer_context_base = _writer_context_paths(stages.get("writer_context"))
    if writer_context_base:
        return writer_context_base

    writer_latest = _to_path_list(_pick_latest_prefix("writer_available_images_round_"))
    if writer_latest:
        return writer_latest
    writer_base = _to_path_list(stages.get("writer_available_images"))
    if writer_base:
        return writer_base

    bundle_latest = _bundle_paths(_pick_latest_prefix("figure_bundle_round_"))
    if bundle_latest:
        return bundle_latest
    bundle_base = _bundle_paths(stages.get("figure_bundle"))
    if bundle_base:
        return bundle_base

    # Legacy fallback for old tasks created before FigureBundle/writer images.
    legacy_latest = _to_path_list(_pick_latest_prefix("paper_ready_images_round_"))
    if legacy_latest:
        return legacy_latest
    legacy_base = _to_path_list(stages.get("paper_ready_images"))
    return legacy_base or None


def _resolve_revision_required_images(stages: dict | None) -> list[str] | None:
    """Resolve must-include image list for revision finalization."""
    if not isinstance(stages, dict):
        return None

    def _pick_latest_prefix(prefix: str):
        for key in sorted(stages.keys(), reverse=True):
            if key.startswith(prefix):
                return stages.get(key)
        return None

    def _to_path_list(value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    writer_context_latest = _pick_latest_prefix("writer_context_round_")
    if isinstance(writer_context_latest, dict):
        latest_required = _to_path_list(writer_context_latest.get("required_images"))
        if latest_required:
            return latest_required

    writer_context_base = stages.get("writer_context")
    if isinstance(writer_context_base, dict):
        base_required = _to_path_list(writer_context_base.get("required_images"))
        if base_required:
            return base_required

    bundle_latest = _pick_latest_prefix("figure_bundle_round_")
    if isinstance(bundle_latest, dict):
        latest_required = _to_path_list(bundle_latest.get("required_images"))
        if latest_required:
            return latest_required

    bundle_base = stages.get("figure_bundle")
    if isinstance(bundle_base, dict):
        base_required = _to_path_list(bundle_base.get("required_images"))
        if base_required:
            return base_required

    return None


class TaskManager:
    """任务管理器"""

    def __init__(self):
        self._active_tasks: dict[str, dict] = {}
        self._workflow_tasks: dict[str, asyncio.Task] = {}

    def _task_work_dir(self, task_id: str) -> str:
        return os.path.join(settings.WORK_DIR, task_id)

    def create_task(
        self,
        question: str,
        parent_task_id: str = "",
        revision_number: int = 0,
        feedback: str = "",
        revise_code: bool = False,
        task_type: str = "writing",
        source_question: str = "",
        paper_content: str = "",
        polishing_requirements: str = "",
        workflow_mode: str = "",
        offline_example: str = "",
        modeling_mode: str = "automatic",
        review_requests: int | None = None,
        expected_uploads: list[dict] | None = None,
        guidance_origin: dict | None = None,
    ) -> str:
        """创建新任务（支持作为修订子任务）"""
        task_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
        work_dir = self._task_work_dir(task_id)
        os.makedirs(work_dir, exist_ok=True)
        os.makedirs(os.path.join(work_dir, "data"), exist_ok=True)
        os.makedirs(os.path.join(work_dir, "inputs"), exist_ok=True)

        task_info = {
            "task_id": task_id,
            "question": question,
            "status": TaskStatus.PENDING.value,
            "task_type": task_type,
            "requires_guidance_receipt": task_type in {"guidance", "writing"} or bool(guidance_origin),
            "expected_uploads": expected_uploads or [],
            "modeling_mode": modeling_mode,
            "workflow_mode": normalize_workflow_mode(workflow_mode or settings.WORKFLOW_MODE),
            "work_dir": work_dir,
            "created_at": datetime.now().isoformat(),
            "parent_task_id": parent_task_id,
            "revision_number": revision_number,
            "is_revision": bool(parent_task_id),
            "feedback": feedback,
            "revise_code": revise_code,
            "source_question": source_question,
            "paper_content": paper_content,
            "polishing_requirements": polishing_requirements,
            "source_question_text": "",
            "source_question_file": "",
            "source_paper_file": "",
            "source_bundle_dir": "",
            "source_markdown_file": "",
            "source_image_manifest": [],
        }
        if review_requests is not None:
            task_info["review_requests"] = review_requests
        if guidance_origin:
            task_info["guidance_origin"] = dict(guidance_origin)
        if offline_example:
            from app.guidance.offline_examples import QUESTIONS, WORKBOOK
            from app.guidance.public_examples import PublicCase

            task_info["offline_example"] = offline_example
            if offline_example not in QUESTIONS:
                task_info.update(PublicCase.load(offline_example).install(task_info))
            elif offline_example == "regression":
                shutil.copyfile(WORKBOOK, Path(work_dir) / "data" / WORKBOOK.name)
        else:
            task_info["model_budget"] = usage_summary(model_policy(task_info), [])
        if task_type in {"guidance", "writing"} and not parent_task_id:
            task_info.update(ingest_pasted_question(task_info))
        self._active_tasks[task_id] = task_info

        # 持久化任务信息
        self._save_task_info(task_id, task_info)
        redis_manager.ensure_task_message_log(task_id)

        logger.info(f"任务已创建: {task_id}" + (" (修订)" if parent_task_id else ""))
        return task_id

    def _save_task_info(self, task_id: str, info: dict) -> None:
        """Persist a complete snapshot. An unsuccessful write cannot authorize a run."""
        root = Path(info.get("work_dir") or self._task_work_dir(task_id))
        root.mkdir(parents=True, exist_ok=True)
        info["work_dir"] = str(root)
        staged = None
        try:
            with NamedTemporaryFile("w", dir=root, encoding="utf-8", delete=False) as f:
                staged = Path(f.name)
                json.dump(info, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(staged, root / "task_info.json")
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)

    def claim_suggestion(self, task_id: str, task: dict) -> None:
        """Lock the reviewed version before yielding to the provider."""
        if (task.get("modeling_mode") != "guided" or task.get("status") != "pending" or task.get("auto_started")
                or task.get("model_confirmation") or task.get("suggestion_status") == "running"
                or len(task.get("model_calls", [])) >= task["model_budget"]["max_calls"]):
            raise ValueError("当前项目不能再申请建议。")
        changes = {"suggestion_status": "running", "sheet_version": task.get("sheet_version", 0) + 1}
        self._save_task_info(task_id, {**task, **changes})
        task.update(changes)
        self._active_tasks[task_id] = task

    def claim_explanation(self, task_id: str, task: dict) -> None:
        """Own the external request while preserving the terminal mathematics and its evidence."""
        if (task.get("status") != "completed" or task.get("result_decision")
                or task.get("explanation_status") == "running"):
            raise ValueError("该结果当前不能再生成解读。")
        self._save_task_info(task_id, {**task, "explanation_status": "running"})
        task["explanation_status"] = "running"
        self._active_tasks[task_id] = task

    def claim_start(self, task_id: str, task: dict) -> None:
        """Claim a pending task before scheduling the workflow on the service event loop."""
        if task.get("status") != TaskStatus.PENDING.value or task.get("auto_started"):
            raise ValueError("任务已启动或已结束，不能再次启动。")
        inputs = pending_inputs(task)
        if inputs["input_error"]:
            raise ValueError(inputs["input_error"])
        if inputs["missing_uploads"]:
            raise ValueError("尚未收到完整附件，请重新上传：" + "、".join(f["filename"] for f in inputs["missing_uploads"]))
        if inputs["needs_source"]:
            raise ValueError("请先上传论文原件。" if task.get("task_type") == "polish" else "请先上传题面原件。")
        if task.get("modeling_mode") == "guided":
            from app.guidance.confirmation import pending_confirmation
            pending_confirmation(task)
        self._save_task_info(task_id, {**task, "auto_started": True})
        task["auto_started"] = True
        self._active_tasks[task_id] = task

    def _normalize_loaded_task(self, task_id: str, task: dict) -> dict:
        """将重启后遗留的运行中任务修正为失败，避免前端误判为仍在执行。"""
        actual_work_dir = self._task_work_dir(task_id)
        if task.get("work_dir") != actual_work_dir:
            task["work_dir"] = actual_work_dir
        status = str(task.get("status", "")).strip().lower()
        if task_id in self._active_tasks:
            return task
        if status == "completed" and task.get("explanation_status") == "running":
            task["explanation_status"] = "interrupted"
            self._save_task_info(task_id, task)
        if status not in {TaskStatus.RUNNING.value, TaskStatus.PENDING.value}:
            return task
        if task.get("suggestion_status") == "running":
            task["suggestion_status"] = "interrupted"
        elif status == TaskStatus.PENDING.value and not task.get("auto_started"):
            if not task.get("offline_example") and not task.get("model_budget"):
                task["model_budget"] = usage_summary(model_policy(task), [])
            return task

        task["status"] = TaskStatus.FAILED.value
        task["error_code"] = "TASK_INTERRUPTED"
        task["error_message"] = "任务在服务重启后中断，已停止自动执行。请核对已发生的用量和原件，再决定是否重新建模。"
        self._save_task_info(task_id, task)
        logger.warning(f"任务 {task_id} 在服务重启后遗留为 {status}，已修正为 failed")
        return task

    def get_task(self, task_id: str) -> Optional[dict]:
        """获取任务信息（先查内存，再查磁盘）"""
        if task_id in self._active_tasks:
            return self._active_tasks[task_id]

        # 从磁盘加载历史任务
        task_dir = os.path.join(settings.WORK_DIR, task_id)
        info_path = os.path.join(task_dir, "task_info.json")
        if os.path.exists(info_path):
            try:
                with open(info_path, "r", encoding="utf-8") as f:
                    task = json.load(f)
                # Close the existing file before atomic replacement on Windows.
                return self._normalize_loaded_task(task_id, task)
            except (OSError, ValueError) as exc:
                logger.warning(f"读取任务状态失败 {task_id}: {exc}")
        return None

    def update_status(self, task_id: str, status: TaskStatus) -> None:
        """更新任务状态"""
        if self.update_task_fields(task_id, status=status.value):
            logger.info(f"任务 {task_id} 状态更新: {status.value}")

    def update_task_fields(self, task_id: str, **fields) -> Optional[dict]:
        """更新任务附加字段并持久化。"""
        task = self.get_task(task_id)
        if not task:
            return None

        self._save_task_info(task_id, {**task, **fields})
        task.update(fields)
        return task

    def register_workflow_task(self, task_id: str, workflow_task: asyncio.Task) -> None:
        """登记运行中的工作流任务，便于后续取消。"""
        self._workflow_tasks[task_id] = workflow_task

        def _cleanup(done_task: asyncio.Task) -> None:
            current = self._workflow_tasks.get(task_id)
            if current is done_task:
                self._workflow_tasks.pop(task_id, None)

        workflow_task.add_done_callback(_cleanup)

    async def cancel_running_task(self, task_id: str) -> bool:
        """取消运行中的工作流。"""
        task = self.get_task(task_id)
        if not task or task.get("status") not in {"running", "pending"}:
            return False
        workflow_task = self._workflow_tasks.get(task_id)

        if workflow_task and not workflow_task.done():
            workflow_task.cancel()
            try:
                await workflow_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning(f"取消任务 {task_id} 时发生异常: {exc}")

        current = self.get_task(task_id)
        if not current or current.get("status") not in {"running", "pending", "cancelled"}:
            return False
        if current["status"] != "cancelled":
            self.update_status(task_id, TaskStatus.CANCELLED)
        self.cleanup(task_id)
        return True

    def delete_task_files(self, task_id: str) -> Optional[str]:
        """删除任务工作目录。"""
        task = self.get_task(task_id)
        if not task:
            return None

        work_dir = task.get("work_dir", "")
        if work_dir and os.path.exists(work_dir):
            shutil.rmtree(work_dir)

        self.cleanup(task_id)
        return work_dir

    def is_task_executing(self, task_id: str, task: Optional[dict] = None) -> bool:
        """判断任务是否真的处于可停止的执行态，而不是仅在磁盘上残留为 pending/running。"""
        workflow_task = self._workflow_tasks.get(task_id)
        if workflow_task and not workflow_task.done():
            return True

        task = task or self.get_task(task_id)
        if not task:
            return False

        status = str(task.get("status", "")).strip().lower()
        if status not in {TaskStatus.RUNNING.value, TaskStatus.PENDING.value}:
            return False

        if not task.get("auto_started"):
            return False

        return task_id in self._active_tasks

    def update_paper_path(self, task_id: str, paper_path: str) -> None:
        """更新论文路径"""
        if task_id in self._active_tasks:
            self._active_tasks[task_id]["paper_path"] = paper_path
            self._save_task_info(task_id, self._active_tasks[task_id])

    def _primary_markdown_path(self, task_dir: Path) -> Path:
        guidance_path = task_dir / "guidance.md"
        return guidance_path if guidance_path.exists() else task_dir / "res.md"

    # ============================================================
    # 历史任务管理
    # ============================================================

    def list_historical_tasks(self) -> list[dict]:
        """列出所有历史任务（扫描 work_dir）"""
        tasks = []
        work_root = Path(settings.WORK_DIR)

        if not work_root.exists():
            return tasks

        for task_dir in sorted(work_root.iterdir(), reverse=True):
            if not task_dir.is_dir():
                continue

            info_path = task_dir / "task_info.json"
            if not info_path.exists():
                continue

            paper_path = self._primary_markdown_path(task_dir)
            guidance_path = task_dir / "guidance.md"

            task_info = {}
            try:
                with open(info_path, "r", encoding="utf-8") as f:
                    task_info = json.load(f)
                task_info = self._normalize_loaded_task(task_dir.name, task_info)
            except Exception:
                continue

            has_paper = paper_path.exists()
            # 检查是否有修订版本
            revisions = list(task_dir.glob("res_v*.md"))
            can_stop = self.is_task_executing(task_info.get("task_id", task_dir.name), task_info)
            result_summary = {}
            registry_path = task_dir / "result_registry.json"
            if registry_path.exists():
                try:
                    with open(registry_path, "r", encoding="utf-8") as f:
                        result_summary = (json.load(f).get("summary") or {})
                except Exception:
                    result_summary = {}

            tasks.append({
                "task_id": task_info.get("task_id", task_dir.name),
                "question": task_info.get("question", "")[:120],
                "status": task_info.get("status", "unknown"),
                "task_type": task_info.get("task_type", "writing"),
                "workflow_mode": task_info.get("workflow_mode", "standard"),
                "created_at": task_info.get("created_at", ""),
                "has_paper": has_paper,
                "has_guidance": guidance_path.exists(),
                "has_notebook": (task_dir / "notebook.ipynb").exists(),
                "revision_count": len(revisions),
                "is_revision": task_info.get("is_revision", False),
                "parent_task_id": task_info.get("parent_task_id", ""),
                **_history_actions(task_info, can_stop),
                "result_coverage": result_summary,
            })

        # 也加入当前活跃但可能在磁盘上的任务
        for tid, info in self._active_tasks.items():
            if not any(t["task_id"] == tid for t in tasks):
                can_stop = self.is_task_executing(tid, info)
                tasks.append({
                    "task_id": tid,
                    "question": info.get("question", "")[:120],
                    "status": info.get("status", "pending"),
                    "task_type": info.get("task_type", "writing"),
                    "workflow_mode": info.get("workflow_mode", "standard"),
                    "created_at": info.get("created_at", ""),
                    "has_paper": os.path.exists(os.path.join(info["work_dir"], "guidance.md"))
                    or os.path.exists(os.path.join(info["work_dir"], "res.md")),
                    "has_guidance": os.path.exists(os.path.join(info["work_dir"], "guidance.md")),
                    "has_notebook": os.path.exists(os.path.join(info["work_dir"], "notebook.ipynb")),
                    "revision_count": 0,
                    "is_revision": info.get("is_revision", False),
                    "parent_task_id": info.get("parent_task_id", ""),
                    **_history_actions(info, can_stop),
                    "result_coverage": {},
                })

        for row in tasks:
            if row["task_type"] == "polish":
                info = self.get_task(row["task_id"]) or {}
                if guidance_revision(info):
                    row.update(has_guidance=False, has_notebook=False, revision_count=0, result_coverage={})
                    row["has_paper"] = bool(self.load_paper(row["task_id"]))
                    row["guidance_origin"] = info.get("guidance_origin")
                    if row["status"] == "completed" and not row["has_paper"]:
                        row["publication_invalid"] = True
            if unpublished_guidance(row):
                row.update(has_paper=False, has_guidance=False, has_notebook=False, result_coverage={})
        return tasks

    def load_paper(self, task_id: str, version: int = 0) -> Optional[str]:
        """加载论文内容"""
        task_dir = os.path.join(settings.WORK_DIR, task_id)
        task = self.get_task(task_id) or {}
        if guidance_revision(task):
            if version or task.get("status") != "completed":
                return None
            try:
                return revision_bytes(Path(task_dir), task).decode("utf-8").replace("\r\n", "\n")
            except WorkspaceArchiveIncompleteError:
                return None
        if version > 0:
            paper_path = os.path.join(task_dir, f"res_v{version}.md")
        else:
            guidance_path = os.path.join(task_dir, "guidance.md")
            paper_path = guidance_path if os.path.exists(guidance_path) else os.path.join(task_dir, "res.md")

        if os.path.exists(paper_path):
            with open(paper_path, "r", encoding="utf-8") as f:
                return f.read()
        return None

    def load_task_context(self, task_id: str) -> Optional[dict]:
        """加载任务的完整上下文（题目 + 论文 + 元信息）"""
        task = self.get_task(task_id)
        if not task:
            return None

        paper = self.load_paper(task_id)
        paper_v2 = self.load_paper(task_id, version=2)
        task_dir = Path(settings.WORK_DIR) / task_id
        guidance_path = task_dir / "guidance.md"
        guidance = guidance_path.read_text(encoding="utf-8") if guidance_path.exists() else None
        primary_artifact_type = "guidance" if guidance else "paper"
        markdown_path = str(guidance_path if guidance else self._primary_markdown_path(task_dir))
        audit_report_path = task_dir / "guidance_audit_report.json"
        audit_report: dict = {}
        if audit_report_path.exists():
            try:
                audit_report = json.loads(audit_report_path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Failed to read guidance audit report for %s: %s", task_id, exc)
        verification_report: dict = {}
        verification_report_path = task_dir / "verification_report.json"
        if verification_report_path.exists():
            try:
                verification_report = json.loads(
                    verification_report_path.read_text(encoding="utf-8")
                )
            except Exception as exc:
                logger.warning("Failed to read verification report for %s: %s", task_id, exc)
        capability_artifacts: dict[str, dict] = {}
        for name, filename in (
            ("approved_model", "approved_model_ir.json"),
            ("compilation_result", "compilation_result.json"),
            ("result_registry", "result_registry.json"),
        ):
            path = task_dir / filename
            if not path.exists():
                capability_artifacts[name] = {}
                continue
            try:
                capability_artifacts[name] = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Failed to read %s for %s: %s", filename, task_id, exc)
                capability_artifacts[name] = {}

        return {
            "task_id": task_id,
            "question": task.get("question", ""),
            "primary_artifact_type": primary_artifact_type,
            "markdown_path": markdown_path,
            "paper": paper,
            "guidance": guidance,
            "latest_paper": paper_v2 or paper,
            "latest_guidance": guidance or paper_v2 or paper,
            "paper_version": 2 if paper_v2 else (1 if paper else 0),
            "status": task.get("status", "unknown"),
            "task_type": task.get("task_type", "writing"),
            "workflow_mode": task.get("workflow_mode", "standard"),
            "created_at": task.get("created_at", ""),
            "audit_status": str(audit_report.get("status") or ""),
            "audit_summary": str(audit_report.get("summary") or ""),
            "audit_blocks": audit_report.get("blocks", []),
            "verification_layers": extract_verification_layers(verification_report),
            "capability_coverage": extract_capability_coverage(**capability_artifacts),
        }

    def save_revision(
        self, task_id: str, paper_content: str, version: int
    ) -> str:
        """保存修订版论文 — 使用 DocumentFinalizer 统一出口"""
        task_dir = os.path.join(settings.WORK_DIR, task_id)
        allowed_images: list[str] | None = None
        required_images: list[str] | None = None
        result_payload: dict = {}
        result_path = os.path.join(task_dir, "res.json")
        if os.path.exists(result_path):
            try:
                with open(result_path, "r", encoding="utf-8") as f:
                    loaded_payload = json.load(f)
                if isinstance(loaded_payload, dict):
                    result_payload = loaded_payload
                stages = result_payload.get("stages", {}) if isinstance(result_payload, dict) else {}
                allowed_images = _resolve_revision_allowed_images(stages)
                required_images = _resolve_revision_required_images(stages)
            except Exception:
                allowed_images = None
                required_images = None

        paper_path, docx_path, _ = DocumentFinalizer.finalize(
            work_dir=task_dir,
            task_id=task_id,
            task_type="revision",
            paper_content=paper_content,
            allowed_images=allowed_images,
            required_images=required_images,
            result_payload=result_payload,
            version=version,
        )
        logger.info(f"修订版论文已保存: {paper_path}")
        return paper_path

    async def send_progress(
        self,
        task_id: str,
        stage: str,
        progress: float,
        message: str = "",
    ) -> None:
        """发送任务进度"""
        progress_msg = TaskProgress(
            task_id=task_id,
            status=self._active_tasks.get(task_id, {}).get("status", "running"),
            stage=stage,
            progress=progress,
            message=message,
        )
        await redis_manager.publish_message(task_id, progress_msg)

    def cleanup(self, task_id: str) -> None:
        """清理任务"""
        self._active_tasks.pop(task_id, None)
        self._workflow_tasks.pop(task_id, None)


# 全局单例
task_manager = TaskManager()
