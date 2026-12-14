"""运行冻结的封档案例；复用默认生产流程，只负责预算、输入冻结和实测记录。"""
from __future__ import annotations

import argparse
import asyncio
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
import sys
import time

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
MODEL = "deepseek/deepseek-flash"
ENDPOINT = "https://api.deepseek.com"
DEFAULT_CASE = BACKEND / "closeout/portfolio_case.json"


from app.core.llm.budget import reserve_tokens, valid_usage as _valid_usage


def _peak_cost(usage):
    # 2026-12-14 官网峰值价，单位为元。缓存细目缺失时按未命中计。
    if "prompt_tokens" not in usage:
        return Decimal(8) * usage["total_tokens"] / 1_000_000
    prompt = usage["prompt_tokens"]
    hit = usage.get("prompt_cache_hit_tokens")
    if hit is None:
        hit = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    if type(hit) is not int or not 0 <= hit <= prompt:
        hit = 0
    return (Decimal("0.04") * hit + 2 * (prompt - hit) + 8 * usage["completion_tokens"]) / 1_000_000


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value, secret=""):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n"
    if secret:
        text = text.replace(secret, "[REDACTED]")
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(path)


def validate_case(case_path: Path):
    case_path = Path(case_path).resolve()
    case = json.loads(case_path.read_text(encoding="utf-8"))
    task_path = (case_path.parent / case["task_file"]).resolve()
    if not task_path.is_relative_to(case_path.parent) or sha(task_path) != case["task_sha256"]:
        raise ValueError("frozen task SHA mismatch")
    filenames = set()
    for item in case.get("attachments", []):
        name = item["file"]
        if (not isinstance(name, str) or not re.fullmatch(r"[\w-][\w. -]*\.(?:xlsx|csv)", name, re.I)
                or PureWindowsPath(name).is_reserved() or name.casefold() in filenames):
            raise ValueError("invalid or duplicate data filename")
        filenames.add(name.casefold())
        path = (case_path.parent / name).resolve()
        if path.parent != case_path.parent or not path.is_file() or sha(path) != item["sha256"]:
            raise ValueError("frozen attachment SHA mismatch")
    budget = case["budget"]
    if budget["model"] != "deepseek-flash" or budget["endpoint"] != ENDPOINT:
        raise ValueError("model or endpoint is outside authorization")
    for key, maximum in [("max_calls", 24), ("max_total_tokens", 400000),
                         ("max_total_run_seconds", 1800), ("max_runs", 2)]:
        if type(budget[key]) is not int or not 0 < budget[key] <= maximum:
            raise ValueError("frozen budget exceeds closeout boundary")
    return case


class BudgetLedger:
    def __init__(self, path, limits, case_sha):
        self.path = Path(path)
        binding = {"limits": limits, "case_sha256": case_sha}
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if self.state["binding"] != binding:
                raise ValueError("ledger binding changed; budgets cannot be reset")
        else:
            self.state = {"binding": binding, "calls": [], "runs": []}
            self.flush()
        self.limits = limits

    def flush(self):
        save(self.path, self.state)

    def charged_tokens(self):
        return sum(c["usage"]["total_tokens"] if c.get("usage") else c["reserved_tokens"]
                   for c in self.state["calls"])

    def check_usage(self):
        for record in self.state["calls"]:
            if not _valid_usage(record.get("usage")):
                raise RuntimeError("unknown token usage; stop further calls")
            if record["usage"]["total_tokens"] > record["reserved_tokens"]:
                raise RuntimeError("usage exceeds reservation; stop further calls")
            if record.get("status") != "returned":
                raise RuntimeError("failed provider call; stop further calls")

    def spend_summary(self):
        calls = self.state["calls"]
        known = [c["usage"] for c in calls if _valid_usage(c.get("usage"))]
        charged = self.charged_tokens()
        return {
            "calls_total": len(calls), "known_tokens": sum(u["total_tokens"] for u in known),
            "unknown_usage_calls": len(calls) - len(known), "charged_tokens": charged,
            "peak_estimate_cny": (format(sum(map(_peak_cost, known), Decimal(0)), ".8f")
                                  if len(known) == len(calls) else None),
            "conservative_cny": format(Decimal(8) * charged / 1_000_000, ".8f"),
        }

    def reserve(self, *, history, max_tokens, agent, tools=None):
        self.check_usage()
        if len(self.state["calls"]) >= self.limits["max_calls"]:
            raise RuntimeError("total API call budget exhausted")
        if type(max_tokens) is not int or not 0 < max_tokens <= 32768:
            raise ValueError("invalid output token limit")
        # UTF-8 字节数作为文本 token 的保守预留，并包含消息封装余量；不调用网络计数器。
        reserved = reserve_tokens(history, tools, max_tokens)
        if self.charged_tokens() + reserved > self.limits["max_total_tokens"]:
            raise RuntimeError("total token budget cannot reserve this request")
        if "max_cny" in self.limits and (self.charged_tokens() + reserved) * 8 > self.limits["max_cny"] * 1_000_000:
            raise RuntimeError("CNY budget cannot reserve this request")
        record = {"number": len(self.state["calls"]) + 1, "agent": agent, "status": "started",
                  "reserved_tokens": reserved, "max_tokens": max_tokens, "usage": None}
        self.state["calls"].append(record)
        self.flush()
        return record["number"]

    def finish(self, number, *, status, usage=None, **details):
        if not _valid_usage(usage):
            usage = None
        self.state["calls"][number - 1].update(status=status, usage=usage, **details)
        self.flush()

    def remaining_seconds(self):
        return self.limits["max_total_run_seconds"] - sum(r.get("seconds", 0) for r in self.state["runs"])

    def begin_run(self, *, code_sha, repair_evidence):
        runs = self.state["runs"]
        if any(r["status"] == "started" for r in runs):
            raise RuntimeError("unfinished run must be reconciled before another attempt")
        if len(runs) >= self.limits["max_runs"] or self.remaining_seconds() <= 0:
            raise RuntimeError("total run budget exhausted")
        if runs and (not repair_evidence or runs[-1]["code_sha"] == code_sha):
            raise RuntimeError("second run requires changed code and repair evidence")
        runs.append({"number": len(runs) + 1, "code_sha": code_sha,
                     "repair_evidence": repair_evidence, "status": "started"})
        self.flush()
        return len(runs)

    def end_run(self, *, status, seconds):
        self.state["runs"][-1].update(status=status, seconds=seconds)
        self.flush()


def prepare_run(case_path, root):
    case = validate_case(case_path)
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=False)
    target = root / "inputs/question" / case["task_file"]
    target.parent.mkdir(parents=True)
    shutil.copy2(Path(case_path).parent / case["task_file"], target)
    if sha(target) != case["task_sha256"]:
        raise ValueError("copied task SHA mismatch")
    for item in case.get("attachments", []):
        data = root / "data" / item["file"]
        data.parent.mkdir(exist_ok=True)
        shutil.copy2(Path(case_path).parent / item["file"], data)
        if sha(data) != item["sha256"]:
            raise ValueError("copied attachment SHA mismatch")
    from app.services.source_ingest import ingest_question_source
    from app.artifacts.evidence_profile import build_evidence_profile
    task = {"task_id": root.name, "work_dir": str(root), "workflow_mode": "standard", "task_type": "guidance"}
    task.update(ingest_question_source(str(target), task))
    build_evidence_profile(root)
    save(root / "task_input.json", task)
    return task


def validate_request(request, *, allowed_data=None):
    if request.get("max_attempts") != 1:
        raise ValueError("unrecorded retries are prohibited")
    if allowed_data is not None:
        # 请求只来自新建的隔离任务；再检查序列化后的模型与工具反馈，不记录可疑内容。
        history = json.dumps(request["history"], ensure_ascii=False)
        data_refs = set(re.findall(r"\bdata/([\w.-]+\.(?:xlsx|csv))\b", history, re.I))
        if (data_refs - set(allowed_data) or re.search(
                r"(?:(?<!\w)[A-Za-z]:\\{2,}|/(?:home|Users|root)/|\.local/|runtime_config\.json|tests/fixtures/)",
                history, re.I)):
            raise ValueError("request material outside the approved public inputs")
    supplied = request.get("tools")
    if not supplied:
        return
    from app.guidance.math_workspace import MathWorkspace

    agent = str(request.get("agent_name") or "").split("_", 1)[0]
    allowed = MathWorkspace.tools()
    if (agent not in {"GuidanceModeler", "GuidanceModelReviser"} or not isinstance(supplied, list)
            or len(supplied) != len(allowed) or any(tool not in supplied for tool in allowed)):
        raise ValueError("only the registered mathematical workspace tools may be sent during modeling")


def build_pipeline(*, ledger=None, root=None, secret="", live=False, allowed_data=None):
    from app.guidance import workflow
    from app.core.llm.llm import LLM

    class RecordedLLM(LLM):
        def __init__(self, **kwargs):
            kwargs.pop("model")
            super().__init__(model=MODEL, api_key=secret, base_url=ENDPOINT, **kwargs)
            if self.model != MODEL or self.base_url != ENDPOINT or self.api_key != secret:
                raise ValueError("provider or credential binding changed")

        async def chat(self, **kwargs):
            validate_request(kwargs, allowed_data=allowed_data)
            outgoing = {"model": self.model, "endpoint": self.base_url,
                        "temperature": self.temperature, **kwargs}
            if secret in json.dumps(outgoing, ensure_ascii=False):
                raise ValueError("credential appeared in request content")
            number = ledger.reserve(history=kwargs["history"], max_tokens=kwargs["max_tokens"],
                                    agent=kwargs.get("agent_name"), tools=kwargs.get("tools"))
            save(root / "api" / f"{number:03d}_request.json", outgoing, secret)
            print(json.dumps({"event": "api_started", "number": number, "agent": kwargs.get("agent_name")}), flush=True)
            started = time.monotonic()
            try:
                response = await super().chat(**kwargs)
                save(root / "api" / f"{number:03d}_response.json", response.model_dump(mode="json"), secret)
                usage = response.usage.model_dump() if response.usage else None
                ledger.finish(number, status="returned", usage=usage,
                              finish_reason=response.choices[0].finish_reason)
                ledger.check_usage()
                if response.model != "deepseek-flash":
                    raise RuntimeError("provider returned an unexpected model")
                return response
            except BaseException as error:
                message = str(error).replace(secret, "[REDACTED]")
                recorded = ledger.state["calls"][number - 1]
                ledger.finish(number, status="failed", usage=recorded.get("usage"),
                              error_type=type(error).__name__, error=message)
                save(root / "api" / f"{number:03d}_failure.json", ledger.state["calls"][number - 1], secret)
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise RuntimeError(message) from None
            finally:
                ledger.state["calls"][number - 1]["seconds"] = round(time.monotonic() - started, 3)
                ledger.flush()
                print(json.dumps({"event": "api_finished", **ledger.state["calls"][number - 1]}, ensure_ascii=True), flush=True)

    class NoNetworkLLM:
        def __init__(self, **kwargs):
            self.model, self.base_url = MODEL, ENDPOINT

        async def chat(self, **kwargs):
            raise AssertionError("dry preparation must not call the model")

    original = workflow.LLM
    workflow.LLM = RecordedLLM if live else NoNetworkLLM
    try:
        return workflow.build_default_guidance_pipeline("standard")
    finally:
        workflow.LLM = original


def math_runtime_snapshot(runtime_dir):
    """实际执行的 Node 版本、锁定版本与本机模块字节共同进入运行回执。"""
    lock = json.loads((runtime_dir / "package-lock.json").read_bytes())
    for relative, metadata in lock["packages"].items():
        if relative:
            installed = json.loads((runtime_dir / relative / "package.json").read_bytes())
            if installed["version"] != metadata["version"]:
                raise ValueError(f"installed DeepSeek Harness dependency version mismatch: {relative}")
    modules = runtime_dir / "node_modules"
    files = sorted(p for p in modules.rglob("*") if p.suffix in {".js", ".cjs", ".mjs", ".json", ".node", ".wasm"})
    content = [(p.relative_to(modules).as_posix(), sha(p)) for p in files]
    return {"node": subprocess.check_output(["node", "--version"], text=True).strip(),
            "package_lock_sha256": sha(runtime_dir / "package-lock.json"),
            "installed_code_sha256": hashlib.sha256(json.dumps(content).encode()).hexdigest()}


def code_sha(runtime_snapshot):
    files = [*sorted((BACKEND / "app").rglob("*.py")), Path(__file__).resolve(),
             BACKEND / "scripts/public_trials.py",
             *(BACKEND / "dsh" / name for name in ("math-turn.mjs", "package.json", "package-lock.json"))]
    payload = [(p.relative_to(BACKEND).as_posix(), sha(p)) for p in files]
    payload.append(("installed_math_runtime", runtime_snapshot))
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, default=DEFAULT_CASE)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--repair-evidence", type=Path)
    args = parser.parse_args()
    case = validate_case(args.case)
    suite_root = args.root.resolve()
    from scripts import public_trials
    if args.live and public_trials.in_scope(args.case, case.get("case_id"), suite_root):
        public_trials.preflight(args.case, suite_root)
    suite_root.mkdir(parents=True, exist_ok=True)
    # 拒绝并发写入同一账本。中断留下锁时须核对在途请求，不能另起目录清零。
    lock = suite_root / "run.lock"
    lock_fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.close(lock_fd)
    try:
        if not args.live:
            root = suite_root / "dry"
            prepare_run(args.case, root)
            pipeline = build_pipeline(live=False)
            metadata = {"mode": "dry", "api_calls": 0, "case_sha256": sha(args.case),
                        "stages": {k: type(v).__name__ for k, v in pipeline._stages.items()}}
            save(root / "run_summary.json", metadata)
            print(json.dumps(metadata))
            return
        from app.services.config_manager import config_manager
        from app.utils.log_util import logger
        secret = config_manager.get_effective_key("DEEPSEEK_API_KEY")
        if not secret:
            raise RuntimeError("DeepSeek credential is unavailable")
        logger.remove()
        logger.add(lambda message: print(str(message).replace(secret, "[REDACTED]"), end="", flush=True), level="WARNING")
        ledger = BudgetLedger(suite_root / "ledger.json", case["budget"], sha(args.case))
        repair = sha(args.repair_evidence) if args.repair_evidence else None
        config_hash = sha(config_manager.CONFIG_FILE)
        runtime_snapshot = math_runtime_snapshot(BACKEND / "dsh")
        current_code = code_sha(runtime_snapshot)
        number = ledger.begin_run(code_sha=current_code, repair_evidence=repair)
        root = suite_root / f"run-{number:02d}"
        started = time.monotonic()
        summary = {"status": "failed", "run": number}
        events = []
        try:
            task = prepare_run(args.case, root)
            pipeline = build_pipeline(ledger=ledger, root=root, secret=secret, live=True,
                                      allowed_data={item["file"] for item in case.get("attachments", [])})
            metadata = {"mode": "live", "model": MODEL, "endpoint": ENDPOINT,
                "case_sha256": sha(args.case), "code_sha256": current_code, "budget": case["budget"],
                "math_runtime": runtime_snapshot,
                "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=BACKEND, text=True).strip(),
                "stages": {k: type(v).__name__ for k, v in pipeline._stages.items()}}
            save(root / "run_metadata.json", metadata, secret)
            async with asyncio.timeout(ledger.remaining_seconds()):
                async for event in pipeline.run(root.name, task):
                    events.append(event)
                    save(root / "pipeline_events.json", events, secret)
                    stage = event.get("data", {}).get("stage", event["type"])
                    snapshot = root / "stage_snapshots" / f"{len(events):02d}-{stage}"
                    snapshot.mkdir(parents=True)
                    for path in root.glob("*.json"):
                        shutil.copy2(path, snapshot / path.name)
                    if event["type"] == "result":
                        summary.update(status=event["data"].get("status", "failed"), pipeline_result=event["data"])
                    print(json.dumps({"event": "pipeline", "stage": stage}, ensure_ascii=True), flush=True)
        except Exception as error:
            summary.update(error_type=type(error).__name__, error=str(error).replace(secret, "[REDACTED]"))
        finally:
            summary["seconds"] = round(time.monotonic() - started, 3)
            checks = {
                "persistent_config_unchanged": lambda: config_hash == sha(config_manager.CONFIG_FILE),
                "code_unchanged": lambda: current_code == code_sha(math_runtime_snapshot(BACKEND / "dsh")),
                "task_unchanged": lambda: sha(root / "inputs/question" / case["task_file"]) == case["task_sha256"],
                "attachments_unchanged": lambda: all(sha(root / "data" / item["file"]) == item["sha256"]
                                                     for item in case.get("attachments", [])),
                "credential_scan_passed": lambda: all(secret.encode() not in p.read_bytes()
                                                      for p in root.rglob("*") if p.is_file()),
            }
            for field, check in checks.items():
                try:
                    summary[field] = check()
                except (OSError, ValueError, LookupError, TypeError, subprocess.SubprocessError) as error:
                    summary[field] = False
                    summary.setdefault("verification_errors", {})[field] = type(error).__name__
                if not summary[field]:
                    summary["status"] = "failed"
            try:
                ledger.check_usage()
            except RuntimeError as error:
                summary.update(status="failed", stop_reason=str(error))
            ledger.end_run(status=summary["status"], seconds=summary["seconds"])
            summary.update(ledger.spend_summary())
            save(root / "run_summary.json", summary, secret)
            print(json.dumps({"event": "finished", **summary}, ensure_ascii=True), flush=True)
    finally:
        lock.unlink()


if __name__ == "__main__":
    asyncio.run(main())
