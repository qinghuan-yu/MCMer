"""document validation responsibilities."""

from __future__ import annotations

import re
from typing import Any
from app.utils.figure_artifacts import normalize_artifact_path


_TOOL_PROTOCOL_RE = re.compile(
    r"(<\s*[｜|]+\s*DSML\s*[｜|]+|</\s*[｜|]+\s*DSML\s*[｜|]+|"
    r"\btool_calls\b|invoke\s+name\s*=|parameter\s+name\s*=|run_script)",
    re.IGNORECASE,
)


_COVERAGE_DISCLOSURE_TERMS = (
    "partial coverage",
    "partial result",
    "blocked",
    "interrupted",
    "incomplete",
    "limitation",
    "limited",
    "provisional",
    "salvaged",
    "pending review",
    "部分覆盖",
    "部分结果",
    "被阻断",
    "阻断",
    "中断",
    "未完成",
    "未能",
    "无法",
    "受限",
    "局限",
    "保全",
    "待复核",
    "需复核",
    "临时结果",
    "降级",
)


_RESULT_OVERVIEW_FORBIDDEN_TERMS = (
    "fitting_curve",
    "residual_plot",
    "comparison_bar",
    "mechanism",
    "workflow",
    "fitted curve",
    "residual plot",
    "model shape",
    "curve shape",
    "function shape",
    "拟合曲线",
    "拟合函数",
    "函数曲线",
    "函数整体形态",
    "整体形态",
    "残差图",
    "对比柱状图",
    "机理图",
    "流程图",
    "平直线",
    "正弦波动",
    "正弦周期",
    "波峰",
    "波谷",
)


def _contains_tool_protocol_text(content: str) -> bool:
    if not content:
        return False
    matches = _TOOL_PROTOCOL_RE.findall(content)
    if any("DSML" in str(match).upper() for match in matches):
        return True
    lowered = content.lower()
    return (
        "tool_calls" in lowered
        and ("invoke name" in lowered or "parameter name" in lowered or "run_script" in lowered)
    )


class FinalizationValidationError(ValueError):
    """Machine-readable finalization validation failure."""

    def __init__(self, message: str, error_code: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.error_code = error_code
        self.error_type = "finalizer_validation"
        self.details = details or {}


# Whole-line alternatives for editorial material in a rendered Guidance report.
# Everything else (including limitations without digits) remains verbatim.
GUIDANCE_WORDING = (
    ("# 建模指导方案", "# 建模指导", "# 数学建模指导报告"),
    ("## 可信度摘要", "## 验证摘要"),
    ("## 问题理解", "## 问题概述"),
    ("## 数据与来源", "## 数据来源"),
    ("## 模型选择理由", "## 选模依据"),
    ("## 分问题建模步骤", "## 各问的建模步骤"),
    ("## 复核与稳健性", "## 复核与稳健性分析"),
    ("## 论文转化建议", "## 论文写作建议"),
    ("## 可复现附件说明", "## 复算材料"),
    ("依据题目拆解契约完成当前子问题的建模与计算。", "根据拆题结果对本问建模并计算。"),
    ("参数与约束见审核后的 ModelIR。各项输出按执行清单中的求解器及节点登记。",
     "审核后的 ModelIR 列出了参数和约束。各项输出按执行清单中的求解器和节点登记。"),
    ("将模型选择、核心假设、参数来源、约束条件和数值复核分别写入论文，禁止把待确认前提写成既定事实。",
     "论文应分别说明选模依据、核心假设、参数来源、约束和数值复核。待确认的前提须明确标注。"),
)
_WORDING_KEYS = {choice: variants[0] for variants in GUIDANCE_WORDING for choice in variants}


def guidance_wording_options(markdown: str) -> dict[str, list[str]]:
    """Offer the same alternatives to readers and to the writer."""
    lines = set(markdown.splitlines())
    return {
        current: [other for other in variants if other != current]
        for variants in GUIDANCE_WORDING for current in variants if current in lines
    }


def validate_guidance_wording(source: str, proposed: str) -> None:
    """Treat the audited publication as immutable except for equivalent editorial lines."""
    def protected(text: str):
        lines = text.replace("\r\n", "\n").strip("\n").split("\n")
        return [_WORDING_KEYS.get(line, line) for line in lines]

    if not source.strip() or protected(source) != protected(proposed):
        raise FinalizationValidationError(
            "润色稿改变了原报告的受保护内容，未发布。请仅修改标题和可选说明。修改数学条件或结论请重新建模。",
            error_code="POLISH_EVIDENCE_CHANGED",
        )


def validate_bound_document(markdown: str, normalized: str, payload: dict[str, Any]) -> str:
    """Retain audited Markdown, including blank lines that the paper exporter collapses."""
    if not payload.get("guidance_origin"):
        return normalized
    validate_guidance_wording(payload.get("paper_content", ""), markdown)
    approved = markdown.replace("\r\n", "\n").strip("\n") + "\n"
    if normalized not in (approved, re.sub(r"\n{3,}", "\n\n", approved)):
        raise FinalizationValidationError(
            "导出时原报告内容发生变化，未发布。修改数学条件或结论请重新建模。",
            error_code="POLISH_EVIDENCE_CHANGED",
        )
    return approved


def _writer_context_from_payload(result_payload: dict[str, Any] | None) -> dict[str, Any]:
    """Return the final writer context embedded in a result payload."""
    if not isinstance(result_payload, dict):
        return {}

    direct_context = result_payload.get("writer_context")
    if isinstance(direct_context, dict):
        return direct_context

    stages = result_payload.get("stages")
    if isinstance(stages, dict):
        stage_context = stages.get("writer_context")
        if isinstance(stage_context, dict):
            return stage_context

    return {}


def _validate_coverage_disclosure(markdown: str, result_payload: dict[str, Any] | None) -> None:
    """Require partial-coverage papers to disclose that status in the final text."""
    writer_context = _writer_context_from_payload(result_payload)
    diagnostics = writer_context.get("coverage_diagnostics")
    if not isinstance(diagnostics, dict):
        return
    if not diagnostics.get("must_disclose_partial"):
        return

    normalized_text = (markdown or "").lower()
    if any(term.lower() in normalized_text for term in _COVERAGE_DISCLOSURE_TERMS):
        return

    details = {
        "coverage_status": diagnostics.get("coverage_status"),
        "blocked_count": diagnostics.get("blocked_count"),
        "verified_count": diagnostics.get("verified_count"),
        "provisional_verified_count": diagnostics.get("provisional_verified_count"),
    }
    raise FinalizationValidationError(
        "Final paper must disclose partial coverage, blocked results, or provisional results.",
        error_code="FINALIZER_MISSING_COVERAGE_DISCLOSURE",
        details=details,
    )


def _validate_result_overview_semantics(markdown: str, result_payload: dict[str, Any] | None) -> None:
    """Reject text that relabels a numeric result overview as another figure type."""
    writer_context = _writer_context_from_payload(result_payload)
    available = writer_context.get("available_figures")
    if not isinstance(available, list):
        return

    overview_paths = {
        normalize_artifact_path(item.get("path"))
        for item in available
        if isinstance(item, dict)
        and str(item.get("semantic_role") or item.get("figure_role") or "").strip().lower()
        in {"result_overview", "data_overview"}
        and str(item.get("path") or "").strip()
    }
    if not overview_paths:
        return

    content = markdown or ""
    for match in re.finditer(r"!\[[^\]]*\]\(([^)]+)\)", content):
        raw_target = match.group(1).strip().strip("<>")
        target = normalize_artifact_path(raw_target.split(" ", 1)[0].strip("'\""))
        if target not in overview_paths:
            continue

        start = max(0, match.start() - 500)
        end = min(len(content), match.end() + 900)
        context = content[start:end].lower()
        matched_terms = [
            term for term in _RESULT_OVERVIEW_FORBIDDEN_TERMS
            if term.lower() in context
        ]
        if matched_terms:
            raise FinalizationValidationError(
                "Result overview figures may only be described as labeled numeric summaries.",
                error_code="FINALIZER_RESULT_OVERVIEW_RELABEL",
                details={"path": target, "matched_terms": matched_terms[:5]},
            )
