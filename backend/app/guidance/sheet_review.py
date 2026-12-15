"""Compare source statements with the editable model, without solving or guessing their meaning."""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.guidance.model_sheet import SourceClause, _normalize, suggest_draft
from app.guidance.model_validation.source_linear import _BOUND, _NAME
from app.guidance.recovery import canonical_digest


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
            if not choice.reason.strip():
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


def compare_sheet(question: str, tables: list[dict], digest: str, draft: dict | None = None, *, ai=False):
    notes, clauses = [], []
    local = suggest_draft(question, tables, notes=notes, clauses=clauses)
    draft = draft or local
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
    return local, list(dict.fromkeys(notes)), Review(key=key, items=items, targets=targets)
