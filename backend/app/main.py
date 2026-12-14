"""
MCMer - FastAPI 主入口
"""
import json
import os
import stat
from contextlib import asynccontextmanager
from pathlib import Path

from app.utils.proxy import clear_proxy_env, should_ignore_system_proxy


if should_ignore_system_proxy():
    clear_proxy_env()

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

from app.api.routes import router as api_router
from app.api.ws import REPLAY_ERROR, router as ws_router
from app.artifacts.workspace_archive import (
    WorkspaceArchiveIncompleteError, guidance_revision, revision_bytes, unpublished_guidance, validate_publication,
)
from app.services.redis_manager import redis_manager
from app.services.config_manager import config_manager
from app.services.task_service import task_manager
from app.utils.log_util import logger
from app.config.setting import settings


def _clear_proxy_env_with_log() -> None:
    """清理代理变量并记录日志。"""
    cleared = clear_proxy_env()
    if cleared:
        logger.warning("已清理进程代理环境变量: %s", ", ".join(cleared))


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    logger.info("🚀 MCMer 启动中...")
    if settings.IGNORE_SYSTEM_PROXY:
        _clear_proxy_env_with_log()

    # 连接失败时由 RedisManager 选择内存模式并记录真实结果。
    await redis_manager.connect()

    # 加载运行时配置
    logger.info("📋 已加载运行时配置")
    config_manager._apply_to_env()
    if settings.IGNORE_SYSTEM_PROXY:
        _clear_proxy_env_with_log()

    # 确保工作目录存在
    os.makedirs(settings.WORK_DIR, exist_ok=True)
    os.makedirs(os.path.join(settings.WORK_DIR, "data"), exist_ok=True)

    yield

    logger.info("🛑 MCMer 关闭中...")
    try:
        await redis_manager.disconnect()
    except Exception:
        pass


app = FastAPI(
    title="MCMer",
    description="专为数学建模设计的 Multi-Agent 系统",
    version="0.1.0",
    lifespan=lifespan,
)

# CORS 中间件
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册路由
app.include_router(api_router, prefix="/api")
app.include_router(ws_router, prefix="/ws")


class PublishedOutputFiles(StaticFiles):
    """Check the resolved task artifact before Starlette handles ranges or cache hits."""

    def lookup_path(self, path: str) -> tuple[str, os.stat_result | None]:
        # Starlette runs this lookup in a worker, including for HEAD requests.
        full_path, info = super().lookup_path(path)
        if info is None or not stat.S_ISREG(info.st_mode):
            return full_path, info
        directory = Path(self.directory).resolve()
        relative = Path(full_path).relative_to(directory)
        if len(relative.parts) < 2:
            return full_path, info
        task_id = relative.parts[0]
        root = directory / task_id
        name = relative.relative_to(task_id).as_posix()
        if name.casefold() in {"task_info.json", "usage_ledger.json"}:
            return "", None
        task = task_manager.get_task(task_id) or {}
        if not task and any((root / marker).exists() for marker in (
            "task_info.json", "source_paper.md", "res.json", "verified_output_bundle.json",
        )):
            return "", None
        if guidance_revision(task):
            if name != "res.md":
                return "", None
            try:
                revision_bytes(root, task)
            except WorkspaceArchiveIncompleteError as exc:
                raise HTTPException(status_code=409, detail=REPLAY_ERROR) from exc
            return full_path, info
        if unpublished_guidance(task):
            raise HTTPException(status_code=409, detail="任务尚无已发布的指导报告。")
        receipt = root / "guidance_audit_report.json"
        if (not task.get("requires_guidance_receipt") and not receipt.exists()
                and not (root / "workspace_runtime.json").exists()):
            return full_path, info
        if task.get("task_type") == "polish":
            return full_path, info
        try:
            validate_publication(root, task_id=task_id, task_status=task.get("status"))
            audit = json.loads(receipt.read_bytes())
        except (OSError, WorkspaceArchiveIncompleteError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise HTTPException(status_code=409, detail=REPLAY_ERROR) from exc

        if name == "res.md" and audit.get("guidance_sha256"):
            # This compatibility filename is a duplicate, never an independent publication.
            return super().lookup_path(str(Path(task_id) / "guidance.md"))
        published = audit.get("published_files_sha256")
        if published is not None and name != "guidance.md" and name not in published:
            return "", None
        return full_path, info

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


# Lifespan creates the directory before the first request, including on a fresh install.
output_dir = os.path.abspath(settings.WORK_DIR)
app.mount("/output", PublishedOutputFiles(directory=output_dir, check_dir=False), name="output")


@app.get("/")
async def root():
    return {
        "name": "MCMer",
        "version": "0.1.0",
        "status": "running",
    }


@app.get("/health")
async def health():
    return {"status": "ok"}
