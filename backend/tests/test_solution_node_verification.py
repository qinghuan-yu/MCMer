"""Independent solution checks must survive result reordering and projection."""

import asyncio
import json
from copy import deepcopy
from fractions import Fraction
from types import SimpleNamespace

import pytest

import test_anscombe_linear_fit as case
from app.guidance import workflow
from app.guidance.model_validators import build_default_model_validator_registry
from app.guidance.operators import RegisteredOperator
from test_guidance_model_validators import _milp_evidence
from test_linear_regression_evidence import fit_line


@pytest.mark.parametrize("reverse", [False, True])
def test_milp_checks_every_solution(reverse):
    valid = _milp_evidence()
    invalid = dict(valid, objective_value=7.0)
    results = [valid, invalid]
    assessment = build_default_model_validator_registry().assess(
        family="mixed_integer_linear_optimization",
        candidate_roles={"baseline", "recommended"},
        evidence=results[::-1] if reverse else results,
    )
    assert assessment.status == "failed"
    assert any(check.status == "failed" for check in assessment.checks.values())


def _run(root, monkeypatch, edit_model, edit_fit):
    task = case.prepare_run(case.CASE, root)
    original_reply = case.scripted_model_reply
    original_invoke = RegisteredOperator.invoke

    def reply(payload, kwargs):
        if payload.get("model_id") == "ols":
            edit_model(payload["subproblems"][0])
        return original_reply(payload, kwargs)

    def invoke(self, **kwargs):
        output = original_invoke(self, **kwargs)
        if self.definition.operator_id == "regression.basis_least_squares":
            edit_fit(output["fit"])
        return output

    monkeypatch.setattr(case, "scripted_model_reply", reply)
    monkeypatch.setattr(RegisteredOperator, "invoke", invoke)
    monkeypatch.setattr(workflow, "LLM", case.OfflineRegression)

    async def events():
        return [e async for e in workflow.build_default_guidance_pipeline().run(root.name, task)]

    return asyncio.run(events())[-1]["data"]


@pytest.mark.parametrize("reverse", [False, True])
def test_failed_fit_isolated_from_independent_fit_in_one_question(tmp_path, monkeypatch, reverse):
    def edit_model(sub):
        other = deepcopy(sub["operators"][1])
        name = "a_fit" if reverse else "other_fit"
        other.update(node_id=name, outputs=["other_result"])
        other["parameters"]["basis"].reverse()
        sub["operators"].append(other)
        sub["final_answers"].append({
            "id": "other_answer", "item": "另一组系数", "value_ref": "other_result.named_coefficients",
            "status": "evidence_verified", "evidence_ids": [name],
        })
        if reverse:
            sub["final_answers"].reverse()

    def invalidate_second(fit):
        if fit["design_matrix"][0][1] == 1:
            fit["named_coefficients"]["slope"] = 999.0

    root = tmp_path / "run"
    terminal = _run(root, monkeypatch, edit_model, invalidate_second)
    results = json.loads((root / "result_registry.json").read_bytes())
    assert [r["id"] for r in results["verified_results"]] == ["fit"]
    assert [r["id"] for r in results["blocked_results"]] == ["other_answer"]
    assert terminal["status"] == "partial"
    markdown = (root / "guidance.md").read_text(encoding="utf-8")
    assert "999.0" not in markdown and "result_registry.json#fit" in markdown


@pytest.mark.parametrize("change", ["coefficients", "observations", "columns", "row_limit"])
def test_rejects_fit_not_matching_original_observations(tmp_path, monkeypatch, change):
    def edit_model(sub):
        reader, fit = sub["operators"]
        if change == "columns":
            fit["inputs"].update(x="table.y1", y="table.x1")
        if change == "row_limit":
            reader["parameters"]["row_limit"] = 10

    def edit_fit(fit):
        if change == "coefficients":
            fit["named_coefficients"]["intercept"] = 37.0
        if change == "observations":
            fit["x"].reverse()

    root = tmp_path / "run"
    terminal = _run(root, monkeypatch, edit_model, edit_fit)
    results = json.loads((root / "result_registry.json").read_bytes())
    assert not results["verified_results"]
    assert results["blocked_results"]
    assert terminal["status"] == "blocked"


def test_a_regression_result_cannot_claim_to_be_a_verified_cutting_plan(tmp_path, monkeypatch):
    root = tmp_path / "run"
    event = _run(root, monkeypatch, lambda sub: None, lambda fit: fit.update(kind="cuboid_cut_sequence"))
    assert event["status"] == "blocked"
    registry = json.loads((root / "result_registry.json").read_bytes())
    assert not registry["verified_results"]
    assert any("cuboid" in r["reason"] for r in registry["blocked_results"])


def test_a_line_fit_cannot_publish_injected_integer_decisions(tmp_path, monkeypatch):
    def unrelated_output(fit):
        fit.update(decision_values={"units": 381}, objective_value=25)

    root = tmp_path / "as-milp"
    event = _run(root, monkeypatch, lambda sub: None, unrelated_output)
    assert event["status"] == "blocked"
    assert not json.loads((root / "result_registry.json").read_bytes())["verified_results"]
    assert "| units | 381 |" not in (root / "guidance.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("decimals", ["八", "8", "10"])
def test_requested_decimal_accuracy_tightens_relative_fit_tolerance(tmp_path, decimals):
    from app.guidance.model_validation.regression import check_line_fit

    data = tmp_path / "pairs.csv"
    data.write_text("time,price\n1,10003\n2,20003\n3,30003\n", encoding="utf-8")
    instruction = f"普通最小二乘带截距直线，系数保留至少{decimals}位小数。"
    (tmp_path / "input_catalog.json").write_text(json.dumps({"blocks": [{"text": instruction}]}), encoding="utf-8")
    nodes = _fit_nodes(data.name)
    fit = fit_line([1, 2, 3], [10003, 20003, 30003])
    check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit)
    fit["named_coefficients"]["slope"] += 0.00001
    fit["coefficients"][1] += 0.00001
    with pytest.raises(ValueError, match="小数|precision"):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit)


def test_a_real_nonzero_slope_does_not_become_zero_on_the_answer_card():
    from app.services.guidance_delivery import _answer_lines

    for slope in (1.7e-14, -1.7e-14):
        line = next(_answer_lines({"named_coefficients": {"intercept": 3.0, "slope": slope}}))
        assert float(line.split(" × x")[0].split()[-1]) == abs(slope)


@pytest.mark.parametrize("x,y,intercept,slope", [
    ([1, 2, 3], [6, 6, 6], 6, 0),
    ([1, 2, 3], [1, 2, 1], 4 / 3, 0),
    ([1, 2, 3], [2, 4, 6], 0, 2),
    ([1, 2, 3], [1e-14, 2e-14, 3e-14], 0, 1e-14),
    ([1, 2, 3], [3.00000000000001, 3.00000000000002, 3.00000000000003], 3, 1e-14),
    ([10**9, 10**9 + 1, 10**9 + 2], [1, 2, 3], 1 - 10**9, 1),
])
def test_a_descriptive_line_separates_exact_zeros_tiny_slopes_and_large_offsets(tmp_path, x, y, intercept, slope):
    from app.guidance.model_validation.regression import check_line_fit
    from app.services.guidance_delivery import _answer_lines

    (tmp_path / "pairs.csv").write_text("time,price\n" + "".join(f"{a},{b}\n" for a, b in zip(x, y)),
                                        encoding="utf-8")
    nodes = _fit_nodes("pairs.csv")
    fit = fit_line(x, y)
    assert fit["rank"] == 2
    assert fit["named_coefficients"] == {"intercept": intercept, "slope": slope}
    assert fit["coefficients"] == [intercept, slope]
    check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit)
    line = next(_answer_lines(fit))
    if not slope:
        assert "+ 0.0000000000 × x" in line
    if abs(slope) == 1e-14:
        assert float(line.split(" × x")[0].split()[-1]) == slope


@pytest.mark.parametrize("wrong", [0, -1e-14, 1e-13])
def test_an_absolute_epsilon_cannot_erase_or_reverse_a_small_slope(tmp_path, wrong):
    from app.guidance.model_validation.regression import check_line_fit

    (tmp_path / "pairs.csv").write_text("time,price\n1,1e-14\n2,2e-14\n3,3e-14\n", encoding="utf-8")
    nodes = _fit_nodes("pairs.csv")
    fit = fit_line([1, 2, 3], [1e-14, 2e-14, 3e-14])
    fit["named_coefficients"]["slope"] = fit["coefficients"][1] = wrong
    with pytest.raises(ValueError, match="coefficients"):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit)


def test_card_honours_minimum_decimal_places_above_default():
    from app.services.guidance_delivery import _answer_lines
    from app.guidance.model_validation.regression import requested_decimal_places

    places = requested_decimal_places("系数至少保留十二位小数。")
    assert places == 12
    line = next(_answer_lines({"named_coefficients": {"intercept": 3.0, "slope": 0.123456789123}}, places=places))
    assert "3.000000000000 + 0.123456789123" in line


@pytest.mark.parametrize("restriction", ["本模型不用于预测未来。", "不要求预测下一年度。", "无需进行预测。",
                                          "无需换算单位。", "请勿采用加权最小二乘。"])
def test_explicit_exclusion_is_compatible_with_a_descriptive_fit(tmp_path, restriction):
    from app.guidance.model_validation.regression import check_line_fit

    (tmp_path / "pairs.csv").write_text("time,price\n1,3\n2,5\n3,7\n", encoding="utf-8")
    (tmp_path / "input_catalog.json").write_text(json.dumps({"blocks": [{"text": restriction}]}), encoding="utf-8")
    nodes = _fit_nodes("pairs.csv")
    check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit_line([1, 2, 3], [3, 5, 7]))


@pytest.mark.parametrize("row", [
    ["price 是自变量"], ["自变量", "price"], ["响应变量", "time"],
    ["自变量", "：", "price"], ["剔除最后一行"], ["12 对观测"],
])
def test_regression_requires_declared_table_roles_and_full_rows(tmp_path, row):
    from docx import Document
    from app.services.source_ingest import ingest_question_source
    from app.guidance.model_validation.regression import check_line_fit

    document = Document()
    document.add_paragraph("按表格要求拟合直线。")
    table = document.add_table(rows=1, cols=len(row))
    for cell, value in zip(table.rows[0].cells, row, strict=True):
        cell.text = value
    path = tmp_path / "question.docx"
    document.save(path)
    ingest_question_source(str(path), {"work_dir": str(tmp_path)})
    (tmp_path / "pairs.csv").write_text("time,price\n1,3\n2,5\n3,7\n", encoding="utf-8")
    nodes = _fit_nodes("pairs.csv")
    with pytest.raises(ValueError, match="题面待确认"):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit_line([1, 2, 3], [3, 5, 7]))


@pytest.mark.parametrize("header,values", [
    (["自变量", "因变量"], ["time", "price"]),
    (["predictor", "response"], ["time", "price"]),
    (["角色", "列名"], ["自变量", "time"]),
])
def test_same_source_roles_in_column_or_row_headers(tmp_path, header, values):
    from app.guidance.model_validation.regression import check_line_fit

    (tmp_path / "pairs.csv").write_text("time,price\n1,3\n2,5\n3,7\n", encoding="utf-8")
    reader, model = _fit_nodes("pairs.csv")
    for mismatch in (False, True):
        row = ["price" if mismatch and value == "time" else value for value in values]
        source = {"blocks": [{"kind": "table", "rows": [header, row]}]}
        (tmp_path / "input_catalog.json").write_text(json.dumps(source), encoding="utf-8")
        def check():
            check_line_fit(root=tmp_path, nodes=[reader, model], node=model,
                           fit=fit_line([1, 2, 3], [3, 5, 7]))
        if mismatch:
            with pytest.raises(ValueError, match="predictor column"):
                check()
        else:
            check()


def test_named_coefficients_cannot_be_emitted_by_an_unrelated_solver_or_embedded_in_a_projection():
    from app.guidance.model_validators import validate_output_identity
    reader, line = _fit_nodes("pairs.csv")
    value = {"named_coefficients": {"intercept": 10.0, "slope": -1.0}}
    validate_output_identity(reader, {"named_coefficients": [1, 2], "decision_values": [1, 2]})
    validate_output_identity(line, value)
    validate_output_identity(line, value["named_coefficients"], projected=True)
    with pytest.raises(ValueError):
        validate_output_identity(reader, value)
    with pytest.raises(ValueError):
        validate_output_identity(line, value, projected=True)


def _fit_nodes(filename, sheet=0):
    reader = SimpleNamespace(node_id="read", subproblem_id="s", operator_id="data.read_excel_table",
                             inputs={"source": filename}, outputs=["rows"], parameters={"sheet": sheet})
    fit = SimpleNamespace(node_id="fit", subproblem_id="s", operator_id="regression.basis_least_squares",
                          inputs={"x": "rows.time", "y": "rows.price"}, outputs=["fit"],
                          parameters={"basis": [{"kind": "constant"}, {"kind": "identity"}]})
    return [reader, fit]


def test_csv_preserves_sample_identity_and_descriptive_fit(tmp_path):
    from app.guidance.operator_catalog import build_default_operator_registry

    csv = tmp_path / "data.csv"
    csv.write_text("time,price,label\n1,3,A\n2,5,B\n2,5,B\n3,7,C\n", encoding="utf-8-sig")
    runtime = build_default_operator_registry().runtime("data.read_excel_table")
    table = runtime.invoke(inputs={"source": csv.name}, parameters={}, random_seed=None, work_dir=tmp_path)["table"]
    assert table["label"] == ["A", "B", "B", "C"]
    from app.guidance.model_validation.regression import check_line_fit

    nodes = _fit_nodes(csv.name)
    fit = fit_line(table["time"], table["price"])
    expected = {"intercept": Fraction(1), "slope": Fraction(2)}
    assert check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit) == expected
    csv.write_text("time,price,label\n1,3,A\n2,5,B\n3,7,C\n", encoding="utf-8")
    with pytest.raises(ValueError):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit)


def test_wrong_worksheet_cannot_be_justified_by_consistent_fit(tmp_path):
    from openpyxl import Workbook
    from app.guidance.model_validation.regression import check_line_fit

    workbook = Workbook()
    workbook.active.title = "prices"
    workbook.create_sheet("alternate")
    for page in workbook:
        page.append(["time", "price"])
        for x in range(5):
            page.append([x, 10 + x])
    workbook.save(tmp_path / "prices.xlsx")
    (tmp_path / "input_catalog.json").write_text(
        json.dumps({"blocks": [{"text": "附件 prices.xlsx 的工作表 prices 记录了 5 对观测。time 是自变量，price 是响应变量。"}]}),
        encoding="utf-8",
    )
    nodes = _fit_nodes("prices.xlsx", "alternate")
    with pytest.raises(ValueError, match="sheet"):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit_line(range(5), range(10, 15)))


def test_failed_subproblem_blocks_declared_downstream_answer_even_if_executed_first(tmp_path):
    from app.guidance.contracts import ProblemSpec
    from test_guidance_recovery import _execute, _registry, _scalar_model

    model = _scalar_model()
    model.subproblems.reverse()
    spec = ProblemSpec(task_summary="The second calculation uses an earlier conclusion.", subproblems=[
        {"id": "chain", "required_fact_ids": [], "required_uncertainty_ids": [], "depends_on_subproblem_ids": []},
        {"id": "independent", "required_fact_ids": [], "required_uncertainty_ids": [],
         "depends_on_subproblem_ids": ["chain"]},
    ])
    (tmp_path / "problem_spec.json").write_text(spec.model_dump_json(), encoding="utf-8")
    _execute(tmp_path, model, _registry([], {"source"}))
    results = json.loads((tmp_path / "result_registry.json").read_bytes())
    assert not results["verified_results"]
    assert {row["failed_node_id"] for row in results["blocked_results"]} == {"source"}


def test_publication_recomputes_two_source_fits_even_after_registry_rehash(tmp_path, monkeypatch):
    from app.guidance.recovery import file_snapshots
    from app.guidance.verification_stage import ResultVerificationStage

    def add_second(sub):
        other = deepcopy(sub["operators"][1])
        other.update(node_id="other_fit", outputs=["other_result"])
        sub["operators"].append(other)
        sub["final_answers"].append({
            "id": "other_answer", "item": "另一组系数", "value_ref": "other_result",
            "status": "evidence_verified", "evidence_ids": ["other_fit"],
        })

    root = tmp_path / "run"
    terminal = _run(root, monkeypatch, add_second, lambda fit: None)
    assert terminal["status"] == "completed"
    manifest_path, path = root / "execution_manifest.json", root / "result_registry.json"
    manifest, results = json.loads(manifest_path.read_bytes()), json.loads(path.read_bytes())
    results["verified_results"][1]["value"]["named_coefficients"]["slope"] = 43
    path.write_text(json.dumps(results), encoding="utf-8")
    manifest["output_files_sha256"].update(file_snapshots(root, [path.name]))
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    report = ResultVerificationStage.assess(manifest_path, root)
    assert report.evidence_supported.status == "failed"
    assert "other_fit" in str(report.evidence_supported.reasons)


@pytest.mark.parametrize("x,y", [
    ([0, 1], [6, 8]), ([1, 2, 3], [6, 6, 6]), ([1, 2, 2], [2, 5, 5]),
])
def test_descriptive_regression_does_not_require_prediction_evidence(tmp_path, x, y):
    from app.guidance.model_validation.regression import check_line_fit

    data = tmp_path / "pairs.csv"
    data.write_text("time,price\n" + "".join(f"{a},{b}\n" for a, b in zip(x, y)), encoding="utf-8")
    nodes = _fit_nodes(data.name)
    fit = fit_line(x, y)
    exact = check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit)
    assert fit["named_coefficients"] == pytest.approx({k: float(v) for k, v in exact.items()})


@pytest.mark.parametrize("rows", ["1,3\n2,\n3,7\n", "1,3\n1,5\n1,7\n", "1,3\n\n3,7\n"])
def test_missing_values_and_constant_predictors_cannot_support_an_existing_fit(tmp_path, rows):
    from app.guidance.model_validation.regression import check_line_fit

    data = tmp_path / "pairs.csv"
    data.write_text("time,price\n" + rows, encoding="utf-8")
    nodes = _fit_nodes(data.name)
    with pytest.raises(ValueError):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit_line([1, 2, 3], [3, 5, 7]))


def test_source_roles_apply_when_response_and_predictor_are_declared_before_the_column(tmp_path):
    from app.guidance.model_validation.regression import check_line_fit

    data = tmp_path / "pairs.csv"
    data.write_text("time,price\n1,3\n2,5\n3,7\n", encoding="utf-8")
    nodes = _fit_nodes(data.name)
    (tmp_path / "input_catalog.json").write_text(
        json.dumps({"blocks": [{"text": "自变量为 price，因变量为 time。"}]}), encoding="utf-8",
    )
    with pytest.raises(ValueError, match="column"):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit_line([1, 2, 3], [3, 5, 7]))


def test_tolerances_apply_to_computed_values_but_not_observation_identity(tmp_path):
    from app.guidance.model_validation.regression import check_line_fit

    data = tmp_path / "pairs.csv"
    data.write_text("time,price\n1,3\n2,5\n3,7\n", encoding="utf-8")
    nodes = _fit_nodes(data.name)
    fit = fit_line([1, 2, 3], [3, 5, 7])
    fit["observed"][1] += 1e-9
    with pytest.raises(ValueError, match="observed"):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit)


@pytest.mark.parametrize("extra", [
    "price 是自变量。", "time 是响应变量。", "使用全部 4 对观测。", "请按万元换算后拟合。",
    "将拟合结果用于预测下一年度。", "不得包含截距。", "只选第 1 和第 3 行。",
])
def test_line_fit_cannot_ignore_conflicting_or_incompatible_instructions(tmp_path, extra):
    from app.guidance.model_validation.regression import check_line_fit

    (tmp_path / "pairs.csv").write_text("time,price\n1,3\n2,5\n3,7\n", encoding="utf-8")
    source = "time 是自变量。price 是响应变量。使用全部 3 对观测。"
    (tmp_path / "input_catalog.json").write_text(json.dumps({"blocks": [{"text": source}]}), encoding="utf-8")
    notes = tmp_path / "inputs/form/question.txt"
    notes.parent.mkdir(parents=True)
    notes.write_text(extra, encoding="utf-8")
    nodes = _fit_nodes("pairs.csv")
    with pytest.raises(ValueError, match="题面|original question"):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit_line([1, 2, 3], [3, 5, 7]))


@pytest.mark.parametrize("extra", [
    "仅使用前 2 行观测。", "剔除第 2 行。", "去掉第一条记录后再拟合。", "只使用 time ≥ 2 的记录。",
    "筛选价格低于 6 的数据。", "仅保留奇数行。", "使用第 2 至 3 行。", "请删除最后一个样本。",
    "Use only the first two observations.", "Exclude row 3.", "Ignore the last observation.",
    "Use rows 2-3 only.", "Use weighted least squares.", "Fit a line through the origin.",
    "Predict the next observation.", "Time series. Use 4 observations.",
    "Read the file other.csv.", "Use price as the predictor.", "The response variable is time.",
    "Predictor: price. Response: time.", "附件“其他数据.csv”。",
    "第一列price为自变量。", "令price为自变量。", "Use values with time above 1 only.",
    "Use all rows except the last row.", "时间不限，使用 time > 1 的记录。", "用第一行作为表头，仅保留第一条观测。",
])
def test_unconfirmed_sample_or_change_of_fit_cannot_reuse_all_pairs(tmp_path, extra):
    from app.guidance.model_validation.regression import check_line_fit
    from app.guidance.provenance import SourceConfirmationRequired

    (tmp_path / "pairs.csv").write_text("time,price\n1,3\n2,5\n3,7\n", encoding="utf-8")
    (tmp_path / "input_catalog.json").write_text(json.dumps({"blocks": [{"text": extra}]}), encoding="utf-8")
    nodes = _fit_nodes("pairs.csv")
    with pytest.raises(SourceConfirmationRequired):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit_line([1, 2, 3], [3, 5, 7]))


@pytest.mark.parametrize("instruction", [
    "使用全部 3 对观测。不得删除任何记录，不做加权最小二乘。", "不要筛选样本。请保留所有行。",
    "Use all 3 observations from the file pairs.csv. Predictor: time. Response: price.",
    "Use time as the independent variable and price as the response. Do not predict future values.",
    "Do not exclude any rows. No weighted least squares or prediction is required.",
    "只使用普通最小二乘法拟合带截距直线。", "使用第 1 行作为表头，所有数据行都要保留。",
    "工作表中的所有数据，不加权。", "Use only ordinary least squares for the fit.",
    "Do not use weighted least squares.", "Use all records. Do not ignore row 2.",
    "第一列time为自变量，第二列price为响应变量。", "只取全部 3 对观测，禁止剔除任何行。",
])
def test_all_observations_and_explicit_negations_remain_supported(tmp_path, instruction):
    from app.guidance.model_validation.regression import check_line_fit

    (tmp_path / "pairs.csv").write_text("time,price\n1,3\n2,5\n3,7\n", encoding="utf-8")
    (tmp_path / "input_catalog.json").write_text(json.dumps({"blocks": [{"text": instruction}]}), encoding="utf-8")
    nodes = _fit_nodes("pairs.csv")
    check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit_line([1, 2, 3], [3, 5, 7]))


def test_named_chinese_columns_and_worksheet_are_checked_against_the_original(tmp_path):
    from openpyxl import Workbook
    from app.guidance.model_validation.regression import check_line_fit
    from app.guidance.provenance import SourceConfirmationRequired

    book = Workbook()
    page = book.active
    page.title = "实测 数据"
    page.append(["时间", "单价"])
    for x in range(1, 4):
        page.append([x, 2 * x + 1])
    book.save(tmp_path / "报价.xlsx")
    book.close()
    nodes = _fit_nodes("报价.xlsx")
    nodes[1].inputs = {"x": "rows.时间", "y": "rows.单价"}

    def verify(text):
        (tmp_path / "input_catalog.json").write_text(json.dumps({"blocks": [{"text": text}]}), encoding="utf-8")
        return check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit_line([1, 2, 3], [3, 5, 7]))

    source = "附件“报价.xlsx”，工作表“实测 数据”。自变量为“时间”，响应变量为“单价”。"
    assert verify(source)["slope"] == 2
    for wrong in (source.replace("实测 数据", "备份"), source.replace("单价", "销量"),
                  source.replace("时间", "单价"), "工作表 备份。", "单价 是自变量。", "工作表“实测 数据”。时间 是因变量。"):
        with pytest.raises(SourceConfirmationRequired):
            verify(wrong)


def test_moving_the_header_past_original_rows_is_not_a_fit_of_all_observations(tmp_path):
    from app.guidance.model_validation.regression import check_line_fit
    from app.guidance.provenance import SourceConfirmationRequired

    (tmp_path / "pairs.csv").write_text("time,price\n0,100\ntime,price\n1,3\n2,5\n3,7\n", encoding="utf-8")
    nodes = _fit_nodes("pairs.csv")
    nodes[0].parameters["header_row"] = 2
    fit = fit_line([1, 2, 3], [3, 5, 7])
    for text in ("第一行是表头。使用全部观测。", "Use all observations.", "使用全部观测。"):
        (tmp_path / "input_catalog.json").write_text(json.dumps({"blocks": [{"text": text}]}), encoding="utf-8")
        with pytest.raises(SourceConfirmationRequired):
            check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit)
    (tmp_path / "input_catalog.json").write_text(json.dumps({"blocks": [{"text": "第 3 行是表头。"}]}), encoding="utf-8")
    assert check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit=fit)["slope"] == 2


def test_field_cannot_cite_only_a_sibling_fit_with_the_same_number(tmp_path, monkeypatch):
    def edit_model(sub):
        second = deepcopy(sub["operators"][1])
        second.update(node_id="second_fit", outputs=["second_result"])
        sub["operators"].append(second)
        sub["final_answers"].append({
            "id": "crossed", "item": "另一组拟合的斜率", "value_ref": "second_result.named_coefficients.slope",
            "status": "evidence_verified", "evidence_ids": ["estimate"],
        })

    root = tmp_path / "run"
    terminal = _run(root, monkeypatch, edit_model, lambda fit: None)
    results = json.loads((root / "result_registry.json").read_bytes())
    assert [row["id"] for row in results["verified_results"]] == ["fit"]
    assert [row["id"] for row in results["blocked_results"]] == ["crossed"]
    assert terminal["status"] == "partial"


@pytest.mark.parametrize("include_pair", [False, True])
def test_delivery_card_shows_projected_coefficients_once(tmp_path, monkeypatch, include_pair):
    from app.services.guidance_delivery import delivery_summary

    def edit_model(sub):
        base, = sub["final_answers"]
        sub["final_answers"] = [
            {**base, "id": name, "value_ref": f"line_fit.named_coefficients.{name}"}
            for name in ("intercept", "slope")
        ]
        if include_pair:
            sub["final_answers"].append({**base, "value_ref": "line_fit.named_coefficients"})

    root = tmp_path / "run"
    terminal = _run(root, monkeypatch, edit_model, lambda fit: None)
    assert terminal["status"] == "completed"
    task = {"task_id": root.name, "work_dir": str(root), "status": terminal["status"]}
    card = " ".join(delivery_summary(task)["answers"])
    assert card.count("3.0000909091") == card.count("0.5000909091") == 1
    assert "ŷ" in card and "11 对观测" in card


@pytest.mark.parametrize("row,column", [(1_048_576, 1), (2, 16_384)])
def test_sparse_original_cannot_expand_before_range_checks(tmp_path, monkeypatch, row, column):
    from openpyxl import Workbook
    from openpyxl.worksheet._read_only import ReadOnlyWorksheet
    from app.guidance.model_validation.regression import check_line_fit

    workbook = Workbook()
    workbook.active.append(["time", "price"])
    workbook.active.cell(row, column, 1)
    workbook.save(tmp_path / "sparse.xlsx")

    def avoid_expansion(*args, **kwargs):
        pytest.fail("attempted to expand oversized worksheet before checking its dimensions")

    monkeypatch.setattr(ReadOnlyWorksheet, "iter_rows", avoid_expansion)
    nodes = _fit_nodes("sparse.xlsx")
    with pytest.raises(ValueError, match="dimensions"):
        check_line_fit(root=tmp_path, nodes=nodes, node=nodes[1], fit={})
