"""Straight-line answers must agree on the source rows, residuals and requested outputs."""
from copy import deepcopy
import json

import numpy as np
import pytest
from scipy import linalg

from app.guidance.model_validation.regression import check_line_fit
from test_linear_regression_evidence import fit_line
from test_solution_node_verification import _fit_nodes, _run


def source_fit(root, x, y):
    data = root / "pairs.csv"
    data.write_text("time,price\n" + "".join(f"{u},{v}\n" for u, v in zip(x, y, strict=True)), encoding="utf-8")
    nodes = _fit_nodes(data.name)
    return {"root": root, "nodes": nodes, "node": nodes[1], "fit": fit_line(x, y)}


@pytest.mark.parametrize("defect", ["slope", "disagree", "max_error", "baseline", "endpoints", "tiny_residuals"])
def test_a_plausible_fit_with_inconsistent_reporting_is_rejected(tmp_path, defect):
    args = source_fit(tmp_path, [10**9 + i for i in range(4)], [1, 2, 3, 4])
    fit = args["fit"]
    check_line_fit(**args)
    if defect == "slope":
        fit["named_coefficients"]["slope"] = fit["coefficients"][1] = 1.000000001
    if defect == "disagree":
        fit["coefficients"][0] += 1.0
    if defect == "max_error":
        fit["metrics"]["max_abs_residual"] = 73.0
    if defect == "baseline":
        fit["baseline_metrics"]["max_abs_residual"] = 0.5
    if defect == "endpoints":
        fit["extreme_inputs"]["predicted"].reverse()
    if defect == "tiny_residuals":
        fit["residuals"] = [1e-9] * 4
    with pytest.raises(ValueError, match="coefficients|maximum|endpoint|residual"):
        check_line_fit(**args)


@pytest.mark.parametrize("defect", ["only_slope", "only_intercept", "two_fits", "swapped", "no_value"])
def test_requested_pair_must_come_from_one_fit_and_remain_labelled(tmp_path, monkeypatch, defect):
    def submit(part):
        base, = part["final_answers"]
        part["final_answers"] = [
            {**base, "id": label, "item": label, "value_ref": "line_fit.named_coefficients." + label}
            for label in ("intercept", "slope")
        ]
        first, second = part["final_answers"]
        if defect in {"only_slope", "only_intercept"}:
            part["final_answers"] = [first if defect == "only_intercept" else second]
        if defect == "swapped":
            first["value_ref"], second["value_ref"] = second["value_ref"], first["value_ref"]
        if defect == "two_fits":
            other = deepcopy(part["operators"][1])
            other.update(node_id="separate", outputs=["different"])
            part["operators"].append(other)
            second.update(value_ref="different.named_coefficients.slope", evidence_ids=["separate"])
        if defect == "no_value":
            part["final_answers"] = [{**base, "id": "size", "value_ref": "line_fit.rank"}]

    root = tmp_path / "run"
    terminal = _run(root, monkeypatch, submit, lambda fit: None)
    assert terminal["status"] != "completed"
    registry = json.loads((root / "result_registry.json").read_bytes())
    assert not registry["verified_results"]
    assert "截距" in str(registry["blocked_results"]) and "斜率" in str(registry["blocked_results"])


def test_declared_decimals_must_survive_float_conversion(tmp_path):
    args = source_fit(tmp_path, [1, 2, 3], [1, 3, 5])
    (tmp_path / "pairs.csv").write_text("time,price\n1,1\n2,3.0000000000000000001\n3,5\n", encoding="utf-8")
    with pytest.raises(ValueError, match="original|observed|precision"):
        check_line_fit(**args)


def test_compare_to_qr_and_svd_and_response_translation(tmp_path):
    # linalg.lstsq is an independent check here. Production uses registered
    # arithmetic on the selected columns and a separate exact centered fit.
    rng = np.random.default_rng(361345)
    for n in (2, 3, 7, 36, 50, 150, 1000):
        x = rng.permutation(n) - n // 2
        y = 3 * x + rng.integers(-5, 6, n)
        design = np.column_stack([np.ones(n), x])
        args = source_fit(tmp_path, x, y)
        coeff = check_line_fit(**args)
        exact = np.array([float(coeff[k]) for k in ("intercept", "slope")])
        for method in ("gelsy", "gelsd"):
            ref, _, rank, _ = linalg.lstsq(design, y, lapack_driver=method)
            assert rank == 2
            np.testing.assert_allclose(exact, ref, atol=1e-10, rtol=1e-12)
            np.testing.assert_allclose(args["fit"]["residuals"], y - design @ ref, atol=1e-9, rtol=1e-10)
        shifted = check_line_fit(**source_fit(tmp_path, x + 17, y + 100))
        assert shifted["slope"] == coeff["slope"]
        assert shifted["intercept"] == coeff["intercept"] + 100 - 17 * coeff["slope"]
