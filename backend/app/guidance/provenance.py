"""Display evidence origin without changing the source contract or claiming a fresh model run."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path


class SourceConfirmationRequired(ValueError):
    """题面条件无法独立核对，必须由用户澄清后重新建模。"""

    def __init__(self, message: str):
        super().__init__("题面待确认（source）：" + message)


_TABLE_ROLES = {
    "自变量", "因变量", "响应变量", "predictor", "response", "independent variable", "dependent variable",
    "explanatory variable", "response variable", "outcome",
}


def _table_conditions(rows):
    """Keep cells on the same row together, including relations split over several cells."""
    header = [cell.strip() for cell in rows[0]] if rows else []
    roles = {i: key for i, key in enumerate(header) if key.casefold() in _TABLE_ROLES}
    column_roles = len(roles) >= 2 and len(rows) >= 2
    for i, row in enumerate(rows):
        cells = [cell.strip() for cell in row if cell.strip()]
        if not cells:
            continue
        if column_roles and i:
            for index, role in roles.items():
                if index < len(row) and row[index].strip():
                    yield f"{role}: {row[index].strip()}"
        if len(cells) == 2 and cells[0].casefold() in _TABLE_ROLES and not (column_roles and not i):
            yield f"{cells[0]}: {cells[1]}"
        elif len(cells) >= 2 and cells[0] in {"目标", "约束"}:
            yield cells[0] + ": " + " ".join(cells[1:])
        else:
            yield " ".join(cells)


def question_for_validation(root: Path) -> str:
    """核对目录原文和额外提交的要求，补充文字不改变原件的事实身份。"""
    from app.guidance.recovery import workspace_file
    from app.services.source_ingest import PASTED_QUESTION_PATH

    catalog = json.loads((root / "input_catalog.json").read_bytes())
    lines = []
    for block in catalog["blocks"]:
        if block.get("kind") == "table":
            lines.extend(_table_conditions(block["rows"]))
        elif block.get("text"):
            lines.append(block["text"])
    ref = PASTED_QUESTION_PATH.as_posix()
    # For an explicitly accepted sheet, the effective source is the signed-off text.
    # Original prose remains in the download and is checked against the decision receipt.
    from app.guidance.confirmation import CONDITIONS
    if catalog.get("source_file") == CONDITIONS:
        return "\n".join(lines)
    if catalog.get("source_file") != ref:
        pasted = workspace_file(root, ref)
        if pasted.is_file():
            lines.append(pasted.read_text(encoding="utf-8"))
    return "\n".join(lines)


def _note(name: str) -> dict:
    if name in ("integer", "regression", "missing"):
        return {
            "offline_example": name, "example_mode": "scripted",
            "example_note": "离线示例。脚本提供建模动作和模拟审核，求解与数值复核由工作台执行。本次无外部模型调用。",
        }
    from app.guidance.public_examples import PublicCase
    return PublicCase.load(name).note


def record_example(task: dict):
    path = Path(task["work_dir"]) / "offline_example.json"
    expected = _note(task["offline_example"])
    if path.exists():
        if read_example(path.parent) != expected:
            raise ValueError("工作区与示例类型不符。")
        return
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(expected, stream, ensure_ascii=False, indent=2)


def read_example(root: Path) -> dict:
    path = root / "offline_example.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("offline_example"), str) or data != _note(data["offline_example"]):
        raise ValueError("离线示例类型或声明无效。")
    return data


@dataclass(frozen=True)
class ReportOrigin:
    example_note: str
    interpreted: dict[str, str]

    @classmethod
    def load(cls, root: Path) -> ReportOrigin:
        note = read_example(root).get("example_note", "")
        from app.guidance.confirmation import DECISION, Confirmation
        if (root / DECISION).is_file():
            note = Confirmation.model_validate_json((root / DECISION).read_bytes()).note
        path = root / "source_preflight.json"
        if not path.is_file():
            return cls(note, {})
        from app.guidance.source_resolution import SourcePreflightRecord
        try:
            record = SourcePreflightRecord.model_validate_json(path.read_bytes())
        except (OSError, ValueError):
            # Missing or invalid preflight evidence is separately disqualifying for publication.
            return cls(note, {})
        accepted = {c.uncertainty_id for c in record.adjudication.checks
                    if c.status == "supported"} if record.adjudication else set()
        return cls(note, {
            d.replacement_fact.fact_id: d.uncertainty_id
            for d in (record.interpretation.decisions if record.interpretation else [])
            if d.replacement_fact is not None and d.uncertainty_id in accepted
        })
