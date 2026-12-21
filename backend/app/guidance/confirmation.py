"""A human decision binds the original inputs, the suggestion and the exact accepted conditions."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.artifacts.input_catalog import InputCatalog, build_input_catalog
from app.guidance.model_sheet import (
    DRAFT, DraftModel, IntegerDraft, IntegerSheet, LineSheet, _normalize, review_draft, table_options,
)
from app.guidance.recovery import canonical_digest, file_snapshots
from app.guidance.formula_sheet import FormulaSheet
from app.guidance.science_sheet import ScienceSheet
from app.guidance.route_model import RouteSheet
from app.guidance.review_plan import Plan
from app.guidance.sheet_review import Resolution, Review, compare_plan, compare_sheet, validate_choices
from app.services.source_ingest import (
    PASTED_QUESTION_PATH, _read_text_like_file, guidance_question_text, pending_inputs, validate_question_text,
)

DECISION = "inputs/confirmed/decision.json"
CONDITIONS = "inputs/confirmed/conditions.txt"
CATALOG_COPY = "inputs/confirmed/original_catalog.json"


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal["1"] = "1"
    task_id: str = Field(min_length=1, max_length=120)
    source_files: dict[str, str]
    original_catalog_sha256: str
    proposal: DraftModel
    proposal_origin: Literal["local", "ai"]
    draft: DraftModel
    edited: bool

    @property
    def model_id(self):
        return "confirmed_" + canonical_digest(self)

    @property
    def note(self):
        source = "AI 建议" if self.proposal_origin == "ai" else "本地识别"
        action = "用户调整后确认" if self.edited else "用户直接确认"
        return (f"用户确认模型 · {source}，{action}。本地按确认条件计算与复核。"
                "原题和确认条件分别保留，结果只适用于确认条件，未证明两者等价。")


class ReviewedConfirmation(Confirmation):
    version: Literal["2"] = "2"
    compare = staticmethod(compare_sheet)
    question: str
    review: Review
    resolutions: list[Resolution]

    @property
    def note(self):
        # Counts and free-text decisions belong to the review, not the numerical results registry.
        notes = []
        if any(c.action == "exclude" for c in self.resolutions):
            notes.append("部分原文未纳入计算，不能据此回答完整原题。")
        if any(c.action == "link" for c in self.resolutions):
            notes.append("部分条件由用户人工关联。")
        if any(c.status == "adjusted" for c in self.review.items):
            notes.append("用户已调整原条件。")
        if notes:
            notes.append("逐条依据见工作区 inputs/confirmed/decision.json。")
        return super().note + "".join(notes)

    def check_review(self, root: Path, digest: str):
        local, _, current = self.compare(self.question, table_options(root), digest, self.draft.model_dump(),
                                         ai=self.proposal_origin == "ai")
        if self.review != current or (self.proposal_origin == "local" and self.proposal.model_dump() != local):
            raise ValueError("确认模型的原文核对记录不一致，请重新核对。")
        validate_choices(current, self.resolutions, complete=True)


class PlannedConfirmation(ReviewedConfirmation):
    version: Literal["3"] = "3"
    compare = staticmethod(compare_plan)
    plan: Plan

    def check_review(self, root: Path, digest: str):
        super().check_review(root, digest)
        self.plan.check_binding(digest, self.draft)


class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: Literal["deepseek/deepseek-flash"]
    revision: int = Field(ge=0)
    number: int = Field(ge=1, le=4)
    payload_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    budget_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    request_key: str = Field(pattern="^[a-f0-9]{64}$")


class ToolConfirmation(PlannedConfirmation):
    version: Literal["4"] = "4"
    tool_request: ToolRequest

    def check_review(self, root: Path, digest: str):
        super().check_review(root, digest)
        from app.guidance.calculation_tools import check_request
        check_request(self)


# Keep already published packages byte-identical, including their model IDs.
CONFIRMATION = TypeAdapter(Annotated[Confirmation | ReviewedConfirmation | PlannedConfirmation | ToolConfirmation,
                                    Field(discriminator="version")])


def _originals(root: Path):
    names = []
    for folder in ("inputs", "data"):
        for path in (root / folder).rglob("*"):
            if path.is_symlink():
                raise ValueError("请使用实际原件。")
            if path.is_file() and path.parent != root / "inputs/confirmed":
                name = path.relative_to(root).as_posix()
                if "#" in name:
                    raise ValueError("请将文件名中的井号移除后重新上传。")
                names.append(name)
    return file_snapshots(root, names)


def _snapshot(task: dict):
    if task.get("modeling_mode") != "guided" or task.get("offline_example") or task.get("task_type") != "guidance":
        raise ValueError("仅确认建模任务可编辑条件。")
    inputs = pending_inputs(task)
    if not inputs["ready"]:
        raise ValueError(inputs["input_error"] or "请先补全题面和附件。")
    root = Path(task["work_dir"])
    catalog = (root / "input_catalog.json").read_bytes()
    return {"task_id": task["task_id"], "source_files": _originals(root),
            "original_catalog_sha256": hashlib.sha256(catalog).hexdigest()}


def _review_digest(task: dict, snapshot: dict) -> str:
    # Cover the exact primary text and supplemental requirements shown to the user, including task metadata.
    return canonical_digest({**snapshot, "question": guidance_question_text(task)})


def source_digest(task: dict) -> str:
    return _review_digest(task, _snapshot(task))


def confirm_sheet(task: dict, draft: dict, expected_source: str, resolutions: list[Resolution] | None = None,
                  *, plan: Plan | None = None) -> dict:
    snapshot = _snapshot(task)
    if _review_digest(task, snapshot) != expected_source:
        raise ValueError("原件已改变，请刷新草稿后重新确认。")
    root = Path(task["work_dir"])
    proposal = task.get("model_suggestion") or {}
    ai = proposal.get("source_digest") == expected_source
    question = guidance_question_text(task)
    record_type = PlannedConfirmation if plan is not None else ReviewedConfirmation
    local, _, review = record_type.compare(question, table_options(root), expected_source, draft, ai=ai)
    if review.hint and not (draft.get("objective") or draft.get("filename")):
        raise ValueError(review.hint)
    review_draft(root, draft)
    validate_choices(review, resolutions or [], complete=True)
    suggested = proposal["draft"] if ai else local
    fields = dict(
        **snapshot, proposal=DRAFT.validate_python(suggested), proposal_origin="ai" if ai else "local",
        draft=DRAFT.validate_python(draft), edited=draft != suggested,
        question=question, review=review, resolutions=resolutions or [],
    )
    if plan is not None:
        plan.check_binding(expected_source, fields["draft"])
        return PlannedConfirmation(**fields, plan=plan).model_dump(mode="json")
    return ReviewedConfirmation(**fields).model_dump(mode="json")


def pending_confirmation(task: dict) -> Confirmation:
    if not task.get("model_confirmation"):
        raise ValueError("请先核对并确认模型。")
    record = CONFIRMATION.validate_python(task["model_confirmation"])
    if not isinstance(record, ReviewedConfirmation):
        raise ValueError("未核对原始条件。")
    if isinstance(record, ToolConfirmation) and task.get("sheet_version") != record.tool_request.revision + 1:
        raise ValueError("工具授权已过期，请重新确认。")
    if task.get("model_plan") or isinstance(record, PlannedConfirmation):
        if not isinstance(record, PlannedConfirmation) or record.plan.model_dump() != task.get("model_plan"):
            raise ValueError("审核方案已失效。")
    snapshot = _snapshot(task)
    saved = task.get("model_draft")
    digest = _review_digest(task, snapshot)
    if (any(getattr(record, k) != v for k, v in snapshot.items()) or record.edited != (record.draft != record.proposal)
            or record.question != guidance_question_text(task)
            or (saved is not None and saved != {"source_digest": digest, "draft": record.draft.model_dump(),
                                                 "resolutions": [c.model_dump() for c in record.resolutions]})):
        raise ValueError("模型确认已失效，请重新核对原件及条件。")
    record.check_review(Path(task["work_dir"]), digest)
    return record


def conditions(record: Confirmation, sheet: IntegerSheet | LineSheet | RouteSheet | FormulaSheet | ScienceSheet) -> str:
    if isinstance(sheet, (RouteSheet, FormulaSheet, ScienceSheet)):
        return sheet.conditions
    draft = record.draft
    if isinstance(draft, IntegerDraft):
        direction = "最大化" if draft.sense == "maximize" else "最小化"
        lines = ["变量 " + "、".join(draft.variables) + " 均为非负整数。",
                 f"{direction} {_normalize(draft.objective)}。",
                 *[_normalize(item) for item in draft.constraints],
                 "求一组最优解和对应目标值。"]
    else:
        table = f"工作表 “{sheet.sheet}”。" if sheet.sheet else ""
        lines = [
            f"附件 “{sheet.filename}”。{table}第一行为列名。使用全部 {sheet.count} 对观测。",
            f"“{sheet.x}” 是自变量，“{sheet.y}” 是响应变量。",
            "采用普通最小二乘拟合带截距的直线。报告截距和斜率。结果只描述这组观测。",
        ]
    return "\n".join(lines) + "\n"


def prepare_confirmed_task(task: dict):
    """Once execution starts, catalog the confirmed text. Preserve the original catalog and every input."""
    root = Path(task["work_dir"])
    record = pending_confirmation(task)
    sheet = review_draft(root, record.draft.model_dump())
    text = conditions(record, sheet)
    (root / DECISION).parent.mkdir(exist_ok=False)
    (root / CATALOG_COPY).write_bytes((root / "input_catalog.json").read_bytes())
    (root / DECISION).write_bytes(record.model_dump_json(indent=2).encode())
    (root / CONDITIONS).write_bytes(text.encode())
    if isinstance(sheet, ScienceSheet):
        sheet.preserve_program(root)
    build_input_catalog(root / CONDITIONS, work_dir=root, extracted_text=text)
    return {**task, "question": text, "source_question": text, "source_question_text": text,
            "source_question_file": str(root / CONDITIONS), "pasted_question_sha256": ""}


def load_confirmation(root: Path) -> tuple[Confirmation, IntegerSheet | LineSheet | RouteSheet | FormulaSheet | ScienceSheet]:
    record = CONFIRMATION.validate_json((root / DECISION).read_bytes())
    raw = (root / CATALOG_COPY).read_bytes()
    original = InputCatalog.model_validate_json(raw)
    if (hashlib.sha256(raw).hexdigest() != record.original_catalog_sha256
            or record.edited != (record.draft != record.proposal)
            or record.source_files != _originals(root)
            or record.source_files.get(original.source_file) != original.source_sha256):
        raise ValueError("确认记录与原始题面或附件不一致。")
    sheet = review_draft(root, record.draft.model_dump())
    if isinstance(sheet, ScienceSheet):
        sheet.check_program(root)
    text = conditions(record, sheet)
    current = InputCatalog.model_validate_json((root / "input_catalog.json").read_bytes())
    if (current.source_file != CONDITIONS or current.source_sha256 != hashlib.sha256(text.encode()).hexdigest()
            or (root / CONDITIONS).read_bytes() != text.encode()
            or [b.text for b in current.blocks] != text.splitlines()):
        raise ValueError("确认模型与计算所用的条件不一致。")
    if isinstance(record, ReviewedConfirmation):
        primary = validate_question_text(_read_text_like_file(str(root / original.source_file)))
        source = dict(work_dir=str(root), source_question=primary,
                      pasted_question_sha256=record.source_files.get(PASTED_QUESTION_PATH.as_posix()))
        original_text = guidance_question_text(source)
        if record.question != original_text and not record.question.startswith(
                original_text + "\n\n用户补充要求（题面事实以来源目录中的原件为准）：\n"):
            raise ValueError("确认模型核对的原文与原件不一致。")
        digest = canonical_digest(dict(task_id=record.task_id, source_files=record.source_files,
                                       original_catalog_sha256=record.original_catalog_sha256, question=record.question))
        record.check_review(root, digest)
    return record, sheet
