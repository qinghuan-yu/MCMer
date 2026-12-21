"""Compare source statements with the editable model, without solving or guessing their meaning."""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.guidance.model_sheet import SourceClause, _normalize, _sentences, suggest_draft
from app.guidance.model_validation.source_linear import _BOUND, _NAME
from app.guidance.recovery import canonical_digest
from app.guidance.route_model import route_summary


class ReviewData(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Check(ReviewData):
    id: int
    source: str
    field: str
    expected: str
    current: str
    status: Literal["matched", "adjusted", "pending"]
    allowed: list[str] = Field(default_factory=list)


class Review(ReviewData):
    key: str
    items: list[Check]
    targets: list[str]
    hint: str


class Selection(ReviewData):
    key: str = Field(pattern="^[a-f0-9]{64}$")
    id: int = Field(ge=1)


class Link(Selection):
    action: Literal["link"]
    target: str = Field(max_length=1600)


class Exclude(Selection):
    action: Literal["exclude"]
    reason: str = Field(max_length=300)


Resolution = Annotated[Link | Exclude, Field(discriminator="action")]


def validate_choices(review: Review, choices: list[Resolution], *, complete: bool):
    required = {item.id: item for item in review.items if item.status == "pending"}
    for choice in choices:
        item = required.pop(choice.id, None)
        if not item or choice.key != review.key:
            raise ValueError("原件、模型或核对项已改变，请重新核对。")
        if choice.action == "exclude":
            if complete and not choice.reason.strip():
                raise ValueError("请写明这条原文不纳入本次计算的理由。")
        elif choice.target not in item.allowed:
            raise ValueError("请关联本次草稿中对应的内容，或说明不纳入的理由。")
    if complete and required:
        raise ValueError(f"还有 {len(required)} 条原文需要核对。请补入并关联对应内容，或逐条说明本次不纳入的原因。")


def _compact(text: str):
    return re.sub(r"\s+", "", _normalize(text))


def _integer_strict_bound(source: str):
    """Only for a single integer variable and a literal integer threshold."""
    match = re.fullmatch(rf"({_NAME})\s*([<>])\s*([+-]?\d{{1,13}})", _normalize(source))
    if match:
        name, sign, limit = match.groups()
        return f"{name} {sign}= {int(limit) + (-1 if sign == '<' else 1)}"
    return ""


def _field_values(draft: dict):
    if draft["kind"] == "route":
        return {"route": route_summary(draft)}
    if draft["kind"] == "regression":
        return {"x": draft["x"], "y": draft["y"], "fit": "全部观测 · 带截距直线",
                "table": " / ".join(filter(None, (draft["filename"], draft["sheet"])))}
    direction = {"maximize": "最大化", "minimize": "最小化"}.get(draft["sense"], "")
    return {"variables": "、".join(draft["variables"]),
            "objective": f"{direction} {draft['objective']}" if direction and draft["objective"] else ""}


def _row_matches(clauses: list[SourceClause], draft: dict):
    # Reserve exact matches before looking for changes. Reordering must never mask a missing row.
    rows = {i: row for i, row in enumerate(draft.get("constraints", []), 1) if row.strip()}
    remaining = dict(rows)
    matches = {}
    for i, clause in enumerate(clauses):
        if clause.field != "constraint":
            continue
        for index, row in remaining.items():
            if _compact(row) == _compact(clause.expected):
                matches[i] = remaining.pop(index)
                break
    for i, clause in enumerate(clauses):
        if i in matches or clause.field != "constraint":
            continue
        original = _BOUND.fullmatch(clause.expected)
        for index, row in remaining.items():
            changed = _BOUND.fullmatch(_normalize(row))
            if changed and original and _compact(changed[1]) == _compact(original[1]):
                matches[i] = remaining.pop(index)
                break
    return matches, remaining


def _support_hint(question, draft, notes):
    if draft["kind"] == "route":
        return ""
    if draft["kind"] == "regression":
        return next((note for note in notes if "无法用全部原始观测" in note), "")
    if not draft["objective"]:
        if notes and "编辑容量" in notes[0]:
            return notes[0] + "请单独提交能完整表达的子问题。"
        if re.search(r"次序|排序|排列|顺序", question) and len(re.findall(r"(?m)^\s*\d+[）).、]", question)) >= 2:
            return ("这是一道涉及次序选择的多问题目。此处只能计算单个有界非负整数线性模型，"
                    "无法同时评价策略、证明准则和讨论多个情形。请选定一个具体情形，另建可独立核对的子问题。")
        if any("一个线性目标" in note for note in notes):
            return "这里只能计算一个线性目标。请分开提交不同目标，并检查是否有变量相乘或乘方。"
        if not draft["variables"] and not draft["constraints"]:
            return ("未找到能直接计算的式子。若能用非负整数表示数量，请手动填写变量、一个线性目标和限定范围的约束，"
                    "再将原文与式子逐条对应。若是数据拟合，请改选一元回归并上传数据表。")
    return ""


def compare_sheet(question: str, tables: list[dict], digest: str, draft: dict | None = None, *, ai=False):
    notes, clauses = [], []
    local = suggest_draft(question, tables, notes=notes, clauses=clauses)
    draft = draft or local
    if draft["kind"] in {"formula", "numpy"}:
        # Preserve complete source lines. Never infer that a free-form instruction matches an equation.
        numeric = draft["kind"] == "numpy"
        targets = ["本版科学计算步骤和输出" if numeric else "本版全部公式及取值条件", "所选原表及列"]
        label, code = ("步骤", draft["code"]) if numeric else ("分量", draft["equations"])
        targets.extend(f"{label} · {line.strip()}" for line in code.splitlines()
                       if line.strip() and len(line) <= 600)
        items = [Check(id=i, source=line, field=draft["kind"], expected="", current="", status="pending", allowed=targets)
                 for i, line in enumerate(filter(None, map(str.strip, question.splitlines())), 1)]
        key = canonical_digest({"source_digest": digest, "draft": draft})
        return local, [], Review(key=key, items=items, targets=targets, hint="")
    fields = _field_values(draft)
    matches, extra = _row_matches(clauses, draft)
    targets = []
    if draft["kind"] == "integer":
        if fields["variables"]:
            targets.append("变量 · " + fields["variables"])
        if fields["objective"] and not any(c.field == "objective" for c in clauses):
            targets.append("目标 · " + fields["objective"])
        targets.extend(f"约束 {i} · {row}" for i, row in extra.items())
    items = []
    for i, clause in enumerate(clauses):
        expected = clause.expected
        current = matches.get(i, fields.get(clause.field, ""))
        if clause.field == "unknown" and draft["kind"] == "integer":
            strict = _integer_strict_bound(clause.source)
            if strict:
                expected = strict
                current = next((row for row in draft["constraints"] if _compact(row) == _compact(strict)), "")
        status = "pending"
        allowed = []
        if current:
            # An AI suggestion changing a source field is not a human edit.
            same = _compact(current) == _compact(expected) if clause.field in {"objective", "constraint", "unknown"} else current == expected
            status = "matched" if same else "pending" if ai else "adjusted"
        elif clause.field in {"unknown", "constraint"} and draft["kind"] == "integer":
            description = re.fullmatch(rf"{_NAME}(?:\s*(?:和|与|、|及)\s*{_NAME})*\s*分别(?:为|表示|代表).+", clause.source)
            allowed = [target for target in targets if target.startswith("约束 ")
                       or (clause.field == "unknown" and (target.startswith("目标 ") or description
                                                          or not local.get("variables")))]
        items.append(Check(id=i + 1, source=clause.source, field=clause.field, expected=expected, current=current,
                           status=status, allowed=allowed))
    key = canonical_digest({"source_digest": digest, "draft": draft})
    return local, list(dict.fromkeys(notes)), Review(key=key, items=items, targets=targets,
                                                    hint=_support_hint(question, draft, notes))


def _plan_evidence(source: str, draft: dict, tables: list[dict]):
    """Recognize only whole requests covered by the actual outputs of the selected tool."""
    text = _normalize(source)
    if draft["kind"] == "integer":
        if re.fullmatch(r"(?:请)?求(?:一个|一组)?最优解(?:和|及|与)(?:对应的?)?目标值", text):
            return "output", "一组最优整数解及目标值"
    if draft["kind"] == "regression":
        if re.fullmatch(r"(?:请)?(?:给出|报告|输出)截距(?:和|及|与)斜率", text):
            return "output", "截距和斜率"
        if re.fullmatch(r"(?:请)?(?:使用|用)全部观测(?:做|进行)带截距的?一元线性回归", text):
            return "fit", "全部观测 · 带截距直线"
        for table in tables:
            if (draft["filename"], draft["sheet"]) != (table["filename"], table["sheet"]):
                continue
            filename, sheet = re.escape(draft["filename"]), re.escape(draft["sheet"])
            location = rf"(?:\s*的工作表\s*{sheet})?" if sheet else ""
            if re.fullmatch(rf"附件\s*{filename}{location}\s*(?:含有|包含)\s*{table['count']}\s*对观测", text):
                return "table", " / ".join(filter(None, (draft["filename"], draft["sheet"], f"{table['count']} 对观测")))
    return None


def _uncovered_route_parts(question, local, covered):
    """Only a complete single request with the extracted endpoints and unit is implied by this tool."""
    start, end, unit = (re.escape(local[name]) for name in ("start", "end", "unit"))
    is_time = local["unit"] in {"秒", "分钟", "小时"}
    metric = "时间|耗时" if is_time else "距离|路程|里程"
    objective = rf"(?:总?(?:{metric}))?最短" + ("|最快" if is_time else "")
    request = re.compile(
        rf"(?:请)?(?:求|找出|寻找)?(?:从|由){start}(?:到|至|→){end}"
        rf"(?:的|请)?(?:求|找出|寻找)?(?:一条)?(?:{objective})的?(?:路径|路线|路)"
    )
    found_route = False
    for sentence in _sentences(question):
        if sentence in covered:
            continue
        for part in re.split(r"[，,]", sentence):
            value = re.sub(r"\s+", "", part)
            if not value or re.fullmatch(r"(?:在|给定)?有向(?:路网|图|网络)中?", value):
                continue
            if unit and re.fullmatch(rf"(?:{metric})?单位(?:为|是|用)?{unit}", value):
                continue
            if start and end and not found_route and request.fullmatch(value):
                found_route = True
                continue
            yield part.strip()


def compare_plan(question: str, tables: list[dict], digest: str, draft: dict | None = None, *, ai=False):
    """V3 links tool outputs and table counts. V2 decisions retain their original comparison rules."""
    local, notes, review = compare_sheet(question, tables, digest, draft, ai=ai)
    if local["kind"] == "route" and (draft or local)["kind"] not in {"formula", "numpy"}:
        covered = {item.source for item in review.items if item.field == "unknown"}
        for part in _uncovered_route_parts(question, local, covered):
            if part not in covered:
                review.items.append(Check(id=len(review.items) + 1, source=part, field="unknown",
                                          expected="", current="", status="pending"))
                covered.add(part)
    matched = set()
    for item in review.items:
        if item.field != "unknown" or item.status != "pending":
            continue
        evidence = _plan_evidence(item.source, draft or local, tables)
        if evidence:
            item.field, item.current = evidence
            item.expected = item.current
            item.status = "matched"
            item.allowed = []
            matched.add(_normalize(item.source))
    return local, [note for note in notes if _normalize(note) not in matched], review
