"""The same registered operator must honor changed formulas, raw series and sampling times."""
import math

import pytest

from app.guidance.operator_catalog import build_default_operator_registry, compilation_registry

OP = "regression.additive_formula"


def fit(x, y, equations, **options):
    op = build_default_operator_registry().runtime(OP)
    assert op is not None, "a reviewed additive formula must be a registered computation"
    return op.invoke(inputs={"x": x, "y": y}, parameters={"equations": equations, **options},
                     work_dir=None, random_seed=None)["fit"]


@pytest.mark.parametrize("turn,slope", [(3, 1.5), (6, 4.0)])
def test_supplied_formula_is_solved_on_every_row_with_reestimated_turn(turn, slope):
    xs = list(range(10))
    ys = [7+slope*i-2*max(i-turn, 0) for i in xs]
    result = fit(xs, ys, "第一项 = 2 + 0.4*t\n第二项 = a + b*t + c*max(t-k, 0)",
                 grid="1:8", points="2,7")
    assert result["kind"] == "additive_formula"
    assert result["parameters"] == pytest.approx(dict(a=5, b=slope-.4, c=-2))
    assert result["selected"] == turn
    assert len(result["scores"]) == 8 and result["rank"] == 3
    assert result["metrics"]["rmse"] < 1e-10
    assert result["metrics"]["mae"] < 1e-10
    assert result["baseline_metrics"]["rmse"] > 0
    assert result["predicted"] == pytest.approx(ys)
    assert result["components"]["第一项"] == pytest.approx([2+.4*i for i in xs])
    assert result["points"][1]["values"] == pytest.approx({"第一项": 4.8, "第二项": ys[7]-4.8})


def test_known_delays_change_observation_equation_but_not_requested_source_times():
    xs = list(range(24))
    y = [10 + 2*(i-1) + (3 if i % 6 in {2, 3} else 0) for i in xs]
    result = fit(xs, y, "上游@1 = 10 + m*t\n周期 = h*pulse(t,2,2,6)", points="2,12")
    assert result["parameters"] == pytest.approx({"m": 2, "h": 3})
    assert result["predicted"][2] == pytest.approx(15)
    assert result["components"]["上游"][2] == pytest.approx(12)
    assert result["points"][0]["values"] == pytest.approx({"上游": 14, "周期": 3})
    assert result["points"][0]["x"] == 2


def test_known_equations_are_evaluated_without_inventing_an_intercept():
    f = fit([0, 1, 2, 3], [3, 5, 11, 20], "已标定 = 3+2*t^2", points="1.5")
    assert f["parameters"] == {} and f["selected"] is None
    assert f["points"][0]["values"] == {"已标定": 7.5}
    assert f["metrics"]["rmse"] == .5
    assert f["residuals"] == [0, 0, 0, -1]


def test_different_field_and_noninteger_grid():
    t = list(range(12))
    signal = [5*math.exp(-.4*r)+.2*math.sin(2*math.pi*r/4) for r in t]
    fit1 = fit(t, signal, "冷却 = a*exp(-k*t)\n干扰 = b*sin(2*pi*t/4)", grid="0.1,0.4,0.7")
    assert fit1["selected"] == .4
    assert fit1["parameters"] == pytest.approx({"a": 5, "b": .2})


def test_insufficient_identification_and_tied_candidates_do_not_produce_unique_answers():
    xs = list(range(8))
    with pytest.raises(ValueError, match="唯一|辨识|秩"):
        fit(xs, xs, "甲=a+b*t\n乙=c+d*t")
    with pytest.raises(ValueError, match="并列|区分|唯一"):
        fit(xs, xs, "响应=a+b*t+c*max(t-k,0)", grid="2:5")


@pytest.mark.parametrize("equations,other", [
    ("a=p*q*t", {}), ("a=exp(p*t)", {}), ("a=1/(p+t)", {}),
    ("a=p*t\nb=a*t", {}), ("a=log(t-2)", {}), ("a=t^99999", {}),
    ("a=__import__('os')", {}), ("a=t.__class__", {}), ("a=t[0]", {}),
    ("a=lambda: t", {}), ("a=1/0", {}), ("a=t\n a=1", {}),
    ("a@-1=t", {}), ("a=t*k", {}), ("a=t", {"grid": "1:5"}),
    ("a=t*k", {"grid": "1:9999999999"}), ("a=t*k", {"grid": "1,1"}),
    ("a=t", {"points": "0,12"}), ("a@1=t", {"points": "3"}),
    ("a=pulse(t,2,4,3)", {}), ("a=t+1e350", {}),
])
def test_unsafe_unidentified_or_out_of_domain_plans_are_rejected(equations, other):
    with pytest.raises(ValueError):
        fit([0, 1, 2, 3], [1, 3, 7, 13], equations, **other)


def test_parameter_limits_change_the_optimum_instead_of_clipping_an_unconstrained_fit():
    # min ||a + bt - 3t||² with b<=1 has a=3, whereas clipping b leaves a=0.
    result = fit([0, 1, 2, 3], [0, 3, 6, 9], "趋势=a+b*t", bounds="0<=b<=1, a>=0")
    assert result["parameters"] == pytest.approx(dict(a=3, b=1))
    assert result["metrics"]["rmse"] == pytest.approx(math.sqrt(5))
    assert result["predicted"] == pytest.approx([3, 4, 5, 6])


@pytest.mark.parametrize("bounds", ["r<=1", "a<1", "a=nan", "3<=b<=2", "a>=0,a>=1", "a<=b"])
def test_invalid_or_dropped_constraints_are_not_permitted(bounds):
    with pytest.raises(ValueError, match="界|限制"):
        fit([0, 1, 2, 3], [0, 3, 6, 9], "趋势=a+b*t", bounds=bounds)


def test_sampled_window_and_shifted_power():
    result = fit([0, 1, 2, 3], [0, 2, 8, 0], "信号 = a*t^2*window(t,1,3)")
    assert result["parameters"]["a"] == pytest.approx(2)


@pytest.mark.parametrize("invalid", ["1e-500", "0x10", "1_000", "1+2j", "1/0", "."])
def test_invalid_literal_is_not_silently_converted(invalid):
    with pytest.raises(ValueError):
        fit([0, 1], [0, 1], "输出=" + invalid)


def test_previous_contract_recompiles_without_the_new_operator():
    archived = compilation_registry("dc2117cdbd5d9db0f7a1fc0360745820f24f9a1edf94d3e87b3c397a68adf8d1")
    assert archived.get(OP) is None and archived.get("regression.basis_least_squares")
