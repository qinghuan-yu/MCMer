"""Scientific expressions are reviewed data. The engine and the scalar replay must agree."""
import math
import re

import pytest

from app.guidance.operator_catalog import build_default_operator_registry, compilation_registry

OP = "science.numpy_steps"
FORMULA_CATALOG = "81337c106c5663f5b5be5b1a8e8512ec95c7899c8847e972d5bcb56647b9d981"
COLUMNS = dict(t=[0, 1, 3, 6], u=[2, 4, 3, 2], i=[1, 1, 2, 2])
CODE = """power = u * i
energy_J = np.trapezoid(power, t)
charge_C = np.trapezoid(i, t)
peak_W = np.max(power)
avg_W = energy_J / (np.max(t) - np.min(t))"""
OUTPUTS = ["energy_J", "charge_C", "peak_W", "avg_W"]


def calculate(code=CODE, columns=None, outputs=None):
    operator = build_default_operator_registry().runtime(OP)
    assert operator is not None
    result = operator.invoke(inputs={"table": columns or COLUMNS},
                             parameters={"code": code, "outputs": OUTPUTS if outputs is None else outputs},
                             random_seed=None, work_dir=None)
    operator.validate_outputs(result)
    return result["calculation"]


def test_registered_numpy_computation_is_source_traceable_and_supports_the_previous_catalog():
    assert compilation_registry(FORMULA_CATALOG).contract_sha256() == FORMULA_CATALOG
    value = calculate()
    assert value["kind"] == "numpy_steps" and value["columns"] == COLUMNS
    assert value["outputs"] == OUTPUTS
    assert [step["value"] for step in value["steps"]] == [[2, 4, 6, 4], 28, 10, 6, 28/6]
    assert value["steps"][0] == dict(name="power", expression="u * i", inputs=["u", "i"], value=[2, 4, 6, 4])
    assert value["steps"][-1]["inputs"] == ["energy_J", "t"]


@pytest.mark.parametrize("expression, answer", [
    ("np.mean(u)", 2.75), ("np.median(u)", 2.5), ("np.std(u)", math.sqrt(11/16)), ("np.var(u)", 11/16),
    ("np.sum(u)", 11), ("np.min(u)", 2), ("np.max(u)", 4),
    ("np.diff(u)", [2, -1, -1]), ("np.cumsum(u)", [2, 6, 9, 11]),
    ("np.sqrt(u**2)", [2, 4, 3, 2]), ("np.abs(-u)", [2, 4, 3, 2]),
    ("np.exp(np.log(u))", [2, 4, 3, 2]), ("np.sin(np.pi*u/2) + np.cos(np.pi*u)", [1, 1, -2, 1]),
    ("np.dot(t, u)", 25), ("np.linalg.norm(u)", math.sqrt(33)),
    ("np.gradient(t**2,t)", [1, 2, 6, 9]),
    ("np.trapezoid(u, t)", 17.5),
    ("scipy.integrate.cumulative_trapezoid(u, t)", [3, 10, 17.5]),
    ("np.percentile(u, 75)", 3.25), ("np.maximum(u,3)", [3, 4, 3, 3]),
    ("np.minimum(u, 3)", [2, 3, 3, 2]), ("np.log10(u/2)", [0, math.log10(2), math.log10(1.5), 0]),
])
def test_numpy_steps_match_python_math_replay(expression, answer):
    from app.guidance.model_validation.science import verify_steps
    columns = {k: COLUMNS[k] for k in re.findall(r"\b[ut]\b", expression)}
    code = "out = " + expression
    value = calculate(code, columns, ["out"])
    assert value["steps"][0]["value"] == pytest.approx(answer)
    assert verify_steps(columns, code, ["out"], value)["step_count"] == 1


@pytest.mark.parametrize("code", [
    "import os", "x = __import__('os')", "x = open('stolen')", "x = u.__class__", "x = np.load('file')",
    "x = np.mean.__call__(u)", "x = np.mean(u, out=u)", "x = np.mean(u, t)", "x = np.ones(1000000000)",
    "x = np.random.rand(3)", "x = u[0]", "x = [v for v in u]", "x = (lambda: u)()", "x = np", "x = t",
    "x = 42", "x = 1e-500*u", "x = 1e500*u", "x = True*u", "x = (u > 1)", "x = np.mean(u); y = x",
    "x = u # comment", "x = u\\\n+ u", "x = u**u", "x = u**999", "x = u**-2", "x = u**0",
    "x = u+1\nx = u+2", "u = u+1", "np = u+1", "x = u+1\nz = u*2", "x = a+1\na = u+1",
    "x = u + " + "1+"*60 + "1", "x = u.u", "x = u, u", "x = 0x42*u", "x = u*1j",
    "x = u * 'x'", "x = u*1_000", "x = np.array(u)", "x = np.ｍean(u)", "x = np.sqrt(u) or u",
    "x = +u" + "\n" + "\n".join(f"s{i} = u+1" for i in range(25)),
])
def test_no_imports_unapproved_syntax_constant_answers_or_dead_steps(code):
    with pytest.raises(ValueError):
        calculate(code, {"u": [1, 2]}, ["x"])


@pytest.mark.parametrize("code, columns, outputs", [
    ("r = u+1", {"u": [1, 2]}, []), ("r = u+1", {"u": [1, 2]}, ["r", "r"]),
    ("r = u+1", {"u": [1, 2]}, ["u"]), ("r = u+1", {"u": [1, 2], "t": [1, 2]}, ["r"]),
    ("r = np.trapezoid(u,t)", dict(u=[1, 2], t=[0, 0]), ["r"]),
    ("r = np.gradient(u,t)", dict(u=[1, 2], t=[1, 0]), ["r"]),
    ("r = np.sqrt(u)", {"u": [-1, 1]}, ["r"]), ("r = np.log(u)", {"u": [1, 0]}, ["r"]),
    ("r = np.percentile(u,102)", {"u": [1, 2]}, ["r"]),
    ("r = np.diff(u)+u", {"u": [1, 2]}, ["r"]), ("r = u/0", {"u": [1, 2]}, ["r"]),
    ("r = np.diff(np.diff(u))", {"u": [1, 2]}, ["r"]), ("r = u*1e-100", {"u": [1e-300, 1]}, ["r"]),
    ("r = u**8", {"u": [1e100, 2]}, ["r"]), ("r = u+1", {"u": [True, 2]}, ["r"]),
    ("r = u+1", {"u": [1, float("inf")]}, ["r"]), ("r = u+1", {"u": ["", 1]}, ["r"]),
    ("r = u+1", {"u": [1]*1001}, ["r"]), ("r = np.sum(u+v)", {"u": [1, 2], "v": [1, 2, 3]}, ["r"]),
])
def test_invalid_shapes_coordinates_domains_and_data_stop(code, columns, outputs):
    with pytest.raises(ValueError):
        calculate(code, columns, outputs)


@pytest.mark.parametrize("where", [
    "source", "inputs", "expression", "name", "order", "short", "extra", "outputs", "shape", "summary",
    "missing", "vector", "nan", "boolean", "integer type", "very small",
])
def test_scalar_replay_rejects_changed_columns_steps_vectors_and_magnitudes(where):
    from app.guidance.model_validation.science import verify_steps

    columns = {"u": [1e-15, 2e-15, 3e-15]}
    code = "p = u*2\nr = np.mean(p)"
    result = calculate(code, columns, ["r"])
    vector, final = result["steps"]
    verify_steps(columns, code, ["r"], result)
    if where == "source":
        result["columns"]["u"][0] = 1.1e-15
    elif where == "inputs":
        final["inputs"] = ["u"]
    elif where == "expression":
        final["expression"] = "np.sum(p)"
    elif where == "name":
        vector["name"] = "u"
    elif where == "order":
        result["steps"].reverse()
    elif where == "short":
        vector["value"].pop()
    elif where == "extra":
        result["claim"] = 5
    elif where == "outputs":
        result["outputs"] = ["p"]
    elif where == "shape":
        final["value"] = [final["value"]]
    elif where == "summary":
        final["value"] = 6e-15
    elif where == "missing":
        del vector["value"]
    elif where == "vector":
        vector["value"][1] = 7e-15
    elif where == "nan":
        final["value"] = float("nan")
    elif where == "boolean":
        final["value"] = False
    elif where == "integer type":
        final["value"] = "4e-15"
    else:
        final["value"] = 0
    with pytest.raises(ValueError):
        verify_steps(columns, code, ["r"], result)


@pytest.mark.parametrize("code, values", [
    ("x = (u + 1e16) - 1e16", [1, 2, 3]),
    ("x = (u + 1e100) - 1e100", [1e-50, 2e-50, 3e-50]),
    ("x = np.std(u)", [1000000000000, 1000000000000.001, 1000000000000.002]),
    ("x = np.diff(u)", [1e12, 1e12+0.001, 1e12+0.002]),
    ("m = np.mean(u)\nx = u-m", [0.1, 0.2, 0.3]),
])
def test_replay_does_not_share_float64_cancellation_with_numpy(code, values):
    from app.guidance.model_validation.science import verify_steps

    cols = {"u": values}
    computed = calculate(code, cols, ["x"])
    with pytest.raises(ValueError, match="复算|量级|精度"):
        verify_steps(cols, code, ["x"], computed)


def test_random_irregular_series_keep_physical_integrals_after_unit_changes():
    from fractions import Fraction
    from itertools import accumulate
    from random import Random

    from app.guidance.model_validation.science import verify_steps

    code = """p = u*i
e = np.trapezoid(p,t)
a = scipy.integrate.cumulative_trapezoid(p,t)
m = np.mean(p)
s = np.dot(u,i)
q = np.percentile(p,75)"""
    outputs = ["e", "a", "m", "s", "q"]
    for seed in range(100):
        rng = Random(seed)
        n = rng.randrange(3, 100) if seed else 1000
        time = list(accumulate(rng.randrange(1, 10) for _ in range(n)))
        voltage = [rng.randrange(1, 5000) for _ in time]
        current = [rng.randrange(1, 150) for _ in time]
        products = [a*b for a, b in zip(voltage, current, strict=True)]
        exact = list(accumulate(Fraction((time[j]-time[j-1])*(products[j]+products[j-1]), 2) for j in range(1, n)))
        for scale in [1e-15, 1, 1e12]:
            columns = {"t": time, "u": voltage, "i": [v*scale for v in current]}
            result = calculate(code, columns, outputs)
            verified = verify_steps(columns, code, outputs, result)
            assert verified["values_checked"] == 2*n+3
            assert verified["outputs"]["e"] / scale == pytest.approx(float(exact[-1]), rel=1e-12, abs=0)
            for j, value in enumerate(result["steps"][2]["value"]):
                assert abs(value/scale/float(exact[j])-1) < 1e-12
