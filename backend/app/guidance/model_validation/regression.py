"""model_validation: regression 领域实现与合同。"""

from __future__ import annotations

import csv
import math
import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from itertools import islice
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils import range_boundaries

from app.guidance.model_ir_compiler import ExecutionNode
from app.guidance.model_validation.contracts import (
    ValidationCheck,
    failed,
    find_evidence,
    finite_number,
    not_assessed,
    passed_check,
)
from app.guidance.operator_runtimes.artifact_io import workspace_path
from app.guidance.output_references import split_output_reference
from app.guidance.provenance import SourceConfirmationRequired, question_for_validation

MAX_OBSERVATIONS = 1_000
MAX_SOURCE_COLUMNS = 1_024


def is_descriptive_line(node: ExecutionNode) -> bool:
    return node.operator_id == "regression.basis_least_squares" and not node.parameters.get("search") and (
        sorted(term["kind"] for term in node.parameters["basis"]) == ["constant", "identity"]
    )


def line_coefficient_projections(nodes: list[ExecutionNode]) -> dict[str, tuple[str, str]]:
    """Link explicit scalar extractions to the same fit evidence as a direct field answer."""
    fits = {(n.subproblem_id, output): n.node_id for n in nodes if is_descriptive_line(n) for output in n.outputs}
    projections = {}
    for node in nodes:
        if node.operator_id != "artifact.extract_scalar":
            continue
        source = node.inputs.get("artifact")
        parent = fits.get((node.subproblem_id, source))
        path = node.parameters.get("path")
        if (parent in node.dependencies and path in ("named_coefficients.intercept", "named_coefficients.slope")
                and node.parameters.get("indices") is None and node.parameters.get("reducer") is None):
            projections[node.node_id] = (source, path)
    return projections


_COEFFICIENT_LABEL = {"截距": "intercept", "斜率": "slope", "intercept": "intercept", "slope": "slope"}


def check_line_answers(*, root, model, nodes, node):
    """Two requested coefficients must be published together from a single fit."""
    if not (root / "input_catalog.json").is_file() or len(model.subproblems) != 1:
        return
    text = question_for_validation(root).casefold()
    requests = re.findall(r"(?:给出|报告|输出|计算|求出|估计|report|give|return|estimate|provide|find)"
                          r"([^。！？;；\n]{1,180})", text)
    if not any(re.search(r"截距|\bintercept\b", r) and re.search(r"斜率|\bslope\b", r) for r in requests):
        return
    required = {"intercept", "slope"}
    part = model.subproblems[0]
    line_outputs = {alias for n in nodes if n.subproblem_id == node.subproblem_id
                    and is_descriptive_line(n) for alias in n.outputs}
    extracted = line_coefficient_projections(nodes)
    released = {alias: set() for alias in line_outputs}
    for answer in part.final_answers:
        alias, field = split_output_reference(answer.value_ref, part.output_producers)
        producer = part.output_producers[alias]
        if producer in extracted:
            alias, field = extracted[producer]
        if alias not in released:
            continue
        if field in {"", "named_coefficients"}:
            released[alias].update(required)
        elif field in {"named_coefficients.slope", "named_coefficients.intercept"}:
            name = field.split(".")[-1]
            for label in (answer.id, answer.item):
                if _COEFFICIENT_LABEL.get(label.strip().casefold(), name) != name:
                    raise SourceConfirmationRequired("截距和斜率的标签与实际引用字段不一致，请更正。")
            released[alias].add(name)
    if required not in released.values():
        raise SourceConfirmationRequired("请用同一个拟合节点同时交付题面要求的截距和斜率，不能省略或拼接。")


def _line_columns(nodes: list[ExecutionNode], node: ExecutionNode) -> tuple[ExecutionNode, str, str]:
    producers = {alias: n for n in nodes if n.subproblem_id == node.subproblem_id for alias in n.outputs}

    def column(reference: str) -> tuple[ExecutionNode, str]:
        alias, field = split_output_reference(reference, producers)
        producer = producers.get(alias)
        if producer and producer.operator_id == "artifact.extract_vector":
            if field or producer.parameters.get("indices") is not None:
                raise ValueError("line fit requires all rows in their original order")
            field = producer.parameters["path"]
            producer = producers.get(producer.inputs["artifact"])
        if not field or not producer or producer.operator_id != "data.read_excel_table":
            raise ValueError("line fit requires two original worksheet or CSV columns")
        rename = producer.parameters.get("rename", {})
        original = next((key for key, value in rename.items() if value == field), field)
        columns = producer.parameters.get("columns")
        if (columns and original not in columns) or field in producer.parameters.get("forward_fill", []):
            raise ValueError("line fit columns must be read directly, without imputation")
        return producer, original

    table, x = column(node.inputs["x"])
    other, y = column(node.inputs["y"])
    if table is not other or x == y:
        raise ValueError("line fit needs two distinct columns from the same table")
    return table, x, y


def requested_decimal_places(text: str) -> int | None:
    """Use the strictest explicit precision for both coefficients."""
    digits = "零一二三四五六七八九"
    requested = []
    for raw in re.findall(r"(?:保留|精确到)\s*(?:至少\s*)?([\d零一二两三四五六七八九十百]+)\s*位小数", text):
        token = raw.replace("两", "二")
        if token.isdecimal() and len(token) <= 2:
            places = int(token)
        elif len(token) == 1 and token in digits:
            places = digits.index(token)
        elif re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", token):
            high, low = token.split("十")
            places = 10 * digits.index(high or "一") + digits.index(low or "零")
        else:
            raise SourceConfirmationRequired(f"无法确认“{raw}位小数”的精度要求。")
        requested.append(places)
    return max(requested, default=None)


_HEADER_ROW = re.compile(r"第\s*(\d+|[一二三四五六七八九])\s*行\s*(?:是|为|作为)\s*(?:列名|表头|标题行)")


def _check_header(text: str, header: int) -> None:
    """Model-selected offsets must not silently discard the beginning of a table."""
    digits = "零一二三四五六七八九"
    rows = set()
    for number in _HEADER_ROW.findall(text):
        rows.add(int(number) if number.isdecimal() else digits.index(number))
    rows.update(int(n) for n in re.findall(r"\bheader (?:is (?:on |in )?)?row\s*[:=]?\s*(\d+)", text, re.I))
    if re.search(r"\b(?:the )?first row (?:is|contains) (?:the )?(?:header|column names)\b", text, re.I):
        rows.add(1)
    if (header or rows) and rows != {header + 1}:
        raise SourceConfirmationRequired(
            f"无法确认原表第 {header + 1} 行是表头。请写明表头所在行，系统将读取其后的全部观测。")


def check_line_scope(text: str) -> None:
    # Remove only explicitly negated operations, never the rest of the sentence.
    actionable = re.sub(
        r"(?:不(?:得|要|需(?:要)?)?|无需|请勿|禁止)(?:用于|进行|要求|采用|使用|做)?"
        r"(?:预测|换算|折合|加权最小二乘|删除|筛选|剔除|去掉)"
        r"|\b(?:do not|don't|no|without)\s+(?:use\s+)?(?:(?:exclude|delete|drop|filter|ignore)"
        r"(?:\s+rows?\s+\d+)?|predict(?:ion)?|forecast(?:ing)?|weighted least squares)\b",
        "", _HEADER_ROW.sub("", text), flags=re.I,
    )
    unsupported = re.search(
        r"换算|折合|只(?:选|取|用|保留)第|仅(?:选|取|用|保留)第|无截距|过原点|不(?:得|要)?(?:含|包含|带|设)截距"
        r"|(?:用于|进行|要求|请)预测|预测(?:下一|未来|明年)|加权最小二乘"
        r"|剔除|删除|去掉|筛选|(?:只|仅)(?:使用|选取|保留|取|用)(?!\s*(?:全部|所有|全表|普通最小二乘))"
        r"|(?:使用|选取|保留)[^，。；\n]{1,48}[><≤≥≠][^，。；\n]{1,24}(?:行|记录|样本|观测|数据)"
        r"|(?:使用|选取|保留)\s*(?:前|后|第)\s*[\d一二三四五六七八九十]+[^，。\n]{0,16}?(?:行|条|对|个样本)"
        r"|\b(?:predict|forecast|weighted least squares|without (?:an? )?intercept|through the origin"
        r"|(?:exclude|ignore|drop|delete|filter|omit|skip|except)\b"
        r"|(?:use|select|take|keep)\s+(?:only(?!\s+(?:ordinary least squares|all))|the first|the last)"
        r"|(?:rows|values|observations|records)\s+(?:with|where|for which)\b"
        r"|rows?\s+\d+)\b", actionable, re.I,
    )
    if unsupported:
        raise SourceConfirmationRequired(
            f"“{unsupported[0]}”无法用全部原始观测的带截距描述性直线核验，请明确数据范围与拟合要求。")


def _check_explicit_instructions(text: str, name: str, sheet: str, x: str, y: str, count: int) -> None:
    check_line_scope(text)
    # Quoted names can include spaces and non-Latin characters. Do not consume
    # adjacent prose when the author used an unquoted column identifier.
    label = r"""([“"'\x60][^”"'\x60\n]+[”"'\x60]|[A-Za-z_][A-Za-z_0-9]*|[\u4e00-\u9fff]{1,24}?)"""
    filename = r"""([“"'\x60][^”"'\x60\n]+\.(?:xlsx|xlsm|csv)[”"'\x60]|[^\s，。/\\]+?\.(?:xlsx|xlsm|csv))"""
    prefix = r"(?:^|[\s，。,;；]|以|将|用|令|列|变量)"
    predictor = r"(?:predictor|independent variable|explanatory variable)"
    response = r"(?:response(?: variable)?|dependent variable|outcome)"
    for pattern, expected, role in (
        (rf"(?:附件|\bfile\b)\s*[:：]?\s*{filename}", name, "source file"),
        (rf"(?:工作表(?!中|的|内)|\bworksheet\b)\s*[:：]?\s*{label}(?=\s|[，。,.；;]|$)", sheet, "worksheet"),
        (rf"{prefix}{label}\s*(?:是|作为|为)\s*自变量", x, "predictor column"),
        (rf"{prefix}{label}\s*(?:是|作为|为)\s*(?:响应变量|因变量)", y, "response column"),
        (rf"自变量\s*(?:是|为|[:：])\s*{label}(?!\w)", x, "predictor column"),
        (rf"(?:响应变量|因变量)\s*(?:是|为|[:：])\s*{label}(?!\w)", y, "response column"),
        (rf"{prefix}{label}\s+(?:is|as)\s+(?:the )?{predictor}\b", x, "predictor column"),
        (rf"{prefix}{label}\s+(?:is|as)\s+(?:the )?{response}\b", y, "response column"),
        (rf"\b{predictor}\s*(?:is\b|:|=)\s*{label}(?!\w)", x, "predictor column"),
        (rf"\b{response}\s*(?:is\b|:|=)\s*{label}(?!\w)", y, "response column"),
        (r"(\d+)\s*对观测", str(count), "observation count"),
        (r"\b(\d+)\s+(?:paired )?(?:observations|pairs)\b", str(count), "observation count"),
    ):
        declared = {v.strip("“”\"'\x60") for v in re.findall(pattern, text, flags=re.IGNORECASE)}
        if declared and declared != {expected}:
            raise SourceConfirmationRequired(f"line fit {role} differs from the original question "
                                             f"({', '.join(sorted(declared))})")


def _read_pairs(root: Path, table: ExecutionNode, x: str, y: str, text: str) -> list[tuple[Fraction, Fraction]]:
    return original_line_pairs(root, table.inputs["source"], table.parameters, x, y, text)


def original_line_pairs(root: Path, source_ref: str, params: dict, x: str, y: str, text: str):
    """Read all paired observations, preserving original order, precision and column identity."""
    rows, title, source_name = original_numeric_rows(root, source_ref, params, [x, y], text)
    _check_explicit_instructions(text, source_name, title, x, y, len(rows))
    return rows


def original_numeric_rows(root: Path, source_ref: str, params: dict, columns: list[str], text=""):
    """Read the original cells independently of the registered table runtime."""
    source = workspace_path(source_ref, root)
    sheet = params.get("sheet", 0)
    header = params.get("header_row", 0)
    _check_header(text, header)
    if source.suffix.lower() == ".csv":
        if sheet != 0:
            raise ValueError("CSV has no named worksheet")
        title = ""
        with source.open(encoding="utf-8-sig", newline="") as handle:
            rows = []
            for row in islice(csv.reader(handle, strict=True), header, header + MAX_OBSERVATIONS + 2):
                if len(row) > MAX_SOURCE_COLUMNS or len(rows) > MAX_OBSERVATIONS:
                    raise ValueError("CSV dimensions exceed the source verification limits")
                rows.append(row)
    else:
        book = load_workbook(source, read_only=True, data_only=False)
        try:
            if isinstance(sheet, int):
                if sheet < 0 or sheet >= len(book.worksheets):
                    raise ValueError("worksheet index outside workbook")
                title = book.worksheets[sheet].title
            else:
                title = sheet
            if title not in book.sheetnames:
                raise ValueError("worksheet absent from original workbook")
            page = book[title]
            if (not page.max_row or not page.max_column or page.max_column > MAX_SOURCE_COLUMNS
                    or not 1 <= page.max_row - header <= MAX_OBSERVATIONS + 1):
                raise ValueError("worksheet dimensions exceed the source verification limits")
            rows = list(page.iter_rows(min_row=header + 1, max_row=page.max_row,
                                       max_col=page.max_column, values_only=True))
        finally:
            book.close()
    while rows and all(cell is None or cell == "" for cell in rows[-1]):
        rows.pop()
    if not 3 <= len(rows) <= MAX_OBSERVATIONS + 1:
        raise ValueError("a descriptive line requires 2 to 1000 original observations")
    names = rows[0]
    if not columns or any(names.count(name) != 1 for name in columns):
        raise ValueError("line fit column names must be unique in the original header")
    positions = [names.index(name) for name in columns]
    count = len(rows) - 1
    if params.get("row_limit") is not None and params["row_limit"] < count:
        raise ValueError("line fit row limit drops original observations")
    if params.get("cell_range"):
        left, start, right, end = range_boundaries(params["cell_range"])
        if not (left <= min(positions) + 1 <= max(positions) + 1 <= right
                and start <= header + 1 and end >= header + len(rows)):
            raise ValueError("line fit cell range excludes original observations")

    def number(value, row: int) -> Fraction:
        try:
            decimal = Decimal(str(value))
            if not decimal.is_finite() or abs(decimal.as_tuple().exponent) > 350 or not math.isfinite(float(decimal)):
                raise ValueError
            return Fraction(decimal)
        except (InvalidOperation, ValueError, OverflowError) as exc:
            raise ValueError(f"invalid or missing observation in source row {row}") from exc

    observations = []
    for index, row in enumerate(rows[1:], start=header + 2):
        if len(row) != len(names):
            raise ValueError(f"incomplete source row {index}")
        observations.append(tuple(number(row[p], index) for p in positions))
    return observations, title, source.name


def check_line_fit(*, root: Path, nodes: list[ExecutionNode], node: ExecutionNode, fit: dict) -> dict[str, Fraction]:
    """Independently fit the source rows by centered rational sums, without using the solver matrix."""
    if not is_descriptive_line(node):
        raise ValueError("expected a straight line with an intercept")
    table, x_name, y_name = _line_columns(nodes, node)
    question = question_for_validation(root) if (root / "input_catalog.json").is_file() else ""
    pairs = _read_pairs(root, table, x_name, y_name, question)
    places = requested_decimal_places(question)
    x, y = zip(*pairs)
    mean_x, mean_y = sum(x) / len(x), sum(y) / len(y)
    variance = sum((v - mean_x) ** 2 for v in x)
    if variance == 0:
        raise ValueError("a constant predictor does not identify a line")
    slope = sum((a - mean_x) * (b - mean_y) for a, b in pairs) / variance
    intercept = mean_y - slope * mean_x
    predicted = [intercept + slope * a for a in x]
    residuals = [b - p for b, p in zip(y, predicted)]
    expected = {"intercept": intercept, "slope": slope}

    def compare(label, values, reference, *, computed=True, coefficient=False):
        if not isinstance(values, list) or len(values) != len(reference):
            raise ValueError(f"line fit {label} has the wrong shape")
        for index, (recorded, exact) in enumerate(zip(values, reference)):
            target = float(exact)
            tolerance = 1e-8 * max(1, abs(target)) if computed else 0.0
            if coefficient:
                # The unit-size absolute tolerance would accept a reversed tiny slope.
                if exact and not target:
                    raise ValueError(f"line fit {label} underflows at position {index + 1}")
                tolerance = 1e-8 * abs(target)
            if not finite_number(recorded) or abs(recorded - target) > tolerance:
                raise ValueError(f"line fit {label} differs from source recomputation at position {index + 1}")
            if not computed and Fraction(str(recorded)) != exact:
                raise ValueError(f"line fit {label} loses original decimal precision at position {index + 1}")
            if coefficient and places is not None and abs(Fraction(str(recorded)) - exact) > Fraction(1, 2 * 10**places):
                raise ValueError(f"line fit {label} 第 {index + 1} 项未达到题面要求的 {places} 位小数精度")

    if not isinstance(fit, dict) or fit.get("rank") != 2:
        raise ValueError("line fit must have a full-rank design matrix")
    named = fit.get("named_coefficients")
    if not isinstance(named, dict) or set(named) != set(expected):
        raise ValueError("line fit has no complete named coefficients")
    compare("named coefficients", [named["intercept"], named["slope"]], [intercept, slope], coefficient=True)
    order = [term["kind"] for term in node.parameters["basis"]]
    compare("coefficients", fit.get("coefficients"), [intercept if k == "constant" else slope for k in order],
            coefficient=True)
    if fit["coefficients"] != [named["intercept" if k == "constant" else "slope"] for k in order]:
        raise ValueError("named and positional line coefficients differ")
    a, b = Fraction(str(named["intercept"])), Fraction(str(named["slope"]))
    # Relative coefficient errors can be magnified by a large offset in x.
    compare("values from published coefficients", [float(a + b * v) for v in x], predicted)
    compare("x", fit.get("x"), x, computed=False)
    compare("observed", fit.get("observed"), y, computed=False)
    compare("predicted", fit.get("predicted"), predicted)
    compare("residuals", fit.get("residuals"), residuals)
    for actual, exact, obs in zip(fit["residuals"], residuals, y, strict=True):
        if abs(actual - float(exact)) > max(abs(float(exact)) * 1e-8, 8 * math.ulp(float(obs))):
            raise ValueError("line residual is inconsistent with source precision")
    baseline = [v - mean_y for v in y]
    compare("maximum absolute residual", [
        fit.get("metrics", {}).get("max_abs_residual"), fit.get("baseline_metrics", {}).get("max_abs_residual"),
    ], [max(map(abs, residuals)), max(map(abs, baseline))])
    ends = fit.get("extreme_inputs", {})
    compare("endpoint inputs", ends.get("x"), [min(x), max(x)], computed=False)
    compare("endpoint predictions", ends.get("predicted"), [intercept + slope * v for v in (min(x), max(x))])
    if ends.get("finite") is not True or ends.get("constraints_satisfied") is not True:
        raise ValueError("line endpoints are unverified")
    design = fit.get("design_matrix")
    if not isinstance(design, list) or len(design) != len(x):
        raise ValueError("line fit design does not cover all original rows")
    for row, value in zip(design, x):
        compare("design", row, [1 if k == "constant" else value for k in order])
    compare("RMSE", [fit.get("metrics", {}).get("rmse"), fit.get("baseline_metrics", {}).get("rmse")],
            [math.sqrt(sum(e**2 for e in residuals) / len(y)),
             math.sqrt(sum((v - mean_y)**2 for v in y) / len(y))])
    return expected


def regression_baseline(nodes: list[Mapping[str, Any]]) -> ValidationCheck:
    node = find_evidence(nodes, "metrics", "baseline_metrics")
    if node is None:
        return not_assessed("recommended and baseline metrics were not both recorded")
    try:
        recommended = node["metrics"]["rmse"]
        baseline = node["baseline_metrics"]["rmse"]
    except (KeyError, TypeError):
        return failed("baseline comparison requires numeric RMSE values")
    if not finite_number(recommended) or not finite_number(baseline):
        return failed("baseline comparison contains a non-finite RMSE")
    if recommended >= baseline:
        check = failed("recommended RMSE does not improve on the baseline")
    else:
        check = passed_check("recommended RMSE improves on the recorded baseline")
    return check.record_comparison(node, "recorded_baseline", "rmse", baseline, recommended)

def residual_recompute(nodes: list[Mapping[str, Any]]) -> ValidationCheck:
    node = find_evidence(nodes, "observed", "predicted", "residuals", "metrics")
    if node is None:
        return not_assessed("observations, predictions, residuals, and metrics were not all recorded")
    observed = node["observed"]
    predicted = node["predicted"]
    residuals = node["residuals"]
    if not all(isinstance(values, list) for values in (observed, predicted, residuals)):
        return failed("residual evidence must use numeric arrays")
    if not observed or len(observed) != len(predicted) or len(observed) != len(residuals):
        return failed("residual evidence arrays have inconsistent lengths")
    if not all(finite_number(value) for value in (observed + predicted + residuals)):
        return failed("residual evidence contains non-finite values")

    recomputed = [actual - estimate for actual, estimate in zip(observed, predicted)]
    if any(
        not math.isclose(actual, recorded, rel_tol=1e-8, abs_tol=1e-8)
        for actual, recorded in zip(recomputed, residuals)
    ):
        return failed("recorded residuals do not equal observed minus predicted")
    recomputed_rmse = math.sqrt(sum(value * value for value in recomputed) / len(recomputed))
    try:
        recorded_rmse = node["metrics"]["rmse"]
    except (KeyError, TypeError):
        return failed("recorded metrics do not contain RMSE")
    if not finite_number(recorded_rmse) or not math.isclose(
        recomputed_rmse, recorded_rmse, rel_tol=1e-8, abs_tol=1e-8
    ):
        return failed("recorded RMSE does not match independently recomputed RMSE")
    return passed_check("residuals and RMSE were independently recomputed")

def cross_validation(nodes: list[Mapping[str, Any]]) -> ValidationCheck:
    node = find_evidence(nodes, "cross_validation")
    if node is None:
        return not_assessed("cross-validation evidence was not recorded")
    evidence = node["cross_validation"]
    if not isinstance(evidence, Mapping):
        return failed("cross-validation evidence must be a mapping")
    values = evidence.get("fold_rmse")
    threshold = evidence.get("max_allowed_rmse")
    if (
        not isinstance(values, list)
        or not values
        or not all(finite_number(value) for value in values)
        or not finite_number(threshold)
    ):
        return failed("cross-validation evidence is incomplete or non-finite")
    if max(values) > threshold:
        return failed("at least one validation fold exceeds the RMSE threshold")
    return passed_check("all validation folds satisfy the RMSE threshold")
