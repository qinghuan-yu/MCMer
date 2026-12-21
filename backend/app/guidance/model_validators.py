"""数值领域注册与编排入口。"""

from __future__ import annotations

from collections.abc import (
    Iterable,
    Mapping,
)
from typing import Any

from app.guidance.formula import OPERATOR as FORMULA
from app.guidance.science import OPERATOR as SCIENCE
from app.guidance.model_validation import (
    cuboid,
    dynamics,
    evaluation,
    forecast,
    formula,
    graph,
    milp,
    optimization,
    regression,
    robustness,
    science,
)
from app.guidance.model_validation.contracts import (
    ModelValidationAssessment,
    ValidationStatus,
    Validator,
    passed_check,
    walk_mappings,
)


class ModelValidatorRegistry:
    def __init__(self) -> None:
        self._validators: dict[str, dict[str, Validator]] = {}
        self._family_methods: dict[str, frozenset[str]] = {}

    def register(self, family: str, name: str, validator: Validator) -> None:
        family_validators = self._validators.setdefault(family, {})
        if name in family_validators:
            raise ValueError(f"validator already registered: {family}.{name}")
        family_validators[name] = validator

    def register_family_methods(self, family: str, operator_ids: Iterable[str]) -> None:
        self._family_methods[family] = frozenset(operator_ids)

    def method_consistency_issues(
        self, *, families: Iterable[str], operator_ids: Iterable[str],
    ) -> list[str]:
        declared = set(families)
        actual_methods = set(operator_ids)
        issues: list[str] = []
        for family, supported_methods in self._family_methods.items():
            selected_methods = actual_methods & supported_methods
            if family in declared and not selected_methods:
                issues.append(
                    f"validation family {family!r} requires an executed method from "
                    f"{sorted(supported_methods)!r}; actual methods={sorted(actual_methods)!r}"
                )
            if selected_methods and family not in declared:
                issues.append(
                    f"validation family {family!r} is required for executed methods "
                    f"{sorted(selected_methods)!r}"
                )
        return issues

    def assess(
        self,
        *,
        family: str,
        candidate_roles: set[str],
        evidence: Iterable[Mapping[str, Any]],
    ) -> ModelValidationAssessment:
        validators = self._validators.get(family)
        if validators is None:
            return ModelValidationAssessment(
                status="not_assessed",
                reasons=[f"no validators registered for model family: {family}"],
            )

        evidence_nodes = list(walk_mappings(evidence))
        # A second fit/solution must not borrow the first one's certificate.
        markers = {
            "mixed_integer_linear_optimization": "compiled_model",
            "regression": "named_coefficients",
        }
        instances = [node for node in evidence_nodes if markers.get(family) in node]
        groups = (
            [(f"solution_{number}.", list(walk_mappings([instance])))
             for number, instance in enumerate(instances, 1)]
            if len(instances) > 1 else [("", evidence_nodes)]
        )
        checks = {
            prefix + name: validator(nodes)
            for prefix, nodes in groups
            for name, validator in validators.items()
        }
        reasons: list[str] = []
        required_roles = {"baseline", "recommended"}
        missing_roles = sorted(required_roles - candidate_roles)
        if missing_roles:
            reasons.append(
                "candidate comparison is incomplete; missing roles: "
                + ", ".join(missing_roles)
            )

        failed_checks = [
            name for name, check in checks.items() if check.status == "failed"
        ]
        unassessed_checks = [
            name for name, check in checks.items() if check.status == "not_assessed"
        ]
        if failed_checks:
            reasons.append("failed checks: " + ", ".join(failed_checks))
        if unassessed_checks:
            reasons.append("unassessed checks: " + ", ".join(unassessed_checks))

        if missing_roles or failed_checks:
            status: ValidationStatus = "failed"
        elif unassessed_checks:
            status = "not_assessed"
        else:
            status = "passed"
        return ModelValidationAssessment(status=status, checks=checks, reasons=reasons)

    def assess_solution(self, *, root, model, nodes, node, value, inputs=None) -> ModelValidationAssessment:
        """Recheck one source-bound result, both before registration and before publication."""
        sub = next(item for item in model.subproblems if item.subproblem_id == node.subproblem_id)
        roles = {candidate.role for candidate in sub.candidate_models}
        if node.operator_id == "optimization.milp":
            milp.check_milp_binding(root=root, model=model, node=node, inputs=inputs, solution=value)
            assessment = self.assess(family="mixed_integer_linear_optimization", candidate_roles=roles,
                                     evidence=[value])
        elif node.operator_id == "optimization.cuboid_cut_sequence":
            if not {"baseline", "recommended"} <= roles:
                raise ValueError("both greedy and optimal cutting strategies are required")
            cuboid.verify_solution(root=root, model=model, node=node, value=value)
            assessment = ModelValidationAssessment(status="passed", checks={
                "source_geometry_and_fees": passed_check("dimensions, charges and changeover rule checked against source"),
                "permutation_optimality": passed_check("all 720 orders and all optimal cost intervals verified"),
                "greedy_comparison": passed_check("extremal greedy tie choices and costs independently verified"),
                "zero_charge_rule": passed_check("sorted zero-changeover order verified by enumeration"),
            })
        elif node.operator_id == "graph.shortest_path_max_flow":
            if model.model_id.startswith("confirmed_"):
                from app.guidance.confirmation import load_confirmation
                from app.guidance.route_model import RouteSheet

                record, sheet = load_confirmation(root)
                if record.model_id != model.model_id or not isinstance(sheet, RouteSheet):
                    raise ValueError("路网确认版本不匹配。")
                sheet.verify(value)
            assessment = self.assess(family="graph", candidate_roles=roles, evidence=[value])
        elif node.operator_id == SCIENCE:
            if not {"baseline", "recommended"} <= roles:
                raise ValueError("缺少数值方案或原表对照。")
            science.check_science(root=root, model=model, nodes=nodes, node=node, value=value)
            assessment = ModelValidationAssessment(status="passed", checks={
                "source_rows": passed_check("selected columns and all rows checked against original cells"),
                "scalar_replay": passed_check("each expression, intermediate value and output independently recomputed"),
            })
        elif node.operator_id == FORMULA:
            if not {"baseline", "recommended"} <= roles:
                raise ValueError("缺少原表均值对照及公式方案。")
            formula.check_formula(root=root, model=model, nodes=nodes, node=node, value=value)
            comparison = passed_check("original observation mean and formula errors recomputed")
            comparison.record_comparison(value, "response_mean", "rmse",
                                         value["baseline_metrics"]["rmse"], value["metrics"]["rmse"])
            assessment = ModelValidationAssessment(status="passed", checks={
                "formula_parameters": passed_check("original columns, formula, rank and parameter limits checked"),
                "formula_candidates": passed_check("all declared candidates independently recalculated"),
                "formula_components": passed_check("all components, lags and requested source values recomputed"),
                "residual_recompute": passed_check("all original predictions, residuals, MAE and RMSE checked"),
                "baseline_comparison": comparison,
            })
        elif regression.is_descriptive_line(node):
            regression.check_line_fit(root=root, nodes=nodes, node=node, fit=value)
            regression.check_line_answers(root=root, model=model, nodes=nodes, node=node)
            # A descriptive fit may tie the constant baseline and may have only
            # two observations. It makes no out-of-sample prediction claim.
            comparison = passed_check("fit and mean baseline RMSE recomputed from original observations")
            comparison.record_comparison(value, "response_mean", "rmse",
                                         value["baseline_metrics"]["rmse"], value["metrics"]["rmse"])
            assessment = ModelValidationAssessment(status="passed", checks={
                "source_line_recompute": passed_check("source observations, coefficients and fitted rows verified"),
                "residual_recompute": passed_check("all residuals and RMSE independently recomputed"),
                "baseline_comparison": comparison,
            })
        else:
            raise ValueError(f"unsupported source-bound operator: {node.operator_id}")
        if assessment.status != "passed":
            failures = [f"{name}: {check.reason}" for name, check in assessment.checks.items()
                        if check.status != "passed"]
            raise ValueError("; ".join(failures or assessment.reasons))
        return assessment


def solution_family(node) -> str | None:
    if node.operator_id == SCIENCE:
        return "science"
    if node.operator_id == "graph.shortest_path_max_flow":
        return "graph"
    if node.operator_id == "optimization.cuboid_cut_sequence":
        return "cuboid_cutting"
    if node.operator_id == "optimization.milp":
        return "mixed_integer_linear_optimization"
    if node.operator_id == FORMULA or regression.is_descriptive_line(node):
        return "regression"
    return None


def validate_output_identity(node, value, *, projected=False):
    """Specialized answer rendering requires the complete, verified output of its own solver."""
    if not isinstance(value, dict):
        return
    if value.get("kind") == "numpy_steps" and (projected or node.operator_id != SCIENCE):
        raise ValueError("科学计算结果必须来自完整的已核验步骤。")
    if value.get("kind") == "additive_formula" and (projected or node.operator_id != FORMULA):
        raise ValueError("公式解必须直接来自经过核验的完整公式计算。")
    if isinstance(value.get("shortest_path"), dict) and "edges" in value:
        if projected or node.operator_id != "graph.shortest_path_max_flow":
            raise ValueError("a shortest path must come directly from the graph solver")
    if value.get("kind") == "cuboid_cut_sequence":
        if projected or node.operator_id != "optimization.cuboid_cut_sequence":
            raise ValueError("a cuboid cutting result must come directly from the cuboid solver")
    # Tables may have columns with these names. Only mapping-valued fields
    # have the special meaning used by the answer table and the answer card.
    if isinstance(value.get("decision_values"), dict):
        if projected or node.operator_id != "optimization.milp":
            raise ValueError("integer decisions must come directly from the MILP solver")
    if isinstance(value.get("named_coefficients"), dict):
        if projected or not regression.is_descriptive_line(node):
            raise ValueError("named line coefficients must come directly from the descriptive line solver")


def validate_solution_reference(producer, evidence_ids, nodes) -> None:
    """A source citation is allowed. A different solver's result cannot replace the producing node."""
    node = nodes[producer]
    family = solution_family(node)
    if family and producer not in evidence_ids and any(
        ref in nodes and solution_family(nodes[ref]) == family for ref in evidence_ids
    ):
        raise ValueError(f"answer cites another {family} result instead of its own node {producer}")


def build_default_model_validator_registry() -> ModelValidatorRegistry:
    registry = ModelValidatorRegistry()
    registry.register_family_methods("cuboid_cutting", ["optimization.cuboid_cut_sequence"])
    registry.register_family_methods("science", [SCIENCE])
    for family in ("regression", "forecast"):
        registry.register(family, "baseline_comparison", regression.regression_baseline)
        registry.register(family, "residual_recompute", regression.residual_recompute)
        registry.register(family, "cross_validation", regression.cross_validation)
        registry.register(family, "sensitivity", robustness.sensitivity)
        registry.register(family, "extreme_inputs", robustness.extreme_inputs)
    registry.register("forecast", "temporal_leakage", forecast.temporal_leakage)
    registry.register("forecast", "prediction_interval", forecast.prediction_interval)
    registry.register("future_forecast", "rolling_origin_recompute", forecast.future_rolling_origin)
    registry.register("future_forecast", "future_index_check", forecast.future_index)
    registry.register("future_forecast", "error_and_baseline_recompute", forecast.future_errors)
    registry.register("future_forecast", "interval_recompute", forecast.future_interval)
    registry.register("future_forecast", "sensitivity_recompute", forecast.future_sensitivity)

    registry.register("optimization", "baseline_comparison", optimization.optimization_baseline)
    registry.register("optimization", "sensitivity", robustness.sensitivity)
    registry.register("optimization", "extreme_inputs", robustness.extreme_inputs)
    registry.register("optimization", "multistart", optimization.multistart)
    registry.register("optimization", "feasibility_certificate", optimization.optimization_feasibility)
    registry.register("optimization", "bound_certificate", optimization.optimization_bounds)
    registry.register_family_methods(
        "optimization", ["optimization.constrained_quadratic_multistart"],
    )
    registry.register("mixed_integer_linear_optimization", "objective_recompute", milp.milp_objective)
    registry.register(
        "mixed_integer_linear_optimization",
        "feasibility_and_conservation",
        milp.milp_feasibility,
    )
    registry.register("mixed_integer_linear_optimization", "integrality_recompute", milp.milp_integrality)
    registry.register("mixed_integer_linear_optimization", "bound_and_gap", milp.milp_bounds)
    registry.register("mixed_integer_linear_optimization", "baseline_comparison", milp.milp_baseline)
    registry.register_family_methods("mixed_integer_linear_optimization", ["optimization.milp"])
    registry.register("evaluation", "normalization_recompute", evaluation.evaluation_normalization)
    registry.register("evaluation", "weight_recompute", evaluation.evaluation_weights)
    registry.register("evaluation", "ranking_recompute", evaluation.evaluation_ranking)
    registry.register("evaluation", "weight_sensitivity", evaluation.evaluation_sensitivity)
    registry.register("evaluation", "extreme_inputs", robustness.extreme_inputs)
    registry.register("differential_equation", "baseline_comparison", regression.regression_baseline)
    registry.register("differential_equation", "parameter_recompute", dynamics.dynamics_parameters)
    registry.register("differential_equation", "integration_recompute", dynamics.dynamics_integration)
    registry.register("differential_equation", "boundary_check", dynamics.dynamics_boundary)
    registry.register("differential_equation", "conservation_check", dynamics.dynamics_conservation)
    registry.register("differential_equation", "step_sensitivity", dynamics.dynamics_step_sensitivity)
    registry.register("differential_equation", "extreme_inputs", robustness.extreme_inputs)
    registry.register("graph", "baseline_comparison", graph.graph_baseline)
    registry.register("graph", "connectivity_certificate", graph.graph_connectivity)
    registry.register("graph", "shortest_path_certificate", graph.graph_shortest_path)
    registry.register("graph", "flow_certificate", graph.graph_flow)
    registry.register("graph", "min_cut_certificate", graph.graph_min_cut)
    registry.register("graph", "extreme_inputs", robustness.extreme_inputs)
    return registry
