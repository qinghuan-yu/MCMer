"""User-editable mathematics. No model client, execution or inferred permission to calculate."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from fractions import Fraction
from itertools import islice
from pathlib import Path
import re
from typing import Annotated, Literal
import unicodedata
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.guidance.model_validation.integer_proof import EmptyBox, EnumerationLimit, integer_domain_size
from app.guidance.model_validation.regression import MAX_OBSERVATIONS, MAX_SOURCE_COLUMNS, check_line_scope, original_line_pairs
from app.guidance.provenance import SourceConfirmationRequired
from app.guidance.model_validation.source_linear import (
    _BOUND, _DOMAIN, _LOWER, _NAME, _OBJECTIVE, _RESTRICTION, _SEPARATOR, _UPPER, _linear,
)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class IntegerDraft(Draft):
    kind: Literal["integer"]
    variables: list[Annotated[str, Field(max_length=40)]] = Field(max_length=30)
    sense: Literal["maximize", "minimize", ""]
    objective: str = Field(max_length=600)
    constraints: list[Annotated[str, Field(max_length=600)]] = Field(max_length=50)


class LineDraft(Draft):
    kind: Literal["regression"]
    filename: str = Field(max_length=255)
    sheet: str = Field(max_length=64)
    x: str = Field(max_length=100)
    y: str = Field(max_length=100)


DraftModel = Annotated[IntegerDraft | LineDraft, Field(discriminator="kind")]
DRAFT = TypeAdapter(DraftModel)


@dataclass(frozen=True)
class IntegerSheet:
    variables: list[str]
    sense: str
    objective: list[float]
    rows: list[tuple[list[float], str, float]]

    def matrix(self) -> dict:
        return {
            "objective_sense": self.sense, "objective": self.objective,
            "variable_labels": self.variables, "integrality": [1] * len(self.variables),
            "lower_bounds": [0] * len(self.variables), "upper_bounds": [None] * len(self.variables),
            "matrix": [a for a, _, _ in self.rows],
            "constraint_lower": [rhs if op != "<=" else None for _, op, rhs in self.rows],
            "constraint_upper": [rhs if op != ">=" else None for _, op, rhs in self.rows],
        }


@dataclass(frozen=True)
class LineSheet:
    filename: str
    sheet: str
    x: str
    y: str
    count: int

    @property
    def source(self):
        return "data/" + self.filename


def _normalize(text: str):
    return unicodedata.normalize("NFKC", text).translate(str.maketrans({
        "≤": "<=", "≥": ">=", "−": "-", "×": "*", "·": "*",
    })).strip()


def _exact(value: Fraction) -> float:
    if abs(value) > 10**12 or Fraction(str(float(value))) != value:
        raise ValueError("系数过大或精度超过求解器可表示的范围，请先调整单位。")
    return float(value)


def _terms(text: str, variables: list[str], name: str):
    if "\n" not in text and "\r" not in text:
        values = _linear(_normalize(text), variables)
        if values:
            return [_exact(x) for x in values]
    raise ValueError(f"{name}请填写已声明变量的线性组合，例如 2x + 3y。")


def _integer(draft: IntegerDraft) -> IntegerSheet:
    variables = draft.variables
    if not variables or len(set(variables)) != len(variables) or any(
        not re.fullmatch(_NAME, v) or v.lower() in {"and", "or", "max", "min"} for v in variables
    ):
        raise ValueError("请填写不重复的变量名，使用字母、下划线和数字，不能以数字开头。")
    if not draft.sense:
        raise ValueError("请选择最大化或最小化。")
    objective = _terms(draft.objective, variables, "目标函数")
    if not draft.constraints:
        raise ValueError("请至少添加一条约束。")
    rows = []
    for index, expression in enumerate(draft.constraints, 1):
        match = _BOUND.fullmatch(_normalize(expression))
        if not match or "\n" in expression or "\r" in expression:
            raise ValueError(f"约束 {index} 需要一个 ≤、≥ 或 = 和数值右端，例如 x + 2y ≤ 8。")
        left, op, rhs = match.groups()
        rows.append((_terms(left, variables, f"约束 {index} 左侧"), op, _exact(Fraction(rhs))))
    model = IntegerSheet(variables, draft.sense, objective, rows)
    try:
        integer_domain_size(model.matrix())
    except EnumerationLimit as exc:
        raise ValueError("无法确定有限范围或候选量过大。请补充题目允许的变量界，候选点不超过 10 万。") from exc
    except EmptyBox as exc:
        raise ValueError("给定约束与非负整数范围矛盾，请核对方向和数值。") from exc
    return model


def _preview(path: Path, sheet: str, rows):
    names = next(rows, ())
    if not 2 <= len(names) <= MAX_SOURCE_COLUMNS:
        return
    columns = [name for name in names if isinstance(name, str) and name.strip() == name and name
               and len(name) <= 100 and names.count(name) == 1]
    if len(columns) < 2:
        return
    positions = [names.index(name) for name in columns]
    preview, count = [], 0
    for i, row in enumerate(islice(rows, MAX_OBSERVATIONS + 1), 1):
        if any(cell not in (None, "") for cell in row):
            count = i
        if i <= 4:
            preview.append([str(row[j])[:80] if j < len(row) and row[j] is not None else "" for j in positions])
    if 2 <= count <= MAX_OBSERVATIONS:
        yield {"filename": path.name, "sheet": sheet, "columns": columns, "count": count, "preview": preview[:count]}


def table_options(root: Path) -> list[dict]:
    """Preview headers and a few original cells. Never auto-fill missing observations."""
    tables = []
    for path in sorted((root / "data").glob("*")):
        if not path.is_file() or path.is_symlink() or "#" in path.name:
            continue
        try:
            if path.suffix.lower() == ".csv":
                with path.open(encoding="utf-8-sig", newline="") as source:
                    tables.extend(_preview(path, "", csv.reader(source, strict=True)))
            if path.suffix.lower() == ".xlsx":
                with ZipFile(path) as archive:
                    if sum(item.file_size for item in archive.infolist()) > 64_000_000:
                        continue
                book = load_workbook(path, read_only=True, data_only=False)
                try:
                    for page in book.worksheets:
                        if (page.max_row and page.max_column and page.max_row <= MAX_OBSERVATIONS + 2
                                and page.max_column <= MAX_SOURCE_COLUMNS):
                            tables.extend(_preview(path, page.title, page.iter_rows(values_only=True)))
                finally:
                    book.close()
        except (ValueError, OSError, InvalidFileException, BadZipFile, KeyError, csv.Error, SyntaxError, RuntimeError):
            # Both the stdlib and lxml expose malformed XML as a SyntaxError. Encrypted archives cannot be read.
            continue
    return tables


def review_draft(root: Path, raw: dict) -> IntegerSheet | LineSheet:
    draft = DRAFT.validate_python(raw)
    if isinstance(draft, IntegerDraft):
        return _integer(draft)
    table = next((t for t in table_options(root)
                  if (draft.filename, draft.sheet) == (t["filename"], t["sheet"])), None)
    if not table:
        raise ValueError("请从已上传的 CSV 或 XLSX 中选择可读取的表，第一行为列名，包含 2 至 1,000 对观测。")
    if draft.x == draft.y or not {draft.x, draft.y} <= set(table["columns"]):
        raise ValueError("请选择两个不同的原始列，列名不能重复。")
    if any(re.search(r'[\r\n"“”|\x60]', v) for v in (draft.filename, draft.sheet, draft.x, draft.y)):
        raise ValueError("文件、工作表和列名不能含换行、引号、反引号或竖线。")
    try:
        pairs = original_line_pairs(root, "data/" + draft.filename, {"sheet": draft.sheet or 0}, draft.x, draft.y, "")
    except (ValueError, ArithmeticError) as exc:
        raise ValueError("请核对两列的每一行，不能有空值、公式、非数值或缺列。") from exc
    if len({x for x, _ in pairs}) < 2:
        raise ValueError("自变量全都相同，无法确定唯一的斜率。")
    return LineSheet(draft.filename, draft.sheet, draft.x, draft.y, len(pairs))


def _single(values):
    return values[0] if len(values) == 1 else ""


def _line_hint(question: str, tables: list[dict]) -> dict:
    matches = [t for t in tables if t["filename"] in question] or tables
    matches = [t for t in matches if t["sheet"] and t["sheet"] in question] or matches
    table = _single(matches) or {}

    def role(word):
        return _single([name for name in table.get("columns", []) if re.search(
            rf"(?<![A-Za-z0-9_]){re.escape(name)}\s*(?:是|为|作为|\s+is(?: the)?)\s*(?:{word})"
            rf"|(?:{word})\s*(?:是|为|[:：=]|is)\s*{re.escape(name)}(?![A-Za-z0-9_])", question, re.I)])

    return {"kind": "regression", "filename": table.get("filename", ""), "sheet": table.get("sheet", ""),
            "x": role("自变量|predictor|independent variable"),
            "y": role(r"因变量|响应变量|response|(?<!in)dependent variable")}


def suggest_draft(question: str, tables: list[dict], *, notes: list[str] | None = None) -> dict:
    """Extract complete explicit expressions only. A suggestion is never a confirmed interpretation."""
    text = _normalize(question)
    if notes is None:
        notes = []
    if re.search(r"拟合|回归|最小二乘|\b(?:regression|least squares|fit)\b", question, re.I) or (
            tables and not re.search("最大化|最小化|maximize|minimize", text, re.I)):
        try:
            check_line_scope(question)
        except SourceConfirmationRequired as exc:
            notes.append(str(exc))
        return _line_hint(question, tables)
    variables, objectives, constraints = [], [], []
    for match in _DOMAIN.finditer(text):
        variables.extend(re.split(rf"\s*{_SEPARATOR}\s*", match["names"], flags=re.I))
    variables = list(dict.fromkeys(variables))
    for clause in re.split(r"[。;,\n]|\.(?!\d)|和|且|以及|\band\b", text, flags=re.I):
        clause = _LOWER.sub(">=", _UPPER.sub("<=", clause.strip()))
        if match := _OBJECTIVE.fullmatch(clause):
            verb, expression, other, degree = match.groups()
            sense = "maximize" if (verb or degree).lower() in {"最大化", "maximize", "max", "大"} else "minimize"
            objectives.append((sense, (expression or other).strip()))
        elif match := _BOUND.fullmatch(clause):
            expression, sign, rhs = match.groups()
            constraints.append((expression.strip(), sign, rhs))
        elif _RESTRICTION.search(_DOMAIN.sub("", clause)):
            notes.append(clause)
    sense, goal = _single(objectives) or ("", "")
    if not variables and goal:
        variables = list(dict.fromkeys(re.findall(_NAME, goal)))
    # Check the full proposal before parsing numbers. Never trim a list of constraints to fit the editor.
    try:
        draft = IntegerDraft(kind="integer", variables=variables, sense=sense, objective=goal,
                             constraints=[f"{left} {sign} {rhs}" for left, sign, rhs in constraints])
    except ValueError:
        notes.append("题面超出编辑容量，未截取部分条件。最多 30 个变量、50 条约束，每个式子最多 600 字。")
        return {"kind": "integer", "variables": [], "sense": "", "objective": "", "constraints": []}
    if not goal or not _linear(goal, variables):
        if objectives:
            notes.append("请核对目标函数，当前只支持一个线性目标。")
        draft.sense, draft.objective = "", ""
    proposed, draft.constraints = draft.constraints, []
    for row, (left, _, _) in zip(proposed, constraints, strict=True):
        if _linear(left, variables):
            draft.constraints.append(row)
        else:
            notes.append(row)
    return draft.model_dump()
