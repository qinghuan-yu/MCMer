"""A human decision binds the original inputs, the suggestion and the exact accepted conditions."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.artifacts.input_catalog import InputCatalog, build_input_catalog
from app.guidance.model_sheet import (
    DRAFT, DraftModel, IntegerDraft, IntegerSheet, LineSheet, _normalize, review_draft, suggest_draft, table_options,
)
from app.guidance.recovery import canonical_digest, file_snapshots
from app.services.source_ingest import guidance_question_text, pending_inputs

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


def local_draft(task, tables, *, notes=None):
    return suggest_draft(guidance_question_text(task), tables, notes=notes)


def confirm_sheet(task: dict, draft: dict, expected_source: str) -> dict:
    snapshot = _snapshot(task)
    if _review_digest(task, snapshot) != expected_source:
        raise ValueError("原件已改变，请刷新草稿后重新确认。")
    root = Path(task["work_dir"])
    review_draft(root, draft)
    proposal = task.get("model_suggestion") or {}
    ai = proposal.get("source_digest") == expected_source
    suggested = proposal["draft"] if ai else local_draft(task, table_options(root))
    record = Confirmation(
        **snapshot, proposal=DRAFT.validate_python(suggested), proposal_origin="ai" if ai else "local",
        draft=DRAFT.validate_python(draft), edited=draft != suggested,
    )
    return record.model_dump(mode="json")


def pending_confirmation(task: dict) -> Confirmation:
    if not task.get("model_confirmation"):
        raise ValueError("请先核对并确认模型。")
    record = Confirmation.model_validate(task["model_confirmation"])
    snapshot = _snapshot(task)
    saved = task.get("model_draft")
    if (any(getattr(record, k) != v for k, v in snapshot.items()) or record.edited != (record.draft != record.proposal)
            or (saved is not None and saved != {"source_digest": _review_digest(task, snapshot),
                                                 "draft": record.draft.model_dump()})):
        raise ValueError("模型确认已失效，请重新核对原件及条件。")
    return record


def conditions(record: Confirmation, sheet: IntegerSheet | LineSheet) -> str:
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
    build_input_catalog(root / CONDITIONS, work_dir=root, extracted_text=text)
    return {**task, "question": text, "source_question": text, "source_question_text": text,
            "source_question_file": str(root / CONDITIONS), "pasted_question_sha256": ""}


def load_confirmation(root: Path) -> tuple[Confirmation, IntegerSheet | LineSheet]:
    record = Confirmation.model_validate_json((root / DECISION).read_bytes())
    raw = (root / CATALOG_COPY).read_bytes()
    original = InputCatalog.model_validate_json(raw)
    if (hashlib.sha256(raw).hexdigest() != record.original_catalog_sha256
            or record.edited != (record.draft != record.proposal)
            or record.source_files != _originals(root)
            or record.source_files.get(original.source_file) != original.source_sha256):
        raise ValueError("确认记录与原始题面或附件不一致。")
    sheet = review_draft(root, record.draft.model_dump())
    text = conditions(record, sheet)
    current = InputCatalog.model_validate_json((root / "input_catalog.json").read_bytes())
    if (current.source_file != CONDITIONS or current.source_sha256 != hashlib.sha256(text.encode()).hexdigest()
            or (root / CONDITIONS).read_bytes() != text.encode()
            or [b.text for b in current.blocks] != text.splitlines()):
        raise ValueError("确认模型与计算所用的条件不一致。")
    return record, sheet
