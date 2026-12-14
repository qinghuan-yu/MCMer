"""六面截断：含水平穿插、全并列、闭区间下包络以及独立枚举对照。"""
import json
from copy import deepcopy
from fractions import Fraction

import pytest
from pydantic import ValidationError

from app.guidance.operator_catalog import build_default_operator_registry
from scripts.public_trials import CASES, REFERENCES


PARAMETERS = {
    "stock": [10, 14.5, 19], "target": [3, 2, 4], "offsets": [6, 7, 9], "vertical_unit_cost": 1,
    "scenarios": [{"r": 1, "e": 0}, {"r": 1.5, "e": 0}, {"r": 8, "e": 0}, {"r": 1.5, "e": [2, 15]}],
}
REFERENCE = json.loads((REFERENCES / "cutting.json").read_bytes())


def solve(root, **overrides):
    runtime = build_default_operator_registry().runtime("optimization.cuboid_cut_sequence")
    assert runtime is not None, "no registered six-face sequencing solver"
    return runtime.invoke(inputs={}, parameters={**PARAMETERS, **overrides}, work_dir=root, random_seed=None)["solution"]


def test_public_points_all_ties_and_strict_greedy_counterexample(tmp_path):
    result = solve(tmp_path)
    assert result["order_count"] == REFERENCE["permutations"] == 720
    assert list(map(Fraction, result["thickness"])) == [6, 1, 7, Fraction(11, 2), 9, 6]
    for scenario, expected in zip(result["scenarios"][:3], REFERENCE["points"], strict=True):
        assert scenario["r"] == expected["r"]
        assert scenario["range"] == ["0", "0"]
        assert scenario["minimum_at_start"] == expected["cost"]
        assert sorted(o for part in scenario["optimal"] for o in part["orders"]) == expected["orders"]
    third = result["scenarios"][2]
    assert third["greedy"]["best"] == REFERENCE["points"][2]["best_greedy"]
    assert Fraction(third["greedy"]["best"]) > Fraction(third["minimum_at_start"])


def test_closed_envelope_includes_every_tie_and_no_dominated_plans(tmp_path):
    scenario = solve(tmp_path)["scenarios"][-1]
    expected = REFERENCE["interval"]
    assert scenario["range"] == ["2", "15"]
    assert scenario["r"] == expected["r"]
    assert {str(g["switches"]): g["base"] for g in scenario["by_switches"]} == expected["best_intercept_by_switches"]
    assert scenario["optimal"] == [
        {"range": ["2", "5/2"], "base": "875/2", "switches": 3, "orders": expected["before"]},
        {"range": ["5/2", "15"], "base": "885/2", "switches": 1, "orders": expected["after"]},
    ]
    assert scenario["ties"] == [{"e": "5/2", "cost": "445", "orders": sorted(expected["at"])}]


def test_symmetric_block_same_direction_across_horizontal_and_every_order_optimal(tmp_path):
    example = solve(tmp_path, stock=[3]*3, target=[1]*3, offsets=[1]*3, scenarios=[{"r": 1, "e": [0, 1]}])
    group, = example["scenarios"]
    assert group["minimum_at_start"] == "26"
    assert sorted((g["switches"], len(g["orders"])) for g in group["optimal"]) == [(1, 240), (2, 240), (3, 240)]
    assert len(group["ties"][0]["orders"]) == 720
    assert group["ties"][0]["e"] == "0"
    solutions = {s: g["switches"] for g in group["optimal"] for s in g["orders"]}
    assert solutions["LDFURB"] == 3 and solutions["LDRFUB"] == 1


@pytest.mark.parametrize("changes", [
    {"offsets": [0, 7, 9]}, {"offsets": [7, 7, 9]}, {"target": [3, -2, 4]},
    {"vertical_unit_cost": 0}, {"stock": [True, 2, 3]}, {"scenarios": []},
    {"scenarios": [{"r": 0, "e": 0}]}, {"scenarios": [{"r": 1, "e": -1}]},
    {"scenarios": [{"r": 1, "e": [4, 3]}]}, {"scenarios": [{"r": 1, "e": [0, 2, 4]}]},
    {"scenarios": [{"r": 1, "e": [False, 2]}]}, {"scenarios": [{"r": 1, "e": float("inf")}]},
])
def test_invalid_geometry_or_charges_fail_before_solving(tmp_path, changes):
    with pytest.raises(ValidationError):
        solve(tmp_path, **changes)


def test_independent_oracle_checks_all_720_permutations_for_different_geometry_and_charges(tmp_path):
    from app.guidance.model_validation.cuboid import check_all_sequences

    for params in [PARAMETERS,
                   dict(stock=[3, 3, 3], target=[1, 1, 1], offsets=[1, 1, 1], vertical_unit_cost=1,
                        scenarios=[{"r": 1, "e": [0, 100]}, {"r": 1, "e": 1}]),
                   dict(stock=[8.5, 8, 9], target=[1, 2, 1], offsets=[2.75, 1, 3], vertical_unit_cost=0.35,
                        scenarios=[{"r": 0.45, "e": [0, 0.1]}, {"r": 1.5, "e": [0, 1000]}])]:
        check_all_sequences(params, solve(tmp_path, **params))


def test_false_certificates_fail_even_when_the_first_cost_and_order_match(tmp_path):
    from app.guidance.model_validation.cuboid import check_all_sequences

    solution = solve(tmp_path)
    for mutate in (
        lambda s: s["scenarios"][-1]["optimal"][0]["orders"].pop(),
        lambda s: s["scenarios"][-1]["ties"][0]["orders"].pop(),
        lambda s: s["scenarios"][-1]["optimal"][-1].update(switches=0),
        lambda s: s["scenarios"][-1]["optimal"][-1].update(range=["2.51", "15"]),
        lambda s: s["scenarios"][-1]["by_switches"][1].update(base="0"),
        lambda s: s["scenarios"][2]["greedy"].update(best="540.5"),
        lambda s: s["scenarios"][2].update(zero_cost_order="FLBRDU"),
        lambda s: s.update(order_count=360),
        lambda s: s["scenarios"].pop(),
        lambda s: s["scenarios"][0]["optimal"][0].update(switches=True),
    ):
        wrong = deepcopy(solution)
        mutate(wrong)
        with pytest.raises(ValueError):
            check_all_sequences(PARAMETERS, wrong)


@pytest.mark.parametrize("old,new", [
    ("14.5", "14.4"), ("6、7、9", "7、6、9"), ("平方厘米 1 元", "平方厘米 5 元"),
    ("e <= 15", "e <= 14.5"), ("r = 8", "r = 80"), ("r = 1，e = 0", "r = 1，e = 1"),
    ("2 <= e", "2 < e"), ("不管它们之间是否穿插水平切割", "穿插水平切割后不再收取费用"),
    ("不平行时", "平行时"), ("底面是事先指定的", "底面可以任意选取"), ("长、宽、高", "宽、长、高"),
    ("r 倍", "两倍"), ("以下 4 组", "以下 5 组"), ("正面、底面", "后面、底面"),
    ("单位均为厘米", "单位均为毫米"), ("单位均为厘米", "尺寸单位另定"),
    ("额外费用 e", "额外费用 e 的两倍"), ("额外费用 e", "额外费用 e+1"),
    ("费用最少。", "费用最多。"), ("6 次截断切割", "5 次截断切割"),
    ("r = 8，e = 0", "r = 8，e = 0.0 + 2"),
    ("并进行讨论。", "并进行讨论。加工时先切左面。"),
    ("并进行讨论。", "并进行讨论。底刀要排在右面之后。"),
    ("并进行讨论。", "并进行讨论。每次另收 10 元。"),
    ("并进行讨论。", "并进行讨论。e 仅取整数。"),
    ("并进行讨论。", "并进行讨论。换向次数不超过两次。"),
])
def test_source_must_prove_the_dimensions_axis_convention_price_and_every_scenario(old, new):
    from app.guidance.model_validation.cuboid import check_statement

    original = (CASES / "cutting/question.txt").read_text(encoding="utf-8")
    check_statement(original, PARAMETERS)
    assert old in original
    with pytest.raises(ValueError):
        check_statement(original.replace(old, new), PARAMETERS)


def test_source_accepts_other_dimensions_and_charges_but_not_extra_or_omitted_cases():
    from app.guidance.model_validation.cuboid import check_statement

    text = (CASES / "cutting/question.txt").read_text(encoding="utf-8")
    text = text.replace("10、14.5、19", "12、18、20").replace("2 <= e <= 15", "1.75 ≤ e ≤ 35")
    params = {**deepcopy(PARAMETERS), "stock": [12, 18, 20]}
    params["scenarios"][-1]["e"] = [1.75, 35]
    check_statement(text, params)
    with pytest.raises(ValueError):
        check_statement(text, {**params, "scenarios": params["scenarios"][:3]})
    with pytest.raises(ValueError):
        check_statement(text + "\nr=15, e=0", params)
    with pytest.raises(ValueError):
        check_statement(text + "\n附加约束：必须先切底面。", params)
