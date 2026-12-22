"""Task-wide model accounting. Persist the reservation before entering the provider."""
from __future__ import annotations

import asyncio
from contextlib import aclosing
from contextvars import ContextVar
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
import time
from urllib.parse import urlsplit

from app.artifacts.workspace_archive import is_document_archive

ACTIVE_BUDGET: ContextVar[TaskBudget | None] = ContextVar("task_model_budget", default=None)
FLASH = "deepseek/deepseek-flash"
OFFICIAL = "https://api.deepseek.com"
FLASH_RATE = Decimal("8")  # 2026-12-14 官方峰值。全部 token 按最高一档预留。
ERRORS = {
    "MODEL_CALL_LIMIT": "本次任务已达到模型请求次数上限。",
    "MODEL_COST_LIMIT": "下一次请求的预留费用将超过本次任务的金额上限。",
    "MODEL_TOKEN_LIMIT": "下一次请求的预留用量将超过本次任务的 token 上限。",
    "MODEL_TIME_LIMIT": "任务已达到运行时间上限，请核对已发生的用量。",
    "MODEL_RATE_MISSING": "缺少服务商费率，请在后端配置 MODEL_RATE_CNY_PER_MILLION 后重新提交。",
    "MODEL_KEY_MISSING": "缺少模型服务商密钥，未发送本次请求。请先在设置页保存对应的 API Key。",
    "MODEL_CONFIG_CHANGED": "任务的模型、服务地址或预算已变化，请核对设置后重新提交。",
    "MODEL_USAGE_UNKNOWN": "模型请求用量未知，已停止调用。请先到服务商核对账单。",
    "MODEL_USAGE_UNSUPPORTED": "当前任务只支持可核对完整用量的异步请求，已阻止外发。",
    "MODEL_RESERVATION_EXCEEDED": "服务商返回的用量超过预留，已停止调用。请核对账单。",
    "MODEL_LEDGER_ERROR": "无法保存请求用量，已停止调用。请检查工作目录并核对账单。",
}


class BudgetStop(RuntimeError):
    def __init__(self, code: str):
        super().__init__(ERRORS[code])
        self.code = code


def valid_usage(usage) -> bool:
    if not isinstance(usage, dict) or type(usage.get("total_tokens")) is not int or usage["total_tokens"] <= 0:
        return False
    if "prompt_tokens" not in usage and "completion_tokens" not in usage:
        return True
    p, c = usage.get("prompt_tokens"), usage.get("completion_tokens")
    return type(p) is type(c) is int and p >= 0 and c >= 0 and p + c == usage["total_tokens"]


def reserve_tokens(history, tools, max_tokens: int) -> int:
    if type(max_tokens) is not int or max_tokens <= 0:
        raise ValueError("invalid output token limit")
    # 纯文本与工具的 UTF-8 长度，另留消息封装余量和整个输出上限。
    model_input = {"messages": history, "tools": tools} if tools else history
    return len(json.dumps(model_input, ensure_ascii=False).encode("utf-8")) + max_tokens + 1024


def tool_payload_digest(messages, tools, max_tokens: int) -> str:
    """Bind the approved transfer, including function schemas and the output ceiling."""
    raw = json.dumps([messages, tools, max_tokens], ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _target(model, base):
    if model == FLASH:
        base = base or os.environ.get("DEEPSEEK_API_BASE") or OFFICIAL
    return model, (base or "").rstrip("/")


def _fingerprint(target) -> str:
    return hashlib.sha256(json.dumps(target).encode("utf-8")).hexdigest()


def official_flash(model: str, base: str) -> bool:
    return model == FLASH and base in {OFFICIAL, OFFICIAL + "/v1", OFFICIAL + "/beta"}


def guided_destination(task: dict) -> str:
    """只展示官方地址或用户专门为确认建模保存的地址，避免暴露旧配置里的私有路径。"""
    from app.services.config_manager import config_manager

    client, = _clients(task)
    model, base = _target(client.model, client.base_url)
    pair = config_manager.guidance_connection()
    if official_flash(model, base) or (pair and model == FLASH and pair[0] == base):
        return base
    return ""


def _clients(task: dict):
    from app.core.llm.llm import LLM
    from app.services.config_manager import config_manager

    if is_document_archive(task):
        raise ValueError("历史文稿只读，不能配置模型请求。")
    if task.get("modeling_mode") == "guided":
        pair = config_manager.guidance_connection()
        if pair:
            return [LLM(model=FLASH, base_url=pair[0], api_key=pair[1])]
        keys = ["COORDINATOR_MODEL"]
    else:
        keys = ["COORDINATOR_MODEL", "MODELER_MODEL"]
    return [LLM(model=config_manager.get_effective_model(key)) for key in keys]


def model_policy(task: dict, *, clients=None) -> dict:
    """Resolve the same routes as the workflow. Never persist keys or endpoint URLs."""
    from app.config.setting import settings

    clients = _clients(task) if clients is None else clients
    targets = [_target(client.model, client.base_url) for client in clients]
    official = [official_flash(model, base) for model, base in targets]
    rate = settings.MODEL_RATE_CNY_PER_MILLION
    if all(official) or (any(official) and rate is not None):
        rate = max(FLASH_RATE, Decimal(str(rate or 0)))
    return {
        "models": list(dict.fromkeys(model for model, _ in targets)),
        "routes": [_fingerprint(target) for target in targets],
        "max_calls": min(task.get("review_requests", 1), settings.MODEL_MAX_CALLS)
        if task.get("modeling_mode") == "guided" else settings.MODEL_MAX_CALLS,
        "max_tokens": settings.MODEL_MAX_TOKENS,
        "max_seconds": settings.MODEL_MAX_SECONDS,
        "max_cny": str(settings.MODEL_MAX_CNY),
        "rate_cny_per_million": str(rate) if rate is not None else None,
    }


_PROVIDERS = {
    "deepseek": ("api.deepseek.com", "DEEPSEEK_API_KEY"),
    "openai": ("api.openai.com", "OPENAI_API_KEY"),
    "anthropic": ("api.anthropic.com", "ANTHROPIC_API_KEY"),
    "mimo": ("api.xiaomimimo.com", "MIMO_API_KEY"),
}


def _destination(target):
    from app.core.llm.llm import _infer_provider

    model, base = target
    default, required = _PROVIDERS.get(_infer_provider(model), ("", ""))
    host = urlsplit(base).hostname if base else default
    if host == "api.xiaomimimo.com":
        return host, "MIMO_API_KEY"
    # A custom gateway may be anonymous. Do not expose ports, paths, queries or credentials.
    return host or "", required if host == default else ""


def review_model_settings(task: dict) -> dict:
    """Resolve current readiness on refresh. Typing a key needn't change the approved route."""
    clients = _clients(task)
    policy = task.get("model_budget") or {}
    active = model_policy(task, clients=clients)
    hosts, missing = [], []
    for client in clients:
        host, required = _destination(_target(client.model, client.base_url))
        if host:
            hosts.append(host)
        if required and not (client.api_key or "").strip():
            missing.append(required)
    return {
        "destinations": list(dict.fromkeys(hosts)),
        "missing_credentials": list(dict.fromkeys(missing)),
        "model_config_changed": any(policy.get(key) != value for key, value in active.items()),
    }


def _cost(tokens: int, rate: str) -> Decimal:
    return tokens * Decimal(rate) / 1_000_000


def usage_summary(policy: dict, calls: list[dict]) -> dict:
    known = sum(row.get("total_tokens", 0) for row in calls)
    unknown = [row for row in calls if "total_tokens" not in row]
    manual = policy.get("reconciliation")
    unsettled = [row for row in unknown if not manual or row["number"] != manual["number"]]
    charged = known + sum(row["reserved_tokens"] for row in unsettled)
    if manual:
        charged += manual["total_tokens"]
    rate = policy["rate_cny_per_million"]
    return {
        **policy, "calls_total": len(calls), "known_tokens": known, "charged_tokens": charged,
        "unknown_usage_calls": len(unknown), "unsettled": unsettled[0] if unsettled else None,
        "conservative_cny": format(_cost(charged, rate), "f") if rate else None,
    }


def reconcile_usage(task: dict, number: int, total_tokens: int) -> dict:
    """Keep the immutable request, including the absence of a provider receipt."""
    summary = task.get("model_budget") or {}
    pending = summary.get("unsettled")
    interrupted = task.get("status") == "completed" and task.get("explanation_status") == "interrupted"
    if (not (task.get("status") in {"failed", "cancelled"} or interrupted) or not pending
            or pending["number"] != number or summary.get("reconciliation")):
        raise ValueError("只能对已中止任务中尚未核对的请求补记一次。")
    receipt = {"source": "user", "number": number, "total_tokens": total_tokens,
               "recorded_at": datetime.now(timezone.utc).isoformat()}
    return usage_summary({**summary, "reconciliation": receipt}, task["model_calls"])


def require_unbudgeted_context() -> None:
    """Sync and streamed responses cannot currently settle a task reservation."""
    budget = ACTIVE_BUDGET.get()
    if budget is not None:
        budget._halt("MODEL_USAGE_UNSUPPORTED")


class TaskBudget:
    """One instance spans every phase, client and repair in a single task."""

    def __init__(self, task: dict, manager):
        from app.config.setting import settings
        self.task = task
        self.manager = manager
        self.summary = task.get("model_budget") or {}
        self.calls = task.get("model_calls", [])
        used = sum(row.get("seconds", 0) for row in self.calls) if task.get("review_requests") else 0
        self.deadline = time.monotonic() + self.summary.get("max_seconds", settings.MODEL_MAX_SECONDS) - used
        self.stop: BudgetStop | None = None
        self._task_timer: asyncio.Timeout | None = None

    def _interruption_code(self) -> str:
        # asyncio can fire a timer up to one clock tick early. The task timer's own
        # expiry distinguishes this from a shorter stage timeout or a provider error.
        if (self._task_timer and self._task_timer.expired()) or time.monotonic() >= self.deadline:
            return "MODEL_TIME_LIMIT"
        return "MODEL_USAGE_UNKNOWN"

    def _halt(self, code: str):
        if not self.stop:
            self.stop = BudgetStop(code)
        raise self.stop

    def _save(self, calls: list[dict]):
        summary = usage_summary(self.summary, calls)
        try:
            saved = self.manager.update_task_fields(self.task["task_id"], model_budget=summary, model_calls=calls)
        except OSError:
            saved = None
        if not saved:
            self._halt("MODEL_LEDGER_ERROR")
        self.summary, self.calls = summary, calls

    def _confirmed_request(self, kwargs):
        decision = self.task.get("model_confirmation") or {}
        approval = decision.get("tool_request") or {}
        return (decision.get("version") == "4" and self.task.get("status") == "running"
                and approval.get("number") == len(self.calls)+1 and approval.get("model") == FLASH
                and _target(kwargs["model"], kwargs.get("api_base"))[0] == FLASH
                and kwargs.get("num_retries") == 0 and kwargs.get("tool_choice") == "auto"
                and approval.get("payload_sha256") == tool_payload_digest(
                    kwargs["messages"], kwargs.get("tools"), kwargs["max_tokens"]))

    def _reserve(self, kwargs: dict):
        if self.stop:
            raise self.stop
        policy = self.summary
        if (self.task.get("modeling_mode") == "guided" and self.task.get("suggestion_status") != "running"
                and self.task.get("explanation_status") != "running" and not self._confirmed_request(kwargs)):
            self._halt("MODEL_USAGE_UNSUPPORTED")
        if not policy or self.task.get("offline_example"):
            self._halt("MODEL_CONFIG_CHANGED")
        if policy["unknown_usage_calls"]:
            self._halt("MODEL_USAGE_UNKNOWN")
        current = model_policy(self.task)
        target = _target(kwargs["model"], kwargs.get("api_base"))
        if _fingerprint(target) not in policy["routes"] or any(policy.get(k) != v for k, v in current.items()):
            self._halt("MODEL_CONFIG_CHANGED")
        if not policy["rate_cny_per_million"]:
            self._halt("MODEL_RATE_MISSING")
        if _destination(target)[1] and not (kwargs.get("api_key") or "").strip():
            self._halt("MODEL_KEY_MISSING")
        if time.monotonic() >= self.deadline:
            self._halt("MODEL_TIME_LIMIT")
        if len(self.calls) >= policy["max_calls"]:
            self._halt("MODEL_CALL_LIMIT")
        reserve = reserve_tokens(kwargs["messages"], kwargs.get("tools"), kwargs["max_tokens"])
        total = policy["charged_tokens"] + reserve
        if total > policy["max_tokens"]:
            self._halt("MODEL_TOKEN_LIMIT")
        if _cost(total, policy["rate_cny_per_million"]) > Decimal(policy["max_cny"]):
            self._halt("MODEL_COST_LIMIT")
        if target[0] == FLASH:
            kwargs["api_base"] = target[1]
        self._save([*self.calls, {
            "number": len(self.calls) + 1, "model": target[0], "status": "started",
            "reserved_tokens": reserve, "max_tokens": kwargs["max_tokens"],
            "started_at": datetime.now(timezone.utc).isoformat(),
        }])

    async def request(self, send, kwargs):
        self._reserve(kwargs)
        started = time.monotonic()
        row = dict(self.calls[-1])
        try:
            remaining = self.deadline - started
            if remaining <= 0:
                row.update(status="not_sent", total_tokens=0)
                self._halt("MODEL_TIME_LIMIT")
            kwargs["timeout"] = min(kwargs["timeout"], remaining)
            response = await asyncio.wait_for(send(**kwargs), timeout=kwargs["timeout"])
            usage = getattr(response, "usage", None)
            if hasattr(usage, "model_dump"):
                usage = usage.model_dump()
            if not valid_usage(usage):
                self._halt("MODEL_USAGE_UNKNOWN")
            row.update(status="returned", total_tokens=usage["total_tokens"])
            if "prompt_tokens" in usage:
                row.update(prompt_tokens=usage["prompt_tokens"], completion_tokens=usage["completion_tokens"])
            if row["total_tokens"] > row["reserved_tokens"]:
                self._halt("MODEL_RESERVATION_EXCEEDED")
            return response
        except asyncio.CancelledError:
            row["status"] = "interrupted"
            # A stage's wait_for may catch the cancellation as a timeout and keep
            # going. Keep the stop signal independent of that exception, while
            # still propagating an explicit user cancellation to the workflow.
            if self.stop is None:
                self.stop = BudgetStop(self._interruption_code())
            raise
        except Exception:
            self._halt(self._interruption_code())
        finally:
            if row["status"] == "started":
                row["status"] = "unknown"
            row["seconds"] = round(time.monotonic() - started, 3)
            self._save([*self.calls[:-1], row])

    async def run(self, stream):
        """Bind only while advancing the workflow. A stage may catch a transport error."""
        async with aclosing(stream):
            while True:
                token = ACTIVE_BUDGET.set(self)
                try:
                    async with asyncio.timeout(self.deadline - time.monotonic()) as timeout:
                        self._task_timer = timeout
                        event = await anext(stream)
                except StopAsyncIteration:
                    if self.stop:
                        raise self.stop
                    return
                except TimeoutError:
                    if timeout.expired():
                        self._halt("MODEL_TIME_LIMIT")
                    raise
                finally:
                    self._task_timer = None
                    ACTIVE_BUDGET.reset(token)
                if self.stop:
                    raise self.stop
                yield event
