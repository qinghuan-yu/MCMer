from fractions import Fraction

import pytest

from app.guidance.model_validation.milp import milp_bounds
from test_guidance_model_validators import _milp_evidence


def test_missing_upper_bounds_are_proven_from_inequalities_with_negative_coefficients():
    from app.guidance.model_validation.integer_proof import enumerate_optimum

    model = _milp_evidence()["compiled_model"]
    model.update(upper_bounds=[None, None], objective_sense="maximize", objective=[0, 0.3],
                 matrix=[[-1, 1], [3, 2], [2, 3]], constraint_lower=[None]*3, constraint_upper=[1, 12, 12])
    proof = enumerate_optimum(model)
    assert proof.candidate_count == 25
    assert proof.feasible_count == 11 and proof.optimal_count == 2
    assert proof.optimal_points == ((1, 2), (2, 2))
    assert proof.objective == Fraction(3, 5)
    assert proof.example in {(1, 2), (2, 2)}


def test_many_ties_are_counted_without_implying_that_a_sample_is_complete():
    from app.guidance.model_validation.integer_proof import enumerate_optimum

    model = _milp_evidence()["compiled_model"]
    model.update(upper_bounds=[5, 1000], objective=[2, 0], matrix=[[1, 0]])
    proof = enumerate_optimum(model)
    assert proof.optimal_count == 1001
    assert proof.optimal_points == ()


def test_milp_and_its_baseline_share_a_long_lived_solver_thread_across_requests(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import current_thread
    from types import SimpleNamespace
    from app.guidance.operator_runtimes import milp

    threads = []

    def trace(**kwargs):
        threads.append(current_thread())
        return SimpleNamespace(x=[3., 0.], status=0, success=True, message="optimal",
                               mip_gap=0.0, mip_dual_bound=6.0)

    monkeypatch.setattr(milp, "milp", trace)
    for _ in range(3):
        # TestClient and worker restarts may retire the request thread immediately.
        with ThreadPoolExecutor(max_workers=1) as request:
            output = request.submit(
                milp.solve_milp, inputs={}, random_seed=None, work_dir=tmp_path,
                parameters={"compiled_model": _milp_evidence()["compiled_model"]},
            ).result(timeout=10)
            assert output["solution"]["objective_value"] == 6
    assert len(threads) == 6
    assert len(set(threads)) == 1 and threads[0].is_alive()


def test_concurrent_and_retiring_callers_obtain_exact_optima(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from app.guidance.model_validation.integer_proof import enumerate_optimum
    from app.guidance.operator_runtimes.milp import solve_milp

    def solve(index):
        model = _milp_evidence()["compiled_model"]
        total = 1 + index % 5
        model.update(constraint_lower=[total], constraint_upper=[total])
        answer = solve_milp(inputs={}, parameters={"compiled_model": model}, random_seed=None,
                            work_dir=tmp_path)["solution"]
        proof = enumerate_optimum(model, candidate=answer["x"])
        assert proof.objective == answer["objective_value"] == total * 2
        assert proof.optimal_points == ((total, 0),)

    for index in range(120):
        with ThreadPoolExecutor(max_workers=1) as request:
            request.submit(solve, index).result(timeout=10)
    with ThreadPoolExecutor(max_workers=8) as clients:
        list(clients.map(solve, range(80)))


def test_large_or_unbounded_box_needs_a_proof_instead_of_truncation():
    from app.guidance.model_validation.integer_proof import EnumerationLimit, enumerate_optimum

    evidence = _milp_evidence()
    evidence["compiled_model"].update(upper_bounds=[None, None], matrix=[[1, 0]])
    for upper in ([None, None], [5, 1000000]):
        evidence["compiled_model"]["upper_bounds"] = upper
        with pytest.raises(EnumerationLimit):
            enumerate_optimum(evidence["compiled_model"])
        # x=3 is fixed and y>=0, so 2x+3y >= 6 despite the large box.
        assert milp_bounds([evidence]).status == "passed"
        evidence["x"][1] = 1
        assert milp_bounds([evidence]).status == "failed"
        evidence["x"][1] = 0


@pytest.mark.parametrize("key,value", [("status", 1), ("success", False), ("mip_gap", -1e-12)])
def test_untrustworthy_solver_status_cannot_supply_a_bound(key, value):
    evidence = _milp_evidence()
    evidence["solver"][key] = value
    assert milp_bounds([evidence]).status == "failed"


def test_nearly_equal_infeasible_integer_point_is_not_optimal():
    evidence = _milp_evidence()
    evidence["compiled_model"].update(constraint_upper=[2.999999999], constraint_lower=[None])
    assert milp_bounds([evidence]).status == "failed"


def test_correct_optimum_still_requires_matching_decision_labels():
    evidence = _milp_evidence()
    evidence["decision_values"] = {"x[a]": 0, "x[b]": 3}
    assert milp_bounds([evidence]).status == "failed"


@pytest.mark.parametrize("sense,objective,unit", [
    ("maximize", [1e-8, 0.1], "1/100000000"),
    ("maximize", [1e-9, 0.003], "1/1000000000"),
    ("maximize", [1e-10, 2e-10], "1/10000000000"),
    ("maximize", [1.0000000001, 1.0], "1/10000000000"),
    ("maximize", [1e-7, 0.05], "1/10000000"),
    ("maximize", [1e-13, 2e-13], "1/10000000000000"),
    ("minimize", [-3e-9, -6e-9], "3/1000000000"),
    ("maximize", [0, 0.125], "1/8"),
])
def test_decimal_objective_preserves_the_integer_optimum_and_original_units(tmp_path, sense, objective, unit):
    from app.guidance.model_validation.integer_proof import enumerate_optimum
    from app.guidance.operator_runtimes.milp import solve_milp

    model = _milp_evidence()["compiled_model"]
    model.update(objective_sense=sense, objective=objective, upper_bounds=[None, None], matrix=[[1, 1], [0, 1]],
                 constraint_lower=[None, None], constraint_upper=[8, 2], constraint_labels=["capacity", "quota"])
    expected = enumerate_optimum(model)
    solution = solve_milp(inputs={}, parameters={"compiled_model": model}, random_seed=None, work_dir=tmp_path)["solution"]
    assert tuple(solution["x"]) in expected.optimal_points
    assert solution["compiled_model"]["objective"] == objective
    assert solution["objective_value"] == float(expected.objective)
    assert solution["bound_certificate"]["dual_bound"] == float(expected.objective)
    assert solution["solver"]["objective_unit"] == unit
    assert milp_bounds([solution]).status == "passed"


@pytest.mark.parametrize("domain,weights", [
    ([1, 0], [0.2, 0.3]),
    ([1, 1], [0.0, 0.0]),
    ([1, 1], [1e-30, 1.0]),
    ([1, 1], [2.0, 6.0]),
])
def test_objective_unit_preserves_mixed_and_already_integral_costs(tmp_path, monkeypatch, domain, weights):
    from app.guidance.operator_runtimes import milp
    from types import SimpleNamespace

    model = _milp_evidence()["compiled_model"]
    model.update(integrality=domain, objective=weights)
    calls = []

    def capture(**kwargs):
        calls.append(kwargs["c"].tolist())
        return SimpleNamespace(x=[3., 0.], status=0, success=True, message="optimal",
                               mip_gap=0.0, mip_dual_bound=3*weights[0])

    monkeypatch.setattr(milp, "milp", capture)
    solution = milp.solve_milp(inputs={}, parameters={"compiled_model": model}, random_seed=None, work_dir=tmp_path)
    assert calls == [weights, [0, 0]]
    assert solution["solution"]["solver"]["objective_unit"] == "1"


def test_original_milp_downloads_keep_their_recompilation_contract():
    from app.guidance.operator_catalog import compilation_registry, build_default_operator_registry

    current = build_default_operator_registry()
    assert current.get("optimization.milp").version == "2.1.0"
    for digest in ("c851a79c4d7420c6c199b56830962ac40bd03e845d623d570a312c44e501e8ac",
                   "3156ec5315a6813510ae8072760aae9c85847d447cff3812e97d818dc74e21e3"):
        archived = compilation_registry(digest)
        assert archived.get("optimization.milp").version == "2.0.0"
        assert archived.runtime("optimization.milp").executor is None
        assert archived.contract_sha256() == digest


@pytest.mark.parametrize("corruption", ["erased", "flipped", "wrong_scale", "dual"])
def test_small_verified_objective_cannot_be_zeroed_or_rescaled(corruption):
    evidence = _milp_evidence()
    evidence["compiled_model"]["objective"] = [1e-12, 2e-12]
    evidence["objective_value"] = 3e-12
    evidence["bound_certificate"].update(primal_bound=3e-12, dual_bound=3e-12)
    assert milp_bounds([evidence]).status == "passed"
    bad = dict(erased=0.0, flipped=-3e-12, wrong_scale=3e-13, dual=0.0)[corruption]
    if corruption != "dual":
        evidence["objective_value"] = bad
        evidence["bound_certificate"].update(primal_bound=bad, dual_bound=bad)
    else:
        evidence["bound_certificate"].update(dual_bound=bad, primal_bound=bad)
    assert milp_bounds([evidence]).status == "failed"
