"""数值领域注册与编排入口。"""

from __future__ import annotations

from app.guidance import operator_parameters as params
from app.guidance.operator_runtimes import (
    artifact_io,
    cuboid,
    decision,
    diagnostics,
    dynamics,
    forecast,
    formula,
    graph,
    milp,
    optimization,
    output_contracts,
    plotting,
    regression,
    science,
)
from app.guidance.operators import (
    OperatorDefinition,
    OperatorPort,
    OperatorRegistry,
)


def _port(kind: str) -> OperatorPort:
    return OperatorPort(value_kind=kind, unit="unspecified")

def build_default_operator_registry() -> OperatorRegistry:
    registry = OperatorRegistry()
    registrations = [
        (
            "artifact.extract_mapping",
            {"artifact": _port("mapping")},
            {"value": _port("artifact")},
            params.MappingParameters,
            artifact_io.extract_mapping,
            output_contracts.mapping_output_validator("value"),
        ),
        (
            "artifact.extract_matrix",
            {"artifact": _port("mapping")},
            {"value": _port("matrix")},
            params.PathParameters,
            artifact_io.extract_matrix,
            artifact_io.valid_matrix_output,
        ),
        (
            "artifact.extract_scalar",
            {"artifact": _port("mapping")},
            {"value": _port("scalar")},
            params.ScalarParameters,
            artifact_io.extract_scalar,
            artifact_io.valid_scalar_output,
        ),
        (
            "artifact.extract_vector",
            {"artifact": _port("mapping")},
            {"value": _port("vector")},
            params.VectorParameters,
            artifact_io.extract_vector,
            artifact_io.valid_vector_output,
        ),
        (
            "data.scalar_constant",
            {},
            {"value": _port("scalar")},
            params.ConstantParameters,
            artifact_io.scalar_constant,
            artifact_io.valid_scalar_output,
        ),
        (
            "design.periodic_key_moments",
            {},
            {"design": _port("artifact")},
            params.MomentsParameters,
            diagnostics.periodic_key_moments,
            output_contracts.mapping_output_validator("design"),
        ),
        (
            "data.inspect_file",
            {"source": _port("artifact")},
            {"inspection": _port("artifact")},
            params.FileInspectionParameters,
            artifact_io.inspect_file,
            output_contracts.mapping_output_validator("inspection"),
        ),
        (
            "data.profile_table",
            {"table": _port("table")},
            {"profile": _port("artifact")},
            params.TableProfileParameters,
            artifact_io.profile_table,
            output_contracts.mapping_output_validator("profile"),
        ),
        (
            "data.read_excel_table",
            {"source": _port("artifact")},
            {"table": _port("table")},
            params.ExcelParameters,
            artifact_io.read_excel_table,
            output_contracts.mapping_output_validator("table"),
        ),
        (
            "science.numpy_steps",
            {"table": _port("table")},
            {"calculation": _port("artifact")},
            params.ScienceParameters,
            science.numpy_steps,
            output_contracts.mapping_output_validator("calculation"),
        ),
        (
            "regression.zero_intercept_grouped",
            {"table": _port("table")},
            {"fit": _port("artifact")},
            params.GroupedRegressionParameters,
            regression.zero_intercept_grouped,
            output_contracts.mapping_output_validator("fit"),
        ),
        (
            "regression.additive_formula",
            {"x": _port("vector"), "y": _port("vector")},
            {"fit": _port("artifact")},
            params.FormulaParameters,
            formula.additive_formula,
            output_contracts.mapping_output_validator("fit"),
        ),
        (
            "regression.basis_least_squares",
            {"x": _port("vector"), "y": _port("vector")},
            {"fit": _port("artifact")},
            params.BasisRegressionParameters,
            regression.basis_least_squares,
            output_contracts.mapping_output_validator("fit"),
        ),
        (
            "forecast.robust_regularized_time_split",
            {
                "time": _port("vector"),
                "features": _port("matrix"),
                "target": _port("vector"),
            },
            {"evaluation": _port("artifact")},
            params.RobustForecastParameters,
            forecast.robust_regularized_time_split,
            output_contracts.mapping_output_validator("evaluation"),
        ),
        (
            "forecast.future_basis_rolling_origin",
            {"time": _port("vector"), "target": _port("vector")},
            {"forecast": _port("artifact")},
            params.FutureForecastParameters,
            forecast.future_basis_rolling_origin,
            output_contracts.mapping_output_validator("forecast"),
        ),
        (
            "model_selection.continuous_hinge_bic",
            {"x": _port("vector"), "y": _port("matrix")},
            {"comparison": _port("artifact")},
            params.HingeParameters,
            regression.continuous_hinge_bic,
            output_contracts.mapping_output_validator("comparison"),
        ),
        (
            "optimization.constrained_quadratic_multistart",
            {"data": _port("vector")},
            {"solution": _port("artifact")},
            params.QuadraticParameters,
            optimization.constrained_quadratic_multistart,
            output_contracts.mapping_output_validator("solution"),
        ),
        (
            "optimization.cuboid_cut_sequence",
            {},
            {"solution": _port("artifact")},
            params.CuboidCutParameters,
            cuboid.solve,
            output_contracts.mapping_output_validator("solution"),
        ),
        (
            "optimization.milp",
            {},
            {"solution": _port("artifact")},
            params.MilpParameters,
            milp.solve_milp,
            milp.valid_milp_output,
        ),
        (
            "decision.mcda_weighted_ranking",
            {"matrix": _port("matrix")},
            {"decision": _port("artifact")},
            params.DecisionParameters,
            decision.mcda_weighted_ranking,
            output_contracts.mapping_output_validator("decision"),
        ),
        (
            "dynamics.affine_ode_rk4",
            {"time": _port("vector"), "states": _port("matrix")},
            {"simulation": _port("artifact")},
            params.DynamicsParameters,
            dynamics.affine_ode_rk4,
            output_contracts.mapping_output_validator("simulation"),
        ),
        (
            "graph.shortest_path_max_flow",
            {"metrics": _port("matrix")},
            {"analysis": _port("artifact")},
            params.GraphParameters,
            graph.shortest_path_max_flow,
            output_contracts.mapping_output_validator("analysis"),
        ),
        (
            "diagnostics.design_rank",
            {"matrix": _port("matrix")},
            {"diagnostic": _port("artifact")},
            params.EmptyParameters,
            diagnostics.design_rank,
            output_contracts.mapping_output_validator("diagnostic"),
        ),
        (
            "diagnostics.leave_one_out",
            {"x": _port("vector"), "y": _port("vector")},
            {"diagnostic": _port("artifact")},
            params.LeaveOneOutParameters,
            diagnostics.leave_one_out,
            output_contracts.mapping_output_validator("diagnostic"),
        ),
        (
            "plot.xy_evidence",
            {
                "x": _port("vector"),
                "observed": _port("vector"),
                "predicted": _port("vector"),
            },
            {"figure": _port("artifact")},
            params.PlotParameters,
            plotting.xy_evidence,
            output_contracts.mapping_output_validator("figure"),
        ),
    ]
    for operator_id, inputs, outputs, parameter_model, executor, validator in registrations:
        registry.register(
            OperatorDefinition(
                operator_id=operator_id,
                version=parameter_model.contract_version,
                parameter_model=parameter_model,
                system_managed=parameter_model is params.MilpParameters,
                inputs=inputs,
                outputs=outputs,
                preconditions=[],
                deterministic=True,
                validator_id=f"{operator_id}.validator.v1",
            ),
            executor=executor,
            validator=validator,
        )
    return registry


# Reconstruct recorded catalogs without executors. The full digest remains mandatory.
_FORMULA_CATALOG = "81337c106c5663f5b5be5b1a8e8512ec95c7899c8847e972d5bcb56647b9d981"
_RECORDED_VERSIONS = {
    "dc2117cdbd5d9db0f7a1fc0360745820f24f9a1edf94d3e87b3c397a68adf8d1": {},
    "3156ec5315a6813510ae8072760aae9c85847d447cff3812e97d818dc74e21e3": {
        "regression.basis_least_squares": "2.1.0",
        "optimization.milp": "2.0.0",
    },
    "c851a79c4d7420c6c199b56830962ac40bd03e845d623d570a312c44e501e8ac": {
        "optimization.milp": "2.0.0",
    },
}


def compilation_registry(contract_sha256: str) -> OperatorRegistry:
    """Reconstruct a known set of definitions for plan validation, without any executors."""
    versions = _RECORDED_VERSIONS.get(contract_sha256, {})
    snapshot = OperatorRegistry()
    for item in build_default_operator_registry().definitions():
        if item.operator_id == "science.numpy_steps" and (
                contract_sha256 == _FORMULA_CATALOG or contract_sha256 in _RECORDED_VERSIONS):
            continue
        if contract_sha256 in _RECORDED_VERSIONS and item.operator_id == "regression.additive_formula":
            continue
        version = versions.get(item.operator_id, item.version)
        snapshot.register(item.model_copy(update={"version": version}))
    if snapshot.contract_sha256() != contract_sha256:
        raise ValueError("unrecognized operator contract for recompilation")
    return snapshot
