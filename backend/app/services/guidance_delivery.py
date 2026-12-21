"""User-visible summaries from published fields, and source-only task revisions."""
from __future__ import annotations

from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import shutil
from zipfile import ZipFile

from openpyxl import load_workbook

from app.artifacts.workspace_archive import validate_publication
from app.guidance.guidance_rendering.sections import integer_proof_description
from app.guidance.model_validation.integer_proof import enumerate_optimum, integer_constraint_rows
from app.guidance.model_validation.regression import requested_decimal_places
from app.guidance.output_references import split_output_reference, supporting_output_ref
from app.guidance.provenance import question_for_validation
from app.services.source_ingest import (
    PASTED_QUESTION_PATH, guidance_question_text, ingest_pasted_question, ingest_question_source,
)


def preview_example(data: bytes) -> dict:
    if len(data) > 2_000_000:
        raise ValueError("示例表格过大")
    with ZipFile(BytesIO(data)) as archive:
        if sum(item.file_size for item in archive.infolist()) > 8_000_000:
            raise ValueError("示例表格解压后过大")
    book = load_workbook(BytesIO(data), read_only=True, data_only=False)
    try:
        sheet = book["observations"]
        sheet.reset_dimensions()
        rows = list(sheet.iter_rows(max_row=13, max_col=2, values_only=True))
        if not rows or rows[0] != ("x1", "y1") or len(rows) < 12:
            raise ValueError("示例工作表需包含 x1、y1 两列以及 11 对观测")
        if len(rows) > 12 and any(v is not None for v in rows[12]):
            raise ValueError("示例工作表应为 11 对观测")
        if not all(type(x) in (int, float) and math.isfinite(x) for row in rows[1:12] for x in row):
            raise ValueError("示例工作表必须提供全部数值")
        return {"sheet": "observations", "columns": ["x1", "y1"], "row_count": 11, "rows": rows[1:6]}
    finally:
        book.close()


def remodel(manager, parent: dict, replacement: str, *, expected_uploads: list[dict] | None = None,
            feedback: str = "") -> dict:
    """Copy inputs, never prior model/solver state. Each child has its own source catalog."""
    old = Path(parent["work_dir"]).resolve()
    original = parent.get("source_question_file")
    if original:
        original = Path(original).resolve()
        if not original.is_relative_to(old / "inputs") or not original.is_file():
            raise ValueError("原始题面已缺失或位置不正确，请重新提交原件。")
    question = replacement or parent.get("question", "")
    source = replacement or parent.get("source_question", "") or question
    if not source.strip() and not original:
        raise ValueError("缺少原始题面")
    tid = manager.create_task(
        question=question, source_question=source, task_type="guidance",
        workflow_mode=parent.get("workflow_mode", "standard"), parent_task_id=parent["task_id"],
        revision_number=int(parent.get("revision_number", 0)) + 1,
        expected_uploads=expected_uploads, offline_example=parent.get("offline_example", ""),
        **({"modeling_mode": "guided"} if parent.get("modeling_mode") == "guided" else {}),
        **({"review_requests": parent["review_requests"]} if parent.get("review_requests") else {}),
    )
    task = manager.get_task(tid)
    new = Path(task["work_dir"])
    if replacement or not original or original == old / PASTED_QUESTION_PATH:
        updates = ingest_pasted_question(task)
    else:
        pasted = old / PASTED_QUESTION_PATH
        updates = {}
        if parent.get("pasted_question_sha256") and pasted.is_file():
            dest = new / PASTED_QUESTION_PATH
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pasted, dest)
            updates["pasted_question_sha256"] = parent["pasted_question_sha256"]
        target = new / "inputs/question" / original.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, target)
        updates.update(ingest_question_source(str(target), task))
    for item in (old / "data").glob("*"):
        if item.is_file() and not item.is_symlink() and item.resolve().is_relative_to(old / "data"):
            shutil.copyfile(item, new / "data" / item.name)
    if parent.get("model_confirmation") and not replacement and not expected_uploads:
        updates["previous_draft"] = parent["model_confirmation"]["draft"]
    if feedback:
        updates.update(return_feedback=feedback, model_budget=parent["model_budget"],
                       model_calls=parent.get("model_calls", []))
    return manager.update_task_fields(tid, **updates)


def _number(value: float) -> str:
    """Avoid rounding a verified integer to six significant digits in the answer card."""
    return str(int(value)) if value == int(value) else str(value)


def _display_line(coeff: dict, fit: dict, places: int) -> str:
    """Keep compact decimal labels only when the coefficients and all observed fits still agree."""
    intercept, slope = coeff["intercept"], coeff["slope"]
    a, b = f"{intercept:.{places}f}", f"{slope:.{places}f}"
    accurate = all(abs(float(text) - raw) <= 1e-8 * abs(raw) for text, raw in ((a, intercept), (b, slope)))
    if accurate and "x" in fit and "predicted" in fit:
        offset, rate = Fraction(a), Fraction(b)
        for x, prediction in zip(fit["x"], fit["predicted"], strict=True):
            target = Fraction(str(prediction))
            if abs(offset + rate * Fraction(str(x)) - target) * 10**8 > max(1, abs(target)):
                accurate = False
                break
    if not accurate:
        a, b = str(intercept), str(slope)
    sign = "−" if slope < 0 else "+"
    return f"ŷ = {a} {sign} {b.lstrip('-')} × x"


def _proof_description(value: dict) -> str:
    model = value["compiled_model"]
    try:
        proof = enumerate_optimum(model, candidate=value["x"])
    except ValueError:
        cert = value["bound_certificate"]
        return f"求解器记录的原始界 {cert['primal_bound']}，对偶界 {cert['dual_bound']}"
    return integer_proof_description(proof, model["variable_labels"])


def _constraint_lines(value: dict):
    model = value["compiled_model"]
    if all(v == 1 for v in model["integrality"]):
        for row in integer_constraint_rows(model, value["x"]):
            text = f"{row['label']} 取值 {row['activity']}"
            low, high = row["lower"], row["upper"]
            if low is None and high is None:
                text += "，无上下界"
            elif low == high:
                text += f"，等式右端 {low}，差值 0"
            else:
                if low is not None:
                    text += f"，下界 {low}，下界余量 {row['lower_slack']}"
                if high is not None:
                    text += f"，上界 {high}，上界余量 {row['upper_slack']}"
            yield text
        return
    for name, activity, low, high in zip(
        model["constraint_labels"], value["feasibility_certificate"]["constraint_activity"],
        model["constraint_lower"], model["constraint_upper"], strict=True,
    ):
        margins = [bound for bound in (activity-low if low is not None else None,
                                       high-activity if high is not None else None) if bound is not None]
        if margins:
            yield f"{name} 余量 {_number(min(margins))}"


def _answer_lines(value: dict, *, places: int = 10):
    if value.get("kind") == "cuboid_cut_sequence":
        from app.guidance.guidance_rendering.cuboid import cutting_fields
        for label, description in cutting_fields(value, compact=True):
            yield f"{label}，{description}"
        return
    if "compiled_model" in value and "decision_values" in value:
        decisions = "，".join(f"{name} = {_number(x)}" for name, x in value["decision_values"].items())
        yield f"{decisions}，目标值 = {_number(value['objective_value'])}"
        yield from _constraint_lines(value)
        yield _proof_description(value)
    coeff = value.get("named_coefficients", value)
    if isinstance(coeff, dict) and set(coeff) == {"intercept", "slope"}:
        yield _display_line(coeff, value, places)
        if "observed" in value:
            yield f"描述性拟合，使用 {len(value['observed'])} 对观测。"


def _published_lines(registry: dict, *, places: int = 10):
    """Render a complete line only if both coefficients were released together."""
    entries = registry.get("verified_results", [])
    whole = {f"result_registry.json#{row['id']}" for row in entries if not row.get("support_ref")}
    supports = {
        supporting_output_ref(sid, name): (name, item["value"])
        for sid, group in registry.get("supporting_outputs", {}).items() for name, item in group.items()
    }
    projected = {}
    for entry in entries:
        sid, value = entry["subproblem_id"], entry["value"]
        ref = entry.get("support_ref")
        if ref in whole:
            continue
        if ref in supports:
            projected.setdefault((sid, ref), []).append(entry)
            continue
        if isinstance(value, dict):
            for line in _answer_lines(value, places=places):
                yield f"{sid} · {line}"
        elif type(value) in (int, float):
            yield f"{sid} · {entry['id']} = {_number(value)}"
    for (sid, ref), fields in projected.items():
        output, source = supports[ref]
        values = {split_output_reference(field["value_ref"], [output])[1]: field["value"] for field in fields}
        if isinstance(source, dict) and "named_coefficients" in source and (
            "named_coefficients" in values
            or {"named_coefficients.intercept", "named_coefficients.slope"} <= values.keys()
        ):
            for line in _answer_lines(source, places=places):
                yield f"{sid} · {line}"
            for key in ("named_coefficients", "named_coefficients.intercept", "named_coefficients.slope"):
                values.pop(key, None)
        for name, value in values.items():
            if type(value) in (int, float):
                yield f"{sid} · {name.rsplit('.', 1)[-1]} = {_number(value)}"
            elif name == "decision_values" and isinstance(value, dict):
                for label, number in value.items():
                    yield f"{sid} · {label} = {_number(number)}"
                yield f"{sid} · {_proof_description(source)}"


def _calculation_provenance(root, record, audit):
    """Show actual nodes and the recorded environment, never the server's current versions."""
    digests = audit["published_files_sha256"]

    def published(name):
        data = (root / name).read_bytes()
        if sha256(data).hexdigest() != digests[name]:
            raise ValueError("计算记录与发布时不符。")
        return json.loads(data)

    execution = published("execution_manifest.json")
    graph = published("execution_plan.json")["graph"]
    operators = {n["node_id"]: (n["operator_id"], n["operator_version"]) for n in graph["nodes"]}
    return {
        "sources": record.source_files,
        "runtime": published("workspace_runtime.json") if "workspace_runtime.json" in digests else {},
        "nodes": [[name, *operators[name]] for name in execution["executed_node_ids"]],
        "manifest_sha256": digests["execution_manifest.json"],
    }


def delivery_summary(task: dict) -> dict:
    root = Path(task["work_dir"])
    result = {
        "offline_example": task.get("offline_example", ""),
        "parent_task_id": task.get("parent_task_id", ""),
        "question": task.get("source_question_text") or task.get("question", ""),
        "answers": [], "missing": [],
    }
    if task.get("offline_example"):
        from app.guidance.public_examples import RECEIPTS, PublicCase
        if task["offline_example"] in RECEIPTS:
            result.update(PublicCase.load(task["offline_example"]).note)
    if task["status"] not in {"completed", "partial", "blocked"}:
        return result
    validate_publication(root, task_id=task["task_id"], task_status=task["status"])
    if task.get("pasted_question_sha256"):
        result["question"] = guidance_question_text(task)
    if task.get("modeling_mode") == "guided":
        from app.guidance.confirmation import PlannedConfirmation, ReviewedConfirmation, ToolConfirmation, load_confirmation
        record, sheet = load_confirmation(root)
        if record.task_id != task["task_id"] or record.model_dump() != task.get("model_confirmation"):
            raise ValueError("确认条件与当前任务不一致。")
        result["confirmation"] = {
            "draft": record.draft.model_dump(), "suggestion": record.proposal.model_dump(),
            "origin": record.proposal_origin, "edited": record.edited, "note": record.note,
        }
        if isinstance(record, PlannedConfirmation):
            result["plan"] = record.plan.model_dump()
            if result["plan"] != task.get("model_plan"):
                raise ValueError("已核对的方案版本发生改变。")
        if isinstance(record, ReviewedConfirmation):
            result["confirmation"].update(review=record.review.model_dump(),
                                          resolutions=[choice.model_dump() for choice in record.resolutions])
        if isinstance(record, ToolConfirmation) and (root / "execution_plan.json").is_file():
            from app.guidance.calculation_tools import check_receipt
            result["tool_call"] = check_receipt(root, record, calls=task.get("model_calls") or [])
    audit = json.loads((root / "guidance_audit_report.json").read_bytes())
    registry = json.loads((root / "result_registry.json").read_bytes())
    if (task["status"] in {"completed", "partial"} and audit.get("status") in {"PASS", "PARTIAL"}
            and audit.get("publication_status") in {"verified", "partial"} and audit.get("guidance_sha256")):
        places = max(10, requested_decimal_places(question_for_validation(root)) or 0)
        lines = _published_lines(registry, places=places)
        if "confirmation" in result:
            lines = (line.removeprefix("confirmed · ") for line in lines)
        result["answers"] = list(dict.fromkeys(lines))
        if "confirmation" in result and record.draft.kind == "numpy":
            from app.guidance.guidance_rendering.science import answer_lines
            row, = registry["verified_results"]
            result["science"] = row["value"]
            result["answers"] = list(answer_lines(row["value"]))
        if "confirmation" in result and record.draft.kind == "formula":
            from app.guidance.guidance_rendering.formula import answer_lines
            row, = registry["verified_results"]
            result["formula"] = row["value"]
            result["answers"] = list(answer_lines(row["value"]))
        if "confirmation" in result and record.draft.kind == "route":
            row, = registry["verified_results"]
            route = sheet.verify(row["value"])
            result["route"] = route
            result["answers"] = [
                f"{' → '.join(route['path'])}，{route['weight']}合计 {_number(route['total'])} {route['unit']}"
            ]
        if "plan" in result and task["status"] == "completed" and result["answers"]:
            from app.guidance.result_review import review_result
            entry, = registry["verified_results"]
            result["result_review"] = review_result(task, result, sheet, entry["value"], audit)
            result["calculation_provenance"] = _calculation_provenance(root, record, audit)
    blocked = registry.get("blocked_results", [])
    if blocked:
        spec = json.loads((root / "problem_spec.json").read_bytes())
        dependencies = {s["id"]: s.get("depends_on_subproblem_ids", []) for s in spec["subproblems"]}
        blocked_ids = {entry["subproblem_id"] for entry in blocked}
        for entry in blocked:
            sid = entry["subproblem_id"]
            if "confirmation" in result and entry.get("failed_operator_id") == "science.numpy_steps":
                reason = (entry.get("reason") or "").removeprefix("ValueError: ")
                if not any("\u4e00" <= c <= "\u9fff" for c in reason):
                    reason = "请检查各列、变量维度、函数定义域与计算精度。"
                result["missing"].append(f"未发布科学计算结果。{reason}可调整条件后重新审核。")
                continue
            if "confirmation" in result and entry.get("failed_operator_id") == "regression.additive_formula":
                reason = (entry.get("reason") or "").removeprefix("ValueError: ")
                if not any("\u4e00" <= c <= "\u9fff" for c in reason):
                    reason = "请检查公式定义域、参数边界和各列量级。"
                result["missing"].append(f"未发布公式结果。{reason}可点“调整条件重算”保留原表并重新审核。")
                continue
            if "confirmation" in result and entry.get("failed_operator_id") == "optimization.milp":
                if entry.get("reason") == "ValueError: MILP model is infeasible":
                    result["missing"].append("求解器未找到满足全部约束的非负整数解。请核对约束方向和右端数值，再点“调整条件重算”。")
                else:
                    result["missing"].append("整数求解或复核未通过，未发布答案。请核对变量界、系数单位和精度，再点“调整条件重算”。")
                continue
            upstream = [dep for dep in dependencies.get(sid, []) if dep in blocked_ids]
            if upstream:
                result["missing"].append(f"{sid} 依赖尚未完成的 {'、'.join(upstream)}，请先补齐上游条件再重新建模。")
                continue
            if entry.get("reason"):
                result["missing"].append(f"{sid} · {entry['reason']}")
            result["missing"].extend(entry.get("missing_inputs", []))
            if entry.get("recovery_action"):
                result["missing"].append(entry["recovery_action"])
        result["missing"] = list(dict.fromkeys(result["missing"]))
    return result
