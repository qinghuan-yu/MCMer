"""Human-readable exploration belongs to the decision, never to the result registry."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.guidance.formula_sheet import formula_scope
from app.guidance.science_sheet import science_scope
from app.guidance.model_sheet import DraftModel, review_draft
from app.guidance.recovery import canonical_digest
from app.guidance.route_model import route_summary


Text = Annotated[str, Field(min_length=1, max_length=800)]
Items = Annotated[list[Text], Field(max_length=10)]
RequiredItems = Annotated[list[Text], Field(min_length=1, max_length=10)]


class Proposal(BaseModel):
    """The model proposes exactly one executable scope, or leaves it open for discussion."""
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    understanding: Text
    assumptions: Items
    approaches: RequiredItems
    method: Text
    steps: RequiredItems
    checks: RequiredItems
    questions: Items
    draft: DraftModel | None


class Plan(Proposal):
    source_digest: str
    origin: Literal["local", "ai"]
    feedback: str = Field(max_length=1500)
    scope: str
    ready: bool
    reason: str
    key: str

    def check_binding(self, source_digest, draft):
        if (not self.ready or self.questions or self.reason or self.source_digest != source_digest
                or self.draft != draft or self.scope != scope(draft.model_dump())
                or self.key != canonical_digest(self.model_dump(exclude={"key"}))):
            raise ValueError("审核方案与实际条件或原件不符，请重新核对。")


def scope(draft):
    if not draft:
        return "只讨论方案，尚未指定可用的计算工具。"
    if draft["kind"] == "numpy":
        return science_scope(draft)
    if draft["kind"] == "formula":
        return formula_scope(draft)
    if draft["kind"] == "route":
        return " / ".join(filter(None, (draft["filename"], draft["sheet"], route_summary(draft))))
    if draft["kind"] == "regression":
        table = " / ".join(filter(None, (draft["filename"], draft["sheet"])))
        return f"{table} 全部观测，{draft['x']} 为自变量，{draft['y']} 为响应变量。"
    sense = {"maximize": "最大化", "minimize": "最小化"}.get(draft["sense"], "")
    variables = "、".join(draft["variables"])
    return f"{variables} 为非负整数，{sense} {draft['objective']}。限制条件为 " + "，".join(draft["constraints"])


def _local(draft, question):
    if draft["kind"] == "numpy":
        return dict(
            understanding="从选定列按原始行序计算，返回指定变量，保留每一步的中间量。",
            assumptions=["使用全部原始记录，不自动删行、排序、填补或换算单位。"],
            approaches=["用 Python 标量逐项复算，与 NumPy 或 SciPy 的批量计算对照。"],
            method="在工作区按签认的变量映射和数值表达式计算。",
            steps=["读取已选的原始列。", "按顺序求值，保留每一步的输入、计算式和结果。"],
            checks=["从原表重算每一步。", "人工核对单位、公式、坐标顺序和输出含义。"],
        )
    if draft["kind"] == "formula":
        return dict(
            understanding="按所给公式逐行计算各分量及其总和，对照响应变量。指定点按分量自身时刻取值。",
            assumptions=["分量相加，@ 后的延迟与 t 同单位。", "给定常数、函数、候选和系数界作为本次条件。"],
            approaches=["原表响应均值作为误差对照。", "给定公式并联合估计未知系数。"],
            method="固定参数直接代入。含未知系数时按全部原始行做最小二乘，在给定 k 候选内比较误差。",
            steps=["按 t 减去各项延迟，构造总量的观测方程。", "核对参数是否可辨识，按声明的系数界求解。"],
            checks=["从原表重建公式，复核全部候选、系数、取值、残差与误差。", "分量的物理解释与公式假设仍需人工复核。"],
        )
    if draft["kind"] == "route":
        return dict(
            understanding=f"从 {draft['start'] or '待定起点'} 到 {draft['end'] or '待定终点'}，寻找累计{draft['weight'] or '权重'}最小的一条有向路径。",
            assumptions=["每行只允许从起点走向终点，边权非负且固定。", "容量仅供流量核验，不限制路径。"],
            approaches=["按经过的边数选路，可用来对照。", "按边权累加选路，能区分耗时和里程。"],
            method="用 Dijkstra 算法求最短路",
            steps=["读取原表每一行，按起点和终点建有向图。", "沿边累加选定权重，记录更短路径的前驱，再从终点回溯。"],
            checks=["用 Bellman-Ford 独立复算最短距离，逐段对照原表并加总。"],
        )
    if draft["kind"] == "regression" and (draft["x"] or draft["y"] or re.search(r"拟合|回归|fit", question, re.I)):
        return dict(
            understanding="用选定表格的成对观测刻画两个变量的线性关系。",
            assumptions=["使用表头下全部原始观测，不删行或插补。", "仅描述现有数据，不能据此推断因果。"],
            approaches=["用响应均值作为对照。", "用带截距直线估计变化趋势。"],
            method="普通最小二乘法",
            steps=["核对自变量与响应变量的列方向。", "最小化残差平方和，计算截距与斜率。"],
            checks=["从原表用中心化求和复算系数，逐行检查拟合值和残差。"],
        )
    if draft["kind"] == "integer" and draft["objective"]:
        return dict(
            understanding="在给定资源和数量限制下，求一组使线性目标最优的非负整数决策。",
            assumptions=["变量均取非负整数，目标与约束是线性的。"],
            approaches=["枚举有限范围内的可行点。", "用整数规划求解器寻找最优解。"],
            method="整数规划求解，独立枚举核对",
            steps=["逐项转换变量、目标和限制。", "在确认范围内求解，回代验证全部约束。"],
            checks=["独立枚举可行点，对照目标值和最优性。"],
        )
    return dict(
        understanding="需要先明确要输出的量、输入数据和判定标准。",
        assumptions=[], approaches=["列出子问题之间的依赖。", "单独选取一个可核算的问题。"],
        method="等待细化方案", steps=["确认问题范围及可用数据。"], checks=["给出可独立核算的判据。"],
        questions=["本地未能确定计算方式。可以请 AI 探索方案，或补充条件后重新核对。"], draft=None,
    )


def make_plan(root: Path, digest: str, draft: dict, question: str, *, feedback="", ai: Proposal | None = None):
    content = (ai.model_dump() if ai else
               {"draft": draft, "questions": [], **_local(draft, question)})
    model = content["draft"]
    reason = ""
    if content["questions"]:
        reason = "请先澄清待确认事项并更新方案。"
    elif not model:
        reason = "该方向暂未绑定可核算的方法，仅供讨论。"
    else:
        try:
            review_draft(root, model)
        except (ValueError, ArithmeticError, OSError) as exc:
            reason = str(exc).splitlines()[0][:400]
    fields = dict(**content, source_digest=digest, feedback=feedback, origin="ai" if ai else "local",
                  ready=not reason, reason=reason, scope=scope(model))
    plan = Plan(**fields, key="")
    plan.key = canonical_digest(plan.model_dump(exclude={"key"}))
    return plan


def current_plan(task, digest, draft, question):
    stored = task.get("model_plan") or {}
    if stored.get("source_digest") == digest:
        return Plan.model_validate(stored)
    return make_plan(Path(task["work_dir"]), digest, draft, question)


def revise_route(draft, feedback, tables):
    """Recognize entire requests only. A partially parsed request must stay unapplied."""
    if draft.get("kind") != "route":
        raise ValueError("请在计算条件里直接修改，或请 AI 结合意见重拟方案。")
    request = feedback.strip().rstrip("。")
    ends = re.fullmatch(r"(?:改为|改成)?从\s*([\w.-]+?)\s*(?:到|至|→)\s*([\w.-]+)", request)
    if ends:
        return dict(draft, start=ends[1], end=ends[2])
    choice = re.fullmatch(
        r"(?:请)?(?:改为|改成|改用|改|选择)?(?:按|用|以)?(?:最小化|最短)?(?:总)?(时间|距离|里程|耗时|路程)"
        r"(?:最短|最小|为权重|计算)?(?:[，,]?(?:单位(?:用|为|是)?)?(分钟|小时|秒|公里|千米|米))?", re.sub(r"\s+", "", request))
    if choice:
        metric = choice[1]
        unit = choice[2]
        table = next((t for t in tables if (t["filename"], t["sheet"]) == (draft["filename"], draft["sheet"])), {})
        suitable = ("分钟", "小时", "秒") if metric in ("时间", "耗时") else ("公里", "千米", "米")
        if metric in table.get("columns", []) and unit in suitable:
            return dict(draft, weight=metric, unit=unit)
    raise ValueError("本地没有完整理解这条意见，未修改方案。可输入“改按距离，单位为公里”或“从 A 到 C”，也可以请 AI 重拟。")
