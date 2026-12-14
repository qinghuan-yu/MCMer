"""model_validation: milp 领域实现与合同。"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

import numpy as np

from app.guidance.model_validation.integer_proof import _scaled, prove_integer_candidate
from app.guidance.model_validation.source_linear import check_source_linear
from app.guidance.model_validation.contracts import (
    ValidationCheck,
    failed,
    find_evidence,
    finite_number,
    not_assessed,
    passed_check,
)


def check_milp_binding(*, root, model, node, solution, inputs=None) -> None:
    """Check a solution against the actual approved component, not just its own matrix."""
    from app.guidance.indexed_linear import expand_indexed_linear_model
    from app.guidance.operator_runtimes.milp import _materialize_indexed_model

    owners = [
        component.model for part in model.subproblems if part.subproblem_id == node.subproblem_id
        for component in getattr(part, "execution_components", ())
        if component.kind == "indexed_linear" and component.solver_node_id == node.node_id
    ]
    if len(owners) != 1:
        raise ValueError("MILP node has no unique approved owner")
    approved, = owners
    compiled = solution["compiled_model"]
    if any(p.runtime_source is not None for p in approved.parameters):
        template = approved.model_dump(mode="json")
        if node.parameters.get("indexed_model_template") != template:
            raise ValueError("MILP template differs from the approved model")
        if inputs is not None and _materialize_indexed_model(template, inputs=inputs) != compiled:
            raise ValueError("MILP matrix differs from materialized inputs")
    else:
        expected, issues = expand_indexed_linear_model(approved)
        if issues or compiled != expected or compiled != node.parameters.get("compiled_model"):
            raise ValueError("MILP matrix differs from the approved model or execution plan")

    if node.operator_version == "2.1.0":
        unit = Fraction(1)
        if all(compiled["integrality"]):
            costs, denominator = _scaled(compiled["objective"])
            common = math.gcd(*costs)
            if denominator > 1 and common and max(map(abs, costs)) < 2**53 * common:
                unit = Fraction(common, denominator)
        if solution["solver"].get("objective_unit") != str(unit):
            raise ValueError("MILP objective unit differs from the exact approved coefficients")

    catalog = root / "input_catalog.json"
    problem = root / "problem_spec.json"
    if not catalog.is_file() or not problem.is_file():
        return
    blocks = {block["source_ref"]: block["text"] for block in json.loads(catalog.read_bytes())["blocks"]}
    facts = {f["fact_id"]: f for f in json.loads(problem.read_bytes())["locked_facts"]}
    for term in compiled["provenance"]:
        if not term["context"].endswith(" rhs"):
            continue
        fact = facts.get(term["source_ref"].split("#locked_facts/")[-1])
        if not fact:
            continue
        # A directly assigned scalar on the right-hand side has no implicit
        # conversion. More complex derived quantities need separate evidence.
        name = re.escape(term["parameter_id"])
        for ref in fact.get("source_refs", []):
            match = re.fullmatch(rf"\s*{name}\s*=\s*([+-]?\d+(?:\.\d+)?)\s*", blocks.get(ref, ""))
            if match and term["value"] * term["multiplier"] != float(match[1]):
                raise ValueError(f"right-hand side disagrees with source {ref}")
    check_source_linear(root=root, model=model, node=node, compiled=compiled)


def _milp_problem(nodes: list[Mapping[str, Any]]) -> tuple | None:
    node = find_evidence(
        nodes,
        "x",
        "objective_value",
        "compiled_model",
        "baseline",
        "solver",
        "bound_certificate",
    )
    if node is None or not isinstance(node["compiled_model"], Mapping):
        return None
    model = node["compiled_model"]
    try:
        x = np.asarray(node["x"], dtype=float)
        objective = np.asarray(model["objective"], dtype=float)
        integrality = np.asarray(model["integrality"], dtype=int)
        matrix = np.asarray(model["matrix"], dtype=float)
        lower = model["lower_bounds"]
        upper = model["upper_bounds"]
        constraint_lower = model["constraint_lower"]
        constraint_upper = model["constraint_upper"]
        sense = model["objective_sense"]
    except (KeyError, TypeError, ValueError):
        return None
    if (
        x.ndim != 1
        or objective.shape != x.shape
        or integrality.shape != x.shape
        or matrix.ndim != 2
        or matrix.shape[1] != x.size
        or len(lower) != x.size
        or len(upper) != x.size
        or len(constraint_lower) != matrix.shape[0]
        or len(constraint_upper) != matrix.shape[0]
        or not np.all(np.isfinite(x))
        or not np.all(np.isfinite(objective))
        or not np.all(np.isfinite(matrix))
        or sense not in {"minimize", "maximize"}
    ):
        return None
    return (
        node,
        model,
        x,
        objective,
        integrality,
        matrix,
        lower,
        upper,
        constraint_lower,
        constraint_upper,
        sense,
    )

def _milp_constraint_violation(parsed: tuple, x: np.ndarray) -> float | None:
    _, _, _, _, _, matrix, lower, upper, constraint_lower, constraint_upper, _ = parsed
    violation = 0.0
    for value, low, high in zip(x, lower, upper):
        if low is not None:
            if not finite_number(low):
                return None
            violation = max(violation, float(low) - float(value))
        if high is not None:
            if not finite_number(high):
                return None
            violation = max(violation, float(value) - float(high))
    activity = matrix @ x
    for value, low, high in zip(activity, constraint_lower, constraint_upper):
        if low is not None:
            if not finite_number(low):
                return None
            violation = max(violation, float(low) - float(value))
        if high is not None:
            if not finite_number(high):
                return None
            violation = max(violation, float(value) - float(high))
    return max(0.0, violation)

def _milp_integrality_violation(parsed: tuple, x: np.ndarray) -> float | None:
    integrality = parsed[4]
    if any(value not in (0, 1) for value in integrality):
        return None
    positions = np.flatnonzero(integrality)
    if not positions.size:
        return 0.0
    return float(np.max(np.abs(x[positions] - np.rint(x[positions]))))

def milp_objective(nodes: list[Mapping[str, Any]]) -> ValidationCheck:
    parsed = _milp_problem(nodes)
    if parsed is None:
        return not_assessed("compiled MILP objective evidence was not recorded")
    node, _, x, objective, *_ = parsed
    recorded = node["objective_value"]
    recomputed = float(objective @ x)
    if not finite_number(recorded) or not math.isclose(
        float(recorded), recomputed, rel_tol=1e-9, abs_tol=1e-9
    ):
        return failed("MILP objective does not match independent matrix recomputation")
    return passed_check("MILP objective was independently recomputed from c and x")

def milp_feasibility(nodes: list[Mapping[str, Any]]) -> ValidationCheck:
    parsed = _milp_problem(nodes)
    if parsed is None:
        return not_assessed("compiled MILP feasibility evidence was not recorded")
    node, _, x, *_ = parsed
    violation = _milp_constraint_violation(parsed, x)
    certificate = node.get("feasibility_certificate")
    recorded = certificate.get("max_constraint_violation") if isinstance(certificate, Mapping) else None
    if violation is None or not finite_number(recorded):
        return failed("MILP bounds or conservation rows are malformed")
    if "constraint_activity" in certificate or "decision_values" in node:
        activity = certificate.get("constraint_activity")
        recomputed = parsed[5] @ x
        if (not isinstance(activity, list) or len(activity) != len(recomputed)
                or not all(finite_number(v) and math.isclose(v, ref, rel_tol=0, abs_tol=1e-9)
                           for v, ref in zip(activity, recomputed))):
            return failed("MILP row activities disagree with the decisions and compiled constraints")
    if not math.isclose(float(recorded), violation, rel_tol=1e-9, abs_tol=1e-9):
        return failed("MILP constraint certificate disagrees with independent recomputation")
    if violation > 1e-7:
        return failed("MILP solution violates variable bounds or linear conservation constraints")
    return passed_check("MILP bounds and all linear conservation rows were independently verified")

def milp_integrality(nodes: list[Mapping[str, Any]]) -> ValidationCheck:
    parsed = _milp_problem(nodes)
    if parsed is None:
        return not_assessed("compiled MILP integrality evidence was not recorded")
    node, _, x, *_ = parsed
    violation = _milp_integrality_violation(parsed, x)
    certificate = node.get("feasibility_certificate")
    recorded = certificate.get("max_integrality_violation") if isinstance(certificate, Mapping) else None
    if violation is None or not finite_number(recorded):
        return failed("MILP integrality codes or certificate are malformed")
    if not math.isclose(float(recorded), violation, rel_tol=1e-9, abs_tol=1e-9):
        return failed("MILP integrality certificate disagrees with independent recomputation")
    if violation > 1e-7:
        return failed("MILP solution contains non-integral integer decisions")
    return passed_check("MILP integer decisions were independently checked")

def milp_bounds(nodes: list[Mapping[str, Any]]) -> ValidationCheck:
    parsed = _milp_problem(nodes)
    if parsed is None:
        return not_assessed("compiled MILP bound evidence was not recorded")
    node, model, x, _, integrality, _, _, _, _, _, sense = parsed
    objective_value = node["objective_value"]
    certificate = node["bound_certificate"]
    solver = node["solver"]
    if not isinstance(certificate, Mapping) or not isinstance(solver, Mapping):
        return failed("MILP solver bound evidence is malformed")
    primal = certificate.get("primal_bound")
    dual = certificate.get("dual_bound")
    gap = solver.get("mip_gap")
    if not all(finite_number(value) for value in (objective_value, primal, dual, gap)):
        return failed("MILP primal bound, dual bound, or gap is non-finite")
    if solver.get("success") is not True or solver.get("status", 0) != 0 or gap < 0:
        return failed("MILP solver did not report a successful optimum with a valid gap")
    if "decision_values" in node:
        labels = model.get("variable_labels", [])
        if len(labels) != len(x) or len(set(labels)) != len(x) or node["decision_values"] != dict(zip(labels, x)):
            return failed("MILP named decisions disagree with the solver vector")
    if not math.isclose(float(primal), float(objective_value), rel_tol=1e-9, abs_tol=1e-9):
        return failed("MILP primal bound disagrees with the objective")
    if sense == "minimize" and float(dual) > float(primal) + 1e-7:
        return failed("MILP minimization dual bound exceeds the primal bound")
    if sense == "maximize" and float(dual) < float(primal) - 1e-7:
        return failed("MILP maximization dual bound is below the primal bound")
    recomputed_gap = abs(float(primal) - float(dual)) / max(abs(float(primal)), 1e-10)
    if not math.isclose(float(gap), recomputed_gap, rel_tol=1e-6, abs_tol=1e-8):
        return failed("MILP solver gap disagrees with bound recomputation")
    if all(integrality == 1):
        try:
            optimum = prove_integer_candidate(model, x)
        except (ValueError, OverflowError) as error:
            return failed(f"integer optimality not verified: {error}")
        # A fixed absolute tolerance alone would accept zero or even a reversed sign for small costs.
        target = float(optimum)
        if ((optimum and not target) or abs(target - objective_value) > min(1e-8, abs(target) * 1e-8)
                or not math.isclose(target, primal, rel_tol=1e-8)
                or (gap == 0 and not math.isclose(target, dual, rel_tol=1e-8))):
            return failed("integer optimum differs from the published value or solver bounds")
        return passed_check("the exact integer objective and absence of any better point were verified")
    if abs(float(primal) - float(dual)) > 1e-7:
        return failed("MILP bounds leave an unresolved objective gap")
    return passed_check("MILP primal bound, dual bound, and relative gap were independently checked")

def milp_baseline(nodes: list[Mapping[str, Any]]) -> ValidationCheck:
    parsed = _milp_problem(nodes)
    if parsed is None:
        return not_assessed("compiled MILP baseline evidence was not recorded")
    node, _, _, objective, _, _, _, _, _, _, sense = parsed
    baseline = node["baseline"]
    if not isinstance(baseline, Mapping):
        return failed("MILP baseline evidence is malformed")
    try:
        baseline_x = np.asarray(baseline["x"], dtype=float)
    except (KeyError, TypeError, ValueError):
        return failed("MILP baseline vector is malformed")
    if baseline_x.shape != objective.shape or not np.all(np.isfinite(baseline_x)):
        return failed("MILP baseline vector has invalid dimensions or values")
    feasibility = _milp_constraint_violation(parsed, baseline_x)
    integrality = _milp_integrality_violation(parsed, baseline_x)
    recorded = baseline.get("objective_value")
    recomputed = float(objective @ baseline_x)
    if feasibility is None or integrality is None or max(feasibility, integrality) > 1e-7:
        return failed("MILP baseline is not independently feasible")
    if baseline.get("feasible") is not True:
        return failed("MILP baseline is not declared feasible")
    if not finite_number(recorded) or not math.isclose(
        float(recorded), recomputed, rel_tol=1e-9, abs_tol=1e-9
    ):
        return failed("MILP baseline objective disagrees with independent recomputation")
    recommended = node["objective_value"]
    if not finite_number(recommended):
        return failed("MILP comparison requires a finite recommended objective")
    if ((sense == "minimize" and recommended > recomputed + 1e-7)
            or (sense == "maximize" and recommended < recomputed - 1e-7)):
        check = failed("recommended MILP objective is worse than the feasible baseline")
    else:
        check = passed_check("recommended MILP result was compared with an independently feasible baseline")
    return check.record_comparison(node, "feasible_point", "objective", recomputed, recommended)
