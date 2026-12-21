"""Regression checks on signed residuals, measurement units and active constraints."""
from copy import deepcopy

import numpy as np
import pytest

from app.guidance.formula import parse_formula
from app.guidance.model_validation.formula import _verify_numbers
from test_formula_calculation import fit


def compute(xs, ys, equations, **kwargs):
    spec = parse_formula(equations, **kwargs)
    result = fit(xs, ys, equations, **kwargs)

    def verify(value):
        return _verify_numbers(spec, np.asarray(xs, dtype=float), np.asarray(ys, dtype=float), value)

    return result, verify


@pytest.mark.parametrize("field", [
    ("components", "电流", 2), ("predicted", 1), ("residuals", 1), ("points", 0, "values", "电流"),
    ("parameters", "b"), ("metrics", "mae"), ("metrics", "rmse"), ("metrics", "max_abs_residual"),
    ("scores", 0, "rmse"), ("scores", 1, "rmse"), ("baseline_metrics", "rmse"),
])
def test_material_change_to_a_picoamp_signal_is_not_rounded_away(field):
    xs = list(range(6))
    ys = [i * 1e-12 for i in (1, 3, 5, 4, 3, 2)]
    original, verify = compute(xs, ys, "电流=a+b*t+c*max(t-k,0)", grid="1:3", points="1,3")
    assert verify(original)["selected"] == 2
    value = deepcopy(original)
    target = value
    for key in field[:-1]:
        target = target[key]
    target[field[-1]] += 2e-12
    with pytest.raises(ValueError):
        verify(value)


@pytest.mark.parametrize("unit", [1e-12, 1., 1e5])
def test_constrained_recalculation_at_a_zero_boundary_is_invariant_to_units(unit):
    xs = list(range(6))
    ys = [unit * (4 - .1*i) for i in xs]
    original, verify = compute(xs, ys, "响应=a+b*t", bounds="b>=0")
    np.testing.assert_allclose(original["parameters"]["a"], 3.75*unit, rtol=1e-12, atol=0)
    assert original["parameters"]["b"] == 0
    checked = verify(original)
    np.testing.assert_allclose(checked["parameters"]["a"], 3.75*unit, rtol=1e-12, atol=0)
    assert checked["parameters"]["b"] == 0


def test_a_tiny_excluded_slope_is_not_admitted_at_the_boundary():
    original, verify = compute(list(range(6)), [4, 3.9, 3.8, 3.7, 3.6, 3.5], "响应=a+b*t", bounds="b>=0")
    verify(original)
    original["parameters"]["b"] = -1e-12
    with pytest.raises(ValueError):
        verify(original)


def test_bounded_fit_must_not_choose_a_different_active_set_in_smaller_units():
    # At a=1/9, b=c=0, the residual is orthogonal to the constant. The directional
    # derivatives of squared error along b and c are positive. Full rank gives uniqueness.
    base = np.array([0, -2, 0, 3, 4, -3, 1, -3, 1])
    xs = np.arange(9)
    assert base.sum() == 1 and all(9*base@(xs**p) < sum(xs**p) for p in (1, 2))
    for unit in (1., 1e-15, 1e9):
        result, verify = compute(xs.tolist(), (unit*base).tolist(), "信号=a+b*t+c*t^2", bounds="a>=0,b>=0,c>=0")
        assert result["parameters"]["a"]/unit == pytest.approx(1/9)
        assert result["parameters"]["b"] == result["parameters"]["c"] == 0
        assert verify(result)["parameters"]["a"]/unit == pytest.approx(1/9)


def test_a_decimal_upper_limit_is_preserved_when_unscaling_the_solution():
    result, verify = compute(list(range(4)), [0, 10, 20, 30], "趋势=a+b*t", bounds="b<=1.1")
    assert result["parameters"]["b"] == 1.1
    assert verify(result)["parameters"]["b"] == 1.1


@pytest.mark.parametrize("field", [("residuals", 1), ("metrics", "rmse"), ("metrics", "mae")])
def test_residuals_and_metrics_cannot_be_changed_independently_of_the_stored_predictions(field):
    xs = list(range(6))
    original, verify = compute(xs, [1, 3, 5, 7, 9, 11], "观测=a+b*t")
    verify(original)
    original[field[0]][field[1]] += 1e-11
    with pytest.raises(ValueError):
        verify(original)


@pytest.mark.parametrize("field", [("scores", 0, "rmse"), ("baseline_metrics", "max_abs_residual")])
def test_uncertainty_in_a_large_coefficient_does_not_relax_error_checks(field):
    original, verify = compute(list(range(6)), [1, 3, 5, 4, 3, 2],
                               "观测=1e-12*(a+b*t+c*max(t-k,0))", grid="1:3")
    assert verify(original)["selected"] == 2
    target = original
    for key in field[:-1]:
        target = target[key]
    target[field[-1]] += .5
    with pytest.raises(ValueError):
        verify(original)


def test_fixed_tiny_component_cannot_hide_behind_a_large_total():
    original, verify = compute([0, 1, 2], [1e6]*3, "背景=1e6\n微弱=1e-12*t", points="1")
    verify(original)
    original["points"][0]["values"]["微弱"] = 0.
    with pytest.raises(ValueError):
        verify(original)


def test_nonnegative_quadratic_optima_are_stable_over_three_units():
    # Check the KKT conditions against the original (unscaled) columns. There
    # are 400 distinct series. Changing the unit does not add another sample.
    for seed in range(400):
        rng = np.random.default_rng(seed)
        n = int(rng.integers(5, 31))
        y = rng.integers(-7, 7, n).astype(float)
        t = np.arange(n, dtype=float)
        matrix = np.column_stack([np.ones(n), t, t*t])
        fits = []
        for unit in (1e-15, 1., 1e8):
            original, verify = compute(t.tolist(), (y*unit).tolist(), "响应=a+b*t+c*t^2", bounds="a>=0,b>=0,c>=0",
                                       points="0.5")
            verify(original)
            params = np.array([original["parameters"][key] for key in "abc"])/unit
            grad = matrix.T@(matrix@params-y)
            assert min(params) >= 0
            assert np.all(np.where(params == 0, grad >= -1e-6, abs(grad) < 1e-6)), (seed, unit, grad)
            fits.append(params)
        assert np.max(np.ptp(fits, axis=0)) < 1e-10, seed
